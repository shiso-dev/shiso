package discover

import (
	"context"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"unicode"
	"unicode/utf8"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

const (
	maxUnits       = 64
	showProperties = "Id,LoadState,ActiveState,SubState,UnitFileState,FragmentPath,MainPID,User"
)

var unitProps = strings.Split(showProperties, ",")

// Systemd is `discover.systemd`: the service units whose name mentions odoo or whose main process
// runs odoo-bin, with their states, the user, the main PID and, from
// /proc/<pid>/cmdline, the interpreter (argv[0], not verified) and the configuration path of the
// command line. The command line is reported without option values. `listens` are the ports the
// service really has: what its configuration says may be another program's.
func Systemd(ctx context.Context, env Env) (M, error) {
	pr := probes{}
	pr.ok("units")
	pr.ok("cmdline")
	units := newCap(maxUnits)
	list, err := env.H.ListUnits(ctx)
	if err != nil {
		pr.note("units", classify(err, "", kindExact))
	}
	listening := sync.OnceValues(func() ([]listener, error) { return listeners(env) })
	for _, u := range list.Units {
		if helper.IsJobUnit(u.Name) { // it may carry an Odoo service's name
			continue
		}
		if !strings.Contains(strings.ToLower(u.Name), "odoo") && !runsOdooBin(ctx, env, u.Name) {
			continue
		}
		if len(units.items) >= maxUnits {
			units.count++
			continue
		}
		units.add(unitEntry(ctx, env, pr, u.Name, listening))
	}
	out, ferr := fit(func() M {
		return M{"units": units.value(), "services_known": int64(list.Count), "services_truncated": list.Truncated, "probes": pr.value()}
	}, units)
	return out, ferr
}

func unitEntry(ctx context.Context, env Env, pr probes, name string, listening func() ([]listener, error)) M {
	e := M{"unit": name}
	text, err := env.H.SystemdShow(ctx, name, unitProps...)
	if err != nil {
		o := classify(err, "", kindExact)
		pr.note("units", o)
		e["status"], e["detail"] = o.status, o.detail
		return e
	}
	e["status"] = StatusOK
	props := map[string]string{}
	for _, line := range strings.Split(text, "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			props[k] = v
		}
	}
	for field, key := range map[string]string{"load_state": "LoadState", "active_state": "ActiveState", "sub_state": "SubState",
		"unit_file_state": "UnitFileState", "fragment_path": "FragmentPath", "user": "User"} {
		e[field] = trim(props[key], 256)
	}
	pid, _ := strconv.ParseInt(props["MainPID"], 10, 64)
	e["main_pid"] = pid
	if pid <= 0 {
		return e
	}
	raw, err := env.Cmdline(pid)
	if err != nil {
		pr.note("cmdline", outcome{status: StatusError, detail: "proc_unreadable"})
		e["process_status"] = StatusError
		return e
	}
	e["process_status"] = StatusOK
	files, unread := unitFiles(ctx, env, name, props["FragmentPath"])
	lines := unitLines(files)
	texts := make([]string, len(lines))
	for i, l := range lines {
		texts[i] = l.text
	}
	argv := strings.Split(strings.TrimRight(string(raw), "\x00"), "\x00")
	process := describeArgv(argv, variableOptions(texts)...)
	addUnitDatabase(process, argv, lines, unread)
	e["process"] = process
	if env.Proc == nil {
		return e
	}
	all, err := listening()
	if err == nil {
		var ports []any
		if ports, err = portsOf(env, pid, all); err == nil {
			e["listens"] = ports
			return e
		}
	}
	pr.note("cmdline", outcome{status: StatusError, detail: "proc_unreadable"})
	return e
}

// Blanks after the backslash that ends a line: whether systemd joins the next line is not sure here.
var blankAfterBackslash = regexp.MustCompile(`(?m)^[ \t]*[^#; \t\r\n].*\\[ \t]+\r?$`)

// readInAnotherWay: systemd may split or drop lines of this file in another way than they are read
// here. It only ever makes the answer "not known".
func readInAnotherWay(data []byte) bool {
	text := strings.ReplaceAll(strings.TrimPrefix(string(data), "\ufeff"), "\r\n", "\n")
	odd := func(r rune) bool {
		return r != '\t' && r != '\n' && unicode.IsControl(r) || r > unicode.MaxASCII && unicode.IsSpace(r)
	}
	if !utf8.ValidString(text) || strings.IndexFunc(text, odd) >= 0 || blankAfterBackslash.MatchString(text) {
		return true
	}
	return slices.ContainsFunc(strings.Split(text, "\n"), func(l string) bool {
		l = strings.TrimSpace(l)
		return strings.HasPrefix(l, "[") && !strings.HasSuffix(l, "]") // systemd drops the rest of the file
	})
}

// unitFiles are the unit's own file and its drop-ins, in the order in which systemd applies them.
// `unread`: one of them, or their list, could not be had or cannot be split into lines for sure, so something else can set things too. That is
// no failed probe: a server with a unit of this kind is an ordinary one.
func unitFiles(ctx context.Context, env Env, name, fragment string) (files []string, unread bool) {
	read := func(data []byte, err error) {
		files, unread = append(files, string(data)), unread || err != nil || readInAnotherWay(data)
	}
	read(env.H.ReadFile(ctx, fragment))
	// Asked alone: an older helper does not know the property and refuses the whole request.
	text, err := env.H.SystemdShow(ctx, name, "DropInPaths")
	if err != nil {
		return files, true
	}
	_, paths, _ := strings.Cut(text, "DropInPaths=")
	paths, _, _ = strings.Cut(paths, "\n")
	for _, p := range strings.Fields(paths) {
		read(env.H.ReadDropIn(ctx, name, p))
	}
	return files, unread
}

type unitLine struct{ directive, value, text string }

// unitLines are the lines of a unit's files that still count, by systemd's rules: in [Service], an
// empty value takes back every earlier line of its directive. A line of another section has no
// directive here: it sets and clears nothing.
func unitLines(files []string) []unitLine {
	var kept []unitLine
	for _, file := range files {
		section := ""
		for _, text := range logicalLines(strings.TrimPrefix(file, "\ufeff")) {
			if strings.HasPrefix(text, "[") && strings.HasSuffix(text, "]") {
				section = text
				continue
			}
			directive, value, assigns := strings.Cut(text, "=") // systemd allows blanks around it
			l := unitLine{strings.TrimSpace(directive), strings.TrimSpace(value), text}
			switch {
			case section != "[Service]":
				l.directive = ""
			case assigns && l.value == "":
				kept = slices.DeleteFunc(kept, func(k unitLine) bool { return k.directive == l.directive })
				continue
			}
			kept = append(kept, l)
		}
	}
	return kept
}

// logicalLines joins the lines that end in a backslash, as systemd does, and leaves out comments,
// also those inside such a line.
func logicalLines(file string) []string {
	var lines []string
	joined := ""
	for _, l := range strings.Split(file, "\n") {
		l = strings.TrimSpace(l)
		if l != "" && (l[0] == '#' || l[0] == ';') {
			continue
		}
		if (len(l)-len(strings.TrimRight(l, `\`)))%2 == 1 {
			joined += l[:len(l)-1] + " "
			continue
		}
		if l = strings.TrimSpace(joined + l); l != "" {
			lines = append(lines, l)
		}
		joined = ""
	}
	if joined = strings.TrimSpace(joined); joined != "" {
		lines = append(lines, joined)
	}
	return lines
}

// runsOdooBin: the unit's main process has odoo-bin on its command line (OPS-14). A unit that
// cannot be read is not an Odoo service; it raises no probe, since it was never asked about.
func runsOdooBin(ctx context.Context, env Env, name string) bool {
	text, err := env.H.SystemdShow(ctx, name, "MainPID")
	if err != nil {
		return false
	}
	_, v, _ := strings.Cut(text, "MainPID=")
	pid, _ := strconv.ParseInt(strings.TrimSpace(strings.SplitN(v, "\n", 2)[0]), 10, 64)
	if pid <= 0 {
		return false
	}
	raw, err := env.Cmdline(pid)
	return err == nil && strings.Contains(string(raw), "odoo-bin")
}
