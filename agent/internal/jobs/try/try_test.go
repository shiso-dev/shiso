package try

// The private check against a stand-in for Odoo: this test program, started as the service's Python.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
)

const secret = "planted-db-secret"

func TestMain(m *testing.M) {
	if mode := os.Getenv("FAKE_ODOO"); mode != "" {
		os.Exit(fakeOdoo(mode))
	}
	os.Exit(m.Run())
}

func say(line string) {
	fmt.Fprintf(os.Stderr, "2026-12-31 10:00:00,000 7 %s\n", line)
}

// fakeOdoo is the service's Python: asked with -c it is check.py's answer, else it is Odoo's server.
func fakeOdoo(mode string) int {
	if slices.Contains(os.Args, "-B") {
		if to := os.Getenv("FAKE_ARGS"); to != "" {
			in, _ := io.ReadAll(os.Stdin)
			os.WriteFile(to+".check", in, 0o600)
		}
		switch mode {
		case "missing":
			fmt.Print(`{"missing": 2}`)
		case "check_garbage":
			fmt.Print(`no answer`)
		case "check_endless":
			for {
				fmt.Print(strings.Repeat("x", 4096))
			}
		case "check_crash":
			return 1
		default:
			fmt.Print(`{"missing": 0}`)
		}
		return 0
	}
	if to := os.Getenv("FAKE_ARGS"); to != "" {
		text, _ := json.Marshal(os.Args[1:])
		f, _ := os.OpenFile(to, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
		fmt.Fprintf(f, "%s\n", text)
		f.Close()
	}
	port := ""
	for _, a := range os.Args {
		if v, ok := strings.CutPrefix(a, "--http-port="); ok {
			port = v
		}
	}
	switch mode {
	case "gone_made": // the role may create databases, and the template that it is given is not there
		say(`psycopg2.errors.InvalidCatalogName: template database "shiso-none" does not exist`)
		return 1
	case "gone_denied":
		say("INFO ? odoo.service.server: Could not determine if database prod exists, skipping auto-creation: permission denied to create database")
		say("CRITICAL prod odoo.service.server: Failed to initialize database `prod`.")
		return 1
	case "crash":
		say("CRITICAL db odoo.service.server: Failed to initialize database, password " + secret)
		return 1
	case "dies":
		say("INFO db odoo: password " + secret)
		return 1
	case "hang":
		time.Sleep(time.Hour)
	case "endless":
		for {
			say("INFO db odoo: " + strings.Repeat("x", 4096))
		}
	}
	lines := map[string]string{
		"critical":     "CRITICAL db odoo.modules.registry: Failed to load registry",
		"not_loaded":   "ERROR db odoo.modules.loading: Some modules are not loaded, some dependencies or manifest may be missing: ['x']",
		"inconsistent": "ERROR db odoo.modules.loading: Some modules have inconsistent states, some dependencies may be missing: ['x']",
		"invalid":      "WARNING db odoo.modules.graph: invalid module names, ignored: x",
		"password":     "INFO db odoo: db_password is " + secret,
	}
	if line := lines[mode]; line != "" {
		say(line)
	}
	if mode != "silent" {
		say("INFO db odoo.modules.loading: Modules loaded.")
	}
	l, err := net.Listen("tcp", "127.0.0.1:"+port)
	if err != nil {
		say("ERROR db odoo.service.server: Address already in use")
		time.Sleep(time.Hour)
	}
	http.Serve(l, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path != "/web/login":
			w.WriteHeader(404)
		case mode == "500":
			w.WriteHeader(500)
		case mode == "redirect":
			http.Redirect(w, r, "/web/database/selector", http.StatusSeeOther)
		default:
			w.Write([]byte("password"))
		}
	}))
	return 0
}

func trial(t *testing.T, mode string, change func(*Trial)) (code int, out string) {
	t.Helper()
	t.Setenv("FAKE_ODOO", mode)
	var b bytes.Buffer
	v := Trial{Databases: []string{"prod", "a.b"}, Conf: "/etc/odoo/odoo.conf", Role: "odoo", Port: 5432,
		Python: os.Args[0], Odoo: "/opt/odoo/odoo-bin", Options: []string{"--data-dir=/var/lib/odoo"},
		Current: t.TempDir(), UID: 1000, Limit: 20 * time.Second, FreePort: FreePort, Out: &b}
	if change != nil {
		change(&v)
	}
	code = v.Run()
	return code, b.String()
}

// only checks that the run failed with this word, or passed, and said nothing of Odoo's.
func only(t *testing.T, mode, word string, code int, out string) {
	t.Helper()
	want, wantCode := `"error":"`+word+`"`, 1
	if word == "" {
		want, wantCode = `"value":"passed"`, 0
	}
	if code != wantCode || !strings.Contains(out, want) {
		t.Errorf("%s: exit %d, want %s in %q", mode, code, want, out)
	}
	if strings.Contains(out, secret) || strings.Contains(out, "odoo.") {
		t.Errorf("%s: what Odoo wrote is in the output: %q", mode, out)
	}
}

// Rule 1: passes only with a login page of 200 and a log without the bad lines, for every database.
func TestItPassesOnlyWithALoginPageAndACleanLog(t *testing.T) {
	for mode, word := range map[string]string{"ok": "", "500": "no_login_page", "redirect": "no_login_page", "critical": "critical",
		"gone_made": "no_database", "gone_denied": "no_database", "not_loaded": "modules_not_loaded", "inconsistent": "inconsistent_states", "invalid": "invalid_module_names", "silent": "not_loaded"} {
		code, out := trial(t, mode, nil)
		only(t, mode, word, code, out)
	}
}

func TestOdooIsStartedForOneDatabaseOnLoopback(t *testing.T) {
	asked := filepath.Join(t.TempDir(), "args")
	t.Setenv("FAKE_ARGS", asked)
	port := 0
	code, out := trial(t, "ok", func(v *Trial) {
		v.FreePort = func() (p int, err error) { port, err = FreePort(); return port, err }
	})
	only(t, "ok", "", code, out)
	text, err := os.ReadFile(asked)
	if err != nil {
		t.Fatal(err)
	}
	runs := strings.Split(strings.TrimSpace(string(text)), "\n")
	if len(runs) != 2 {
		t.Fatalf("one start for each database: %s", text)
	}
	var got []string
	json.Unmarshal([]byte(runs[1]), &got)
	want := []string{"/opt/odoo/odoo-bin", "-c", "/etc/odoo/odoo.conf", "--db_user=odoo", "--db_port=5432", "--data-dir=/var/lib/odoo",
		"--load=", "--dev=", "--test-tags=", "--test-file=", "--load-language=", "--max-cron-threads=0", "--workers=0",
		"-d", "a.b", `--db-filter=^a\.b$`, "--http-interface=127.0.0.1", "--http-port=" + strconv.Itoa(port), "--db-template=shiso-none", "--logfile=", "--pidfile=", "--log-level=info", "--log-handler=:INFO"}
	if !slices.Equal(got, want) {
		t.Errorf("%q\nwant %q", got, want)
	}
	// The second Python loads a registry from the same odoo.conf: it is told the same.
	var check struct{ Options []string }
	in, _ := os.ReadFile(asked + ".check")
	json.Unmarshal(in, &check)
	if !slices.Equal(check.Options, want[3:13]) {
		t.Errorf("check.py got %q\nwant %q", check.Options, want[3:13])
	}
}

// Rule 2, the parent's half: what check.py counts, and an answer that is none.
func TestAFieldWithoutItsColumnFails(t *testing.T) {
	for mode, word := range map[string]string{"missing": "field_without_column", "check_garbage": "check_failed", "check_crash": "check_failed", "check_endless": "too_much_output"} {
		code, out := trial(t, mode, nil)
		only(t, mode, word, code, out)
	}
}

// Rule 3: another program has the port first. Its answer is never believed.
func TestAnAnswerOfAnotherProgramIsNeverBelieved(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	asked := 0
	go http.Serve(l, http.HandlerFunc(func(http.ResponseWriter, *http.Request) { asked++ }))
	code, out := trial(t, "ok", func(v *Trial) {
		v.FreePort = func() (int, error) { return l.Addr().(*net.TCPAddr).Port, nil }
	})
	only(t, "taken", "port_taken", code, out)
	if asked != 0 {
		t.Error("the other program was asked")
	}
}

// Rule 4: it never runs as root.
func TestItDoesNotRunAsRoot(t *testing.T) {
	asked := filepath.Join(t.TempDir(), "args")
	t.Setenv("FAKE_ARGS", asked)
	code, out := trial(t, "ok", func(v *Trial) { v.UID = 0 })
	only(t, "root", "root", code, out)
	if _, err := os.Lstat(asked); err == nil {
		t.Error("Odoo was started as root")
	}
}

// Rule 5: a password that Odoo writes is in nothing that the job says.
func TestNoPasswordInTheOutput(t *testing.T) {
	for mode, word := range map[string]string{"password": "", "crash": "critical", "dies": "odoo_stopped"} {
		code, out := trial(t, mode, nil)
		only(t, mode, word, code, out)
	}
}

// Rule 6: a hanging, crashing or endlessly writing add-on ends with "failed".
func TestAHangingOrEndlessOdooEnds(t *testing.T) {
	for mode, word := range map[string]string{"hang": "time_limit", "endless": "too_much_output"} {
		start := time.Now()
		code, out := trial(t, mode, func(v *Trial) {
			if mode == "hang" {
				v.Limit = time.Second
			}
		})
		only(t, mode, word, code, out)
		if time.Since(start) > 15*time.Second {
			t.Errorf("%s took %s", mode, time.Since(start))
		}
	}
}

// check.py itself, in a real Python with an Odoo that the test writes: one field of a module below the release has no
// column; the fields of other modules, of a model without a table of its own and unstored ones do not count.
func TestCheckPyCountsStoredFieldsWithoutAColumn(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("no python3 here")
	}
	root, release := t.TempDir(), t.TempDir()
	write := func(path, text string) {
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for path, text := range map[string]string{
		"odoo/__init__.py": "", "odoo/tools/__init__.py": "", "odoo/modules/__init__.py": "", "odoo/addons/__init__.py": "",
		"odoo/tools/config.py":   "class C:\n    def parse_config(self, args):\n        print('add-ons print')\nconfig = C()\n",
		"odoo/modules/module.py": "def initialize_sys_path():\n    pass\n",
		"odoo/modules/registry.py": `import sys, types

def module(name, path):
    m = types.ModuleType(name)
    m.__path__ = [path]
    sys.modules['odoo.addons.' + name] = m

class Field:
    def __init__(self, name, modules, store=True, column_type=('int4', 'int4')):
        self.name, self._modules, self.store, self.column_type = name, modules, store, column_type

def model(table, fields, auto=True, abstract=False):
    return type(table, (), {'_table': table, '_auto': auto, '_abstract': abstract, '_fields': {f.name: f for f in fields}})

class Cursor:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def execute(self, query): pass
    def fetchall(self): return [('sale', 'id'), ('sale', 'there')]

class Registry(dict):
    def __init__(self, database):
        print('loading', database)
        module('mine', RELEASE + '/mine')
        module('base', '/usr/lib/odoo/base')
        self['sale'] = model('sale', [Field('id', ('base',)), Field('there', ('mine',)), Field('new', ('base', 'mine')),
            Field('theirs', ('base',)), Field('lines', ('mine',), column_type=None), Field('computed', ('mine',), store=False)])
        self['view'] = model('view', [Field('x', ('mine',))], auto=False)
        self['mixin'] = model('mixin', [Field('y', ('mine',))], abstract=True)
    def cursor(self):
        return Cursor()
`,
	} {
		write(filepath.Join(root, path), strings.ReplaceAll(text, "RELEASE", strconv.Quote(release)))
	}
	current := filepath.Join(t.TempDir(), "current")
	if err := os.Symlink(release, current); err != nil {
		t.Fatal(err)
	}
	in, _ := json.Marshal(map[string]any{"odoo": root + "/odoo-bin", "conf": "/dev/null", "options": []string{}, "database": "prod", "current": current})
	cmd := exec.Command(python, "-B", "-c", checkScript)
	cmd.Stdin = bytes.NewReader(in)
	said, err := cmd.Output()
	if string(said) != `{"missing": 1}` {
		t.Errorf("%q %v", said, err)
	}
}
