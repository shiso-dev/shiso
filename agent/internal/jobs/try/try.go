// Package try is the private check of a release before a deploy: the service's own Odoo is started on each database,
// beside the running one, and has to answer. It runs as Odoo's user and beside the client's code, so what it says is
// that code's word. Nothing that Odoo writes is ever repeated: a password can be in it.
package try

import (
	"bytes"
	"context"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

//go:embed check.py
var checkScript string

// maxSaid are the bytes that one Python may write; more than that ends it.
const maxSaid = 16 << 20

// loaded is what Odoo writes when a registry is whole: without it, its log did not come here.
const loaded = "Modules loaded."

// noTemplate names no database: Odoo makes a database that is gone anew, and with this template it cannot.
const noTemplate = "shiso-none"

// bad are what Odoo writes when it did not load everything, and the word for each.
var bad = []struct{ text, word string }{
	// The database is gone: what Odoo says when its role may create none, and when it may, the name of the template.
	{"skipping auto-creation", "no_database"},
	{noTemplate, "no_database"},
	{"CRITICAL", "critical"},
	{"Some modules are not loaded", "modules_not_loaded"},
	{"inconsistent states", "inconsistent_states"},
	{"invalid module names", "invalid_module_names"},
}

// closed keeps to Odoo alone what odoo.conf or a variable would start beside it: the command line wins over both. An
// empty --load is each series' own list, without the add-ons of the server.
var closed = []string{"--load=", "--dev=", "--test-tags=", "--test-file=", "--load-language=", "--max-cron-threads=0", "--workers=0"}

// words are all that a trial says of why it failed: the code that runs beside it cannot make one up.
var words = []string{"bad_list", "check_failed", "field_without_column", "no_login_page", "no_port", "not_loaded",
	"odoo_stopped", "port_taken", "python_failed", "root", "time_limit", "too_much_output"}

// Known says whether a trial has this word.
func Known(word string) bool {
	return slices.Contains(words, word) || slices.ContainsFunc(bad, func(b struct{ text, word string }) bool { return b.word == word })
}

// Trial is what the job has from the administrator's list and from its unit.
type Trial struct {
	Databases    []string
	Conf, Role   string
	Port         int
	Python, Odoo string   // the service's interpreter and start script
	Options      []string // what the service's start command says of the folders
	Current      string   // the folder of the running release
	UID          int
	Limit        time.Duration // for each database
	FreePort     func() (int, error)
	Out          io.Writer
}

// Run checks every database, and ends at the first that fails.
func (t Trial) Run() int {
	out := deploy.Output{W: t.Out}
	out.Start("") // the unit is asked nothing, so its lines answer no request
	if t.UID == 0 {
		out.Fail("root")
		return 1
	}
	for _, database := range t.Databases {
		if word := t.database(database); word != "" {
			out.Fail(word)
			return 1
		}
	}
	out.Done(deploy.Result{"result": {"passed"}})
	return 0
}

func (t Trial) database(database string) (word string) {
	ctx, cancel := context.WithTimeout(context.Background(), t.Limit)
	defer cancel()
	if word := t.serve(ctx, database); word != "" {
		return word
	}
	return t.columns(ctx, database)
}

// options are what both Pythons are told.
func (t Trial) options() []string {
	return slices.Concat([]string{"--db_user=" + t.Role, "--db_port=" + strconv.Itoa(t.Port)}, t.Options, closed)
}

// serve starts Odoo for this database alone on a port of the loopback address, asks it for the login page, ends it, and
// reads what it wrote.
func (t Trial) serve(ctx context.Context, database string) string {
	port, err := t.FreePort()
	if err != nil {
		return "no_port"
	}
	args := slices.Concat([]string{t.Odoo, "-c", t.Conf}, t.options(), []string{
		"-d", database, "--db-filter=^" + regexp.QuoteMeta(database) + "$",
		"--http-interface=127.0.0.1", "--http-port=" + strconv.Itoa(port),
		"--db-template=" + noTemplate, "--logfile=", "--pidfile=", "--log-level=info", "--log-handler=:INFO", // over what odoo.conf says
	})
	ctx, cancel := context.WithCancel(ctx) // too much output ends it
	defer cancel()
	log := &output{stop: cancel}
	cmd := command(ctx, t.Python, args)
	cmd.Stdout, cmd.Stderr = log, log
	if err := cmd.Start(); err != nil {
		return "python_failed"
	}
	ended := make(chan struct{})
	go func() {
		defer close(ended)
		_ = cmd.Wait() // it is killed below, so how it ended says nothing
	}()
	word := answer(ctx, cmd.Process.Pid, port, ended)
	_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
	<-ended // the log is whole now
	return log.judge(word)
}

// command is a Python in a group of its own, which ends with all its children.
func command(ctx context.Context, python string, args []string) *exec.Cmd {
	cmd := exec.CommandContext(ctx, python, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	cmd.WaitDelay = time.Second
	return cmd
}

// answer asks for the login page until there is an answer. An answer counts only when the process that was started is
// what listens on the port: another program can take it first.
func answer(ctx context.Context, pid, port int, ended <-chan struct{}) string {
	client := &http.Client{Transport: &http.Transport{DisableKeepAlives: true}, // no proxy
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	page := fmt.Sprintf("http://127.0.0.1:%d/web/login", port)
	for {
		select {
		case <-ctx.Done():
			return "time_limit"
		case <-ended:
			if ctx.Err() != nil { // the time limit is what ended it
				return "time_limit"
			}
			return "odoo_stopped"
		case <-time.After(100 * time.Millisecond):
		}
		switch mine, taken := Listening("/", []string{strconv.Itoa(pid)}, port, nil); {
		case !taken:
			continue
		case !mine:
			return "port_taken"
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, page, nil)
		if err != nil {
			return "no_login_page"
		}
		resp, err := client.Do(req)
		if err != nil {
			continue
		}
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<20))
		resp.Body.Close()
		if mine, _ := Listening("/", []string{strconv.Itoa(pid)}, port, nil); !mine {
			return "port_taken"
		}
		if resp.StatusCode != http.StatusOK {
			return "no_login_page"
		}
		return ""
	}
}

// listening: whether anything listens on the port, and whether all that does is a socket of this process.
// Listening says whether something listens on the port, and whether only these processes do. root is "/". on says
// which addresses count; nil: every one.
func Listening(root string, pids []string, port int, on func(netip.Addr) bool) (mine, taken bool) {
	var sockets []string // that listen on the port
	for _, table := range []string{"/proc/net/tcp", "/proc/net/tcp6"} {
		text, _ := os.ReadFile(filepath.Join(root, table))
		for _, line := range strings.Split(string(text), "\n") {
			f := strings.Fields(line)
			if len(f) < 10 || f[3] != "0A" { // 0A: it listens
				continue
			}
			address, at, _ := strings.Cut(f[1], ":")
			if on != nil && !on(socketAddress(address)) {
				continue
			}
			if number, err := hex.DecodeString(at); err != nil || len(number) != 2 || int(number[0])<<8|int(number[1]) != port {
				continue
			}
			sockets = append(sockets, "socket:["+f[9]+"]")
		}
	}
	// Its files after the tables: a socket that began to listen meanwhile is in them.
	own := map[string]bool{}
	for _, pid := range pids {
		folder := filepath.Join(root, "proc", pid, "fd")
		files, _ := os.ReadDir(folder)
		for _, f := range files {
			if target, err := os.Readlink(filepath.Join(folder, f.Name())); err == nil {
				own[target] = true
			}
		}
	}
	others := slices.ContainsFunc(sockets, func(socket string) bool { return !own[socket] })
	return len(sockets) > 0 && !others, len(sockets) > 0
}

// socketAddress reads an address of the kernel's table, which writes each four bytes of it backwards.
func socketAddress(text string) netip.Addr {
	raw, err := hex.DecodeString(text)
	if err != nil || len(raw)%4 != 0 {
		return netip.Addr{}
	}
	for i := 0; i < len(raw); i += 4 {
		slices.Reverse(raw[i : i+4])
	}
	address, _ := netip.AddrFromSlice(raw)
	return address
}

// FreePort is a port of the loopback address that nothing listens on now.
func FreePort() (int, error) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return 0, err
	}
	defer l.Close()
	return l.Addr().(*net.TCPAddr).Port, nil
}

// columns asks check.py whether every stored field of the release has its column.
func (t Trial) columns(ctx context.Context, database string) string {
	in, _ := json.Marshal(map[string]any{"odoo": t.Odoo, "conf": t.Conf, "options": t.options(), "database": database, "current": t.Current})
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	said := &output{stop: cancel, keep: true}
	cmd := command(ctx, t.Python, []string{"-B", "-c", checkScript}) // -B: nothing is written beside the code
	cmd.Stdin, cmd.Stdout = bytes.NewReader(in), said                // its error output goes nowhere
	err := cmd.Run()
	if cmd.Process != nil {
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) // a child that stayed; none is the usual case
	}
	var a struct {
		Missing *int `json:"missing"`
	}
	switch {
	case said.over:
		return "too_much_output"
	case errors.Is(ctx.Err(), context.DeadlineExceeded):
		return "time_limit"
	case err != nil && !errors.Is(err, exec.ErrWaitDelay), json.Unmarshal(said.said.Bytes(), &a) != nil, a.Missing == nil:
		return "check_failed"
	case *a.Missing != 0:
		return "field_without_column"
	}
	return ""
}

// output is what a Python writes, up to a limit. It looks for the lines of bad as they come, so that none of a long
// log is kept.
type output struct {
	stop   func()
	keep   bool
	said   bytes.Buffer // not embedded: its ReadFrom would go past the limit
	size   int
	over   bool
	tail   []byte // the end of what came before, for a text that comes in two pieces
	found  []bool // by the place in bad
	loaded bool
}

func (o *output) Write(p []byte) (int, error) {
	if o.size += len(p); o.size > maxSaid {
		o.over = true
		o.stop()
		return 0, errors.New("too much")
	}
	if o.keep {
		return o.said.Write(p)
	}
	if o.found == nil {
		o.found = make([]bool, len(bad))
	}
	text := append(o.tail, p...)
	for i, b := range bad {
		o.found[i] = o.found[i] || bytes.Contains(text, []byte(b.text))
	}
	o.loaded = o.loaded || bytes.Contains(text, []byte(loaded))
	o.tail = bytes.Clone(text[max(0, len(text)-64):]) // longer than every text that is looked for
	return len(p), nil
}

// judge is the word for the run of an Odoo that ended with this word of answer.
func (o *output) judge(word string) string {
	switch {
	case o.over:
		return "too_much_output"
	case word == "port_taken":
		return word
	}
	if i := slices.Index(o.found, true); i >= 0 {
		return bad[i].word
	}
	if word == "" && !o.loaded {
		return "not_loaded"
	}
	return word
}
