package deploy

// Facts is `job run facts`: what only Odoo's user can say about an Odoo before a deploy, its version and its modules.
// It changes nothing. What it says is that user's word: it fills a plan, and never opens anything.

import (
	"bytes"
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode"
)

//go:embed facts.py
var factsScript string

// The two questions. Both come in pages.
const (
	Modules    = "modules"     // each module that is not uninstalled, of each database
	OwnModules = "own_modules" // the names in Odoo's own folder
)

const (
	maxSaid    = 8 << 20  // bytes that Python may say
	maxModules = 20_000   // of one database
	pageBytes  = 40 << 10 // of the entries of one page
	folderRoom = 12 << 10 // of the folders, which every page has
)

var (
	// A technical name is a Python package's; letters, digits, _ and - are what any Git host gives.
	moduleName = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_-]{0,127}$`)
	// 20.0, 20.0-20261215, 20.0+e-20260924, saas~19.2.1.0
	versionText  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9.+~_-]{0,63}$`)
	pageFrom     = regexp.MustCompile(`^[A-Za-z0-9_./-]{0,200}$`)
	moduleStates = []string{"installed", "to install", "to upgrade", "to remove", "uninstallable"}
)

// Facts is what the job has from the administrator's list and from its unit.
type Facts struct {
	Environment  int64
	Databases    []string
	Conf         string
	Socket, Role string // of the database server, where odoo.conf does not say
	Port         int
	Python, Odoo string // the service's interpreter and start script
	// What the service's start command says of the folders, which counts over odoo.conf; "" for nothing.
	AddonsPath, DataDir string
	// Of a database server elsewhere, which Socket then names: the unit reaches these only, and has no name server.
	Addresses []string
	Broken    string   // the word for what is wrong with the list, "" for nothing
	Request   *os.Root // the folder of the agent's request
	Limit     time.Duration
	Out       io.Writer
}

// ValidQuestion says whether the job knows the question, and whether a page can begin at from.
func ValidQuestion(question, from string) bool {
	return (question == Modules || question == OwnModules) && pageFrom.MatchString(from)
}

// NewFacts is the text of a request for one page. from is where the page begins, "" for the first.
func NewFacts(id, question, from string) string {
	b, _ := json.Marshal(Request{ID: id, Request: question, From: from, Version: 1})
	return string(b)
}

// Run answers the request. It leaves the request: the folder is the agent's, who deletes it.
func (f Facts) Run() int {
	out := Output{W: f.Out}
	raw, err := ReadRequest(f.Request)
	if errors.Is(err, fs.ErrNotExist) {
		out.Done(nil)
		return 0
	}
	var r Request
	known := err == nil && json.Unmarshal(raw, &r) == nil
	if requestID.MatchString(r.ID) {
		out.Start(r.ID)
	}
	if !known || !requestID.MatchString(r.ID) || !ValidQuestion(r.Request, r.From) ||
		NewFacts(r.ID, r.Request, r.From) != string(raw) {
		out.Fail("bad_request")
		return 1
	}
	if f.Broken != "" {
		out.Fail(f.Broken)
		return 1
	}
	result, word := f.answer(r)
	if word != "" {
		out.Fail(word)
		return 1
	}
	result["environment"] = []string{strconv.FormatInt(f.Environment, 10)}
	out.Done(result)
	return 0
}

func refusal(reason string) Result { return Result{"result": {"refused"}, "reason": {reason}} }

// answer is one page, or why there is none; word ends the job as failed.
func (f Facts) answer(r Request) (result Result, word string) {
	ctx, cancel := context.WithTimeout(context.Background(), f.Limit) // one for all of it: the unit has its own end
	defer cancel()
	address := ""
	if r.Request == Modules && len(f.Addresses) > 0 {
		if address = f.answering(ctx); address == "" {
			return refusal(fmt.Sprintf("the database server %s does not answer on port %d at %s, where it was when this was set up. If it has another address now, say yes to it again on the server, with sudo shiso-agent job allow databases --environment %d, and set the environment up again",
				f.Socket, f.Port, strings.Join(f.Addresses, ", "), f.Environment)), ""
		}
	}
	said, word := f.ask(ctx, r.Request, address)
	if word != "" {
		return nil, word
	}
	result, err := said.page(r.Request, r.From, f.Databases)
	if err != nil {
		return refusal(err.Error()), ""
	}
	return result, ""
}

// The results of the question whether modules wait.
const (
	Clear   = "clear"
	Pending = "pending" // in the database with this number in the list
	Unknown = "unknown" // the database with this number gave no answer
)

// RunPending is `job run pending`: whether a module waits to be installed, upgraded or removed at the next start.
func (f Facts) RunPending() int {
	out := Output{W: f.Out}
	out.Start("")
	if f.Broken != "" {
		out.Fail(f.Broken)
		return 1
	}
	ctx, cancel := context.WithTimeout(context.Background(), f.Limit)
	defer cancel()
	address := ""
	if len(f.Addresses) > 0 {
		if address = f.answering(ctx); address == "" {
			out.Fail("no_database_server")
			return 1
		}
	}
	said, word := f.ask(ctx, Modules, address)
	if n := said.Failed; n != nil {
		out.Done(Result{"result": {Unknown}, "database": {strconv.Itoa(*n)}})
		return 0
	}
	if word != "" {
		out.Fail(word)
		return 1
	}
	result := Result{"result": {Clear}}
	for n, rows := range said.Databases {
		for _, row := range rows {
			switch state := row[1]; {
			case !slices.Contains(moduleStates, state):
				out.Fail("bad_answer")
				return 1
			case strings.HasPrefix(state, "to ") && result["database"] == nil:
				result = Result{"result": {Pending}, "database": {strconv.Itoa(n)}}
			}
		}
	}
	out.Done(result)
	return 0
}

// answering is the first of the addresses at which something listens, "" for none.
func (f Facts) answering(ctx context.Context) string {
	ctx, cancel := context.WithTimeout(ctx, f.Limit/3) // the rest is for Odoo
	defer cancel()
	for i, address := range f.Addresses {
		// Each gets its share of the time that is left, so one that says nothing does not take it all.
		end, _ := ctx.Deadline()
		d := net.Dialer{Timeout: time.Until(end) / time.Duration(len(f.Addresses)-i)}
		if conn, err := d.DialContext(ctx, "tcp", net.JoinHostPort(address, strconv.Itoa(f.Port))); err == nil {
			conn.Close()
			return address
		}
	}
	return ""
}

// said is what facts.py prints.
type said struct {
	Version   string        `json:"version"`
	Own       []string      `json:"own"`
	Folders   []string      `json:"folders"`
	Databases [][][3]string `json:"databases"` // name, state and version of each module
	MayCopy   bool          `json:"may_copy"`
	Failed    *int          `json:"failed"` // the database that gave no answer, by its place in the list
}

// capped is what Python says, up to a limit; more than that ends it.
type capped struct {
	said bytes.Buffer // not embedded: its ReadFrom would go past the limit
	stop func()
	over bool
}

func (c *capped) Write(p []byte) (int, error) {
	if c.over = c.over || c.said.Len()+len(p) > maxSaid; c.over {
		c.stop()
		return 0, errors.New("too much")
	}
	return c.said.Write(p)
}

// options are what the start command says of the folders, for Odoo's configuration.
func (f Facts) options() []string {
	options := []string{}
	for name, value := range map[string]string{"--addons-path": f.AddonsPath, "--data-dir": f.DataDir} {
		if value != "" {
			options = append(options, name+"="+value)
		}
	}
	return options
}

// python runs a script of ours in the service's Python and returns what it printed. word says why there is no
// answer; nothing of its errors is in it.
func (f Facts) python(ctx context.Context, script string, in []byte) (printed []byte, word string) {
	ctx, cancel := context.WithCancel(ctx) // too much output ends it
	defer cancel()
	cmd := exec.CommandContext(ctx, f.Python, "-B", "-c", script) // -B: nothing is written beside the code
	cmd.Dir, cmd.Stdin = "/", bytes.NewReader(in)
	out := &capped{stop: cancel}
	cmd.Stdout = out // its error output goes nowhere: a traceback can hold the password
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	kill := func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) } // with its children
	cmd.Cancel, cmd.WaitDelay = kill, time.Second
	err := cmd.Start()
	if err != nil {
		return nil, "python_failed"
	}
	err = cmd.Wait()
	_ = kill() // a child that stayed; none is the usual case
	switch {
	case out.over:
		return nil, "too_large"
	case errors.Is(ctx.Err(), context.DeadlineExceeded):
		return nil, "time_limit"
	case err != nil && !errors.Is(err, exec.ErrWaitDelay):
		return nil, "python_failed"
	}
	return out.said.Bytes(), ""
}

// ask runs facts.py. word says why there is no answer; nothing that Python said is in it.
func (f Facts) ask(ctx context.Context, question, address string) (a said, word string) {
	in, _ := json.Marshal(map[string]any{"question": question, "options": f.options(), "most": maxModules, "conf": f.Conf, "odoo": f.Odoo, "databases": f.Databases, "socket": f.Socket, "address": address, "port": f.Port, "role": f.Role})
	printed, word := f.python(ctx, factsScript, in)
	if word != "" {
		return a, word
	}
	d := json.NewDecoder(bytes.NewReader(printed))
	d.DisallowUnknownFields()
	if d.Decode(&a) != nil || d.Decode(new(any)) != io.EOF {
		return said{}, "bad_answer"
	}
	if a.Failed != nil {
		return said{Failed: a.Failed}, "python_failed"
	}
	if question == Modules && len(a.Databases) != len(f.Databases) {
		return said{}, "bad_answer"
	}
	if slices.ContainsFunc(a.Databases, func(rows [][3]string) bool { return len(rows) > maxModules }) {
		return said{}, "too_large" // never a shorter list
	}
	return a, ""
}

// page checks everything that Python said and cuts out one page. An error names a place in a list, never its text.
func (a said) page(question, from string, databases []string) (Result, error) {
	if !versionText.MatchString(a.Version) {
		return nil, errors.New("the version text of this Odoo cannot be used")
	}
	var entries []string // each begins with what it is sorted by
	r := Result{"result": {"facts"}, "version": {a.Version}}
	if question == OwnModules {
		for _, folder := range a.Own {
			found, err := os.ReadDir(folder)
			if err != nil {
				return nil, errors.New("the folder of Odoo's own modules cannot be read")
			}
			for i, m := range found {
				if !isModule(folder, m.Name()) {
					continue
				}
				if !moduleName.MatchString(m.Name()) {
					return nil, fmt.Errorf("entry %d of Odoo's own folder has a name that cannot be used", i+1)
				}
				entries = append(entries, m.Name())
			}
		}
	} else {
		if err := checkFolders(a.Folders); err != nil {
			return nil, err
		}
		for d, rows := range a.Databases {
			for i, row := range rows {
				name, state, version := row[0], row[1], row[2]
				if !moduleName.MatchString(name) || !slices.Contains(moduleStates, state) || version != "" && !versionText.MatchString(version) {
					return nil, fmt.Errorf("module %d of database %s has a name, state or version that cannot be used", i+1, databases[d])
				}
				at := "" // in none of the folders: it is installed and missing
				// The first copy is the one that Odoo loads.
				if n := slices.IndexFunc(a.Folders, func(folder string) bool { return isModule(folder, name) }); n >= 0 {
					at = strconv.Itoa(n)
				}
				entries = append(entries, strings.Join([]string{databases[d] + "/" + name, state, version, at}, ","))
			}
		}
		r["folders"], r["may_copy"] = a.Folders, []string{"no"}
		if a.MayCopy {
			r["may_copy"] = []string{"yes"}
		}
	}
	key := func(entry string) string { k, _, _ := strings.Cut(entry, ","); return k }
	slices.SortFunc(entries, func(x, y string) int { return strings.Compare(key(x), key(y)) })
	entries = slices.Compact(entries)
	mark := sha256.Sum256([]byte(strings.Join(slices.Concat([]string{a.Version}, r["may_copy"], r["folders"], entries), "\n")))
	r["fingerprint"] = []string{hex.EncodeToString(mark[:])}
	at, _ := slices.BinarySearchFunc(entries, from, func(entry, from string) int { return strings.Compare(key(entry), from) })
	end, size := at, 0
	for ; end < len(entries) && end-at < maxList; end++ {
		if size += len(entries[end]) + 3; size > pageBytes {
			break
		}
	}
	r["modules"] = entries[at:end]
	if end < len(entries) {
		r["next"] = []string{key(entries[end])}
	}
	return r, nil
}

// checkFolders: full paths that show as they are, few enough to go with every page.
func checkFolders(folders []string) error {
	size := 0
	for i, f := range folders {
		size += len(f) + 3
		if !filepath.IsAbs(f) || len(f) > 500 || strings.ContainsFunc(f, func(r rune) bool { return !unicode.IsPrint(r) || r == '"' || r == '\\' }) || size > folderRoom {
			return fmt.Errorf("add-ons folder %d has a name that cannot be used, or there are too many", i+1)
		}
	}
	return nil
}

func isModule(folder, name string) bool {
	info, err := os.Stat(filepath.Join(folder, name, "__manifest__.py"))
	return err == nil && info.Mode().IsRegular()
}
