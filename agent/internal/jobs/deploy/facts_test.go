package deploy

// `job run facts` against a real Python with an Odoo and a driver of PostgreSQL that the test writes.

import (
	"bytes"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

const dbSecret = "planted-db-secret"

var secrets = []string{dbSecret, "planted-master-secret", "planted-api-key"}

// odooFake is an Odoo as facts sees one: release, addons with its path, config and initialize_sys_path, and psycopg2.
type odooFake struct {
	t        *testing.T
	root     string
	requests string
	rows     string // of ir_module_module, as Python writes them
	more     func(*Facts)
}

func newOdooFake(t *testing.T) *odooFake {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3 here")
	}
	w := &odooFake{t: t, root: t.TempDir(), requests: t.TempDir(), rows: `[("sale", "installed", "19.0.1.0"), ("acme", "to upgrade", "19.0.1.0"), ("gone", "to install", None)]`}
	w.write("odoo/__init__.py", "")
	w.write("odoo/release.py", "version = '20.0+e-20260924'\n")
	w.write("odoo/addons/__init__.py", "")
	w.write("odoo/tools/__init__.py", "")
	w.write("odoo/tools/config.py", `import configparser
class _Config(dict):
    def _parse_config(self, args):
        parser = configparser.RawConfigParser()
        parser.read(args[args.index('-c') + 1])
        self.update(parser.items('options'))
        self.update((o[2:].partition('=')[0].replace('-', '_'), o.partition('=')[2]) for o in args if o.startswith('--'))
config = _Config()
`)
	w.write("odoo/modules/__init__.py", "")
	w.write("odoo/modules/module.py", `import os
import odoo.addons
from odoo.tools.config import config
def initialize_sys_path():
    for p in [config['data_dir'] + '/addons/20.0'] + config['addons_path'].split(','):
        p = os.path.abspath(p.strip())
        if p not in odoo.addons.__path__:
            odoo.addons.__path__.append(p)
`)
	w.driver("")
	for _, m := range []string{"odoo/addons/sale", "odoo/addons/base", "data/addons/20.0/gone", "custom/acme", "custom/sale"} {
		w.write(m+"/__manifest__.py", "{}")
		w.write(m+"/__init__.py", fmt.Sprintf("open(%q, 'w')\n", w.root+"/loaded")) // says when it is loaded
	}
	w.write("odoo.conf", "[options]\nadmin_passwd = planted-master-secret\ndb_password = "+dbSecret+"\nsome_api_key = planted-api-key\ndata_dir = "+w.root+"/data\naddons_path = "+w.root+"/custom\n")
	w.write("bin/odoo-bin", "")
	return w
}

// driver is psycopg2; before is what its connect does first.
func (w *odooFake) driver(before string) {
	w.write("bin/psycopg2.py", `import os, sys
ROWS = `+w.rows+`
class _Cursor:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def execute(self, query, *a): self.query = query
    def fetchmany(self, n): return ROWS[:n]
    def fetchone(self): return (self.may,)
class _Connection:
    def __init__(self, may): self.may = may
    def set_session(self, **kw): pass
    def set_client_encoding(self, name): pass
    def cursor(self):
        c = _Cursor()
        c.may = self.may
        return c
    def close(self): pass
def connect(**kw):
    with open(`+fmt.Sprintf("%q", w.root+"/seen")+`, 'a') as seen:
        seen.write(repr(sys.argv) + repr(dict(os.environ)) + open('/proc/self/cmdline').read())
    with open(`+fmt.Sprintf("%q", w.root+"/given")+`, 'a') as given:
        given.write(repr(sorted(kw.items())) + '\n')
`+before+`
    return _Connection(kw['dbname'] != 'closed')
`)
}

func (w *odooFake) write(path, text string) {
	w.t.Helper()
	at := filepath.Join(w.root, path)
	os.MkdirAll(filepath.Dir(at), 0o755)
	if err := os.WriteFile(at, []byte(text), 0o644); err != nil {
		w.t.Fatal(err)
	}
}

func (w *odooFake) read(path string) string {
	b, _ := os.ReadFile(filepath.Join(w.root, path))
	return string(b)
}

func (w *odooFake) run(request string) (code int, out string) {
	w.t.Helper()
	if request != "" {
		os.WriteFile(filepath.Join(w.requests, RequestFile), []byte(request), 0o644)
	}
	folder, err := os.OpenRoot(w.requests)
	if err != nil {
		w.t.Fatal(err)
	}
	defer folder.Close()
	var b bytes.Buffer
	f := Facts{Environment: 41, Databases: []string{"prod"}, Conf: w.root + "/odoo.conf", Socket: "/run/postgresql", Port: 5432, Role: "odoo",
		Python: "python3", Odoo: w.root + "/bin/odoo-bin", Request: folder, Limit: 5 * time.Second, Out: &b}
	if w.more != nil {
		w.more(&f)
	}
	// The job's error output is the server's journal too.
	errs, err := os.CreateTemp(w.t.TempDir(), "errors")
	if err != nil {
		w.t.Fatal(err)
	}
	defer errs.Close()
	was := os.Stderr
	os.Stderr = errs
	defer func() { os.Stderr = was }()
	code = f.Run()
	if _, err := os.Lstat(filepath.Join(w.root, "loaded")); err == nil {
		w.t.Error("an add-on was loaded")
	}
	said, err := os.ReadFile(errs.Name())
	if err != nil {
		w.t.Fatal(err)
	}
	for _, s := range secrets {
		if strings.Contains(b.String()+string(said), s) {
			w.t.Errorf("a secret in the output or the error output: %s%s", b.String(), said)
		}
	}
	return code, b.String()
}

func (w *odooFake) facts(question, from string) Result {
	w.t.Helper()
	code, out := w.run(NewFacts(id, question, from))
	r, ended, err := gather(strings.Split(strings.TrimSuffix(out, "\n"), "\n"))
	if code != 0 || !ended || err != nil {
		w.t.Fatalf("%d %v %v: %s", code, ended, err, out)
	}
	return r
}

func TestTheModulesOfAnOdoo(t *testing.T) {
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	r := w.facts("modules", "")
	folders := []string{w.root + "/odoo/addons", w.root + "/data/addons/20.0", w.root + "/custom"}
	want := Result{"result": {"facts"}, "environment": {"41"}, "version": {"20.0+e-20260924"}, "may_copy": {"yes"}, "folders": folders,
		// Odoo's own copy of sale counts, not the project's.
		"modules": {"prod/acme,to upgrade,19.0.1.0,2", "prod/gone,to install,,1", "prod/sale,installed,19.0.1.0,0"}, "fingerprint": r["fingerprint"]}
	for k := range want {
		if !slices.Equal(r[k], want[k]) {
			t.Errorf("%s: %q, want %q", k, r[k], want[k])
		}
	}
	if len(r) != len(want) || len(r["fingerprint"]) != 1 || len(r["fingerprint"][0]) != 64 {
		t.Errorf("%v", r)
	}
	// The password of odoo.conf goes to PostgreSQL, and nowhere else.
	if given := w.read("given"); !strings.Contains(given, "('password', '"+dbSecret+"')") || !strings.Contains(given, "('user', 'odoo')") || !strings.Contains(given, "('host', '/run/postgresql')") {
		t.Errorf("given to the driver: %s", given)
	}
	for _, s := range secrets {
		if strings.Contains(w.read("seen"), s) {
			t.Errorf("%s in an argument or the environment", s)
		}
	}
	if _, err := os.Lstat(filepath.Join(w.requests, RequestFile)); err != nil {
		t.Errorf("the request is the agent's to delete: %v", err)
	}
	own := w.facts("own_modules", "")
	if !slices.Equal(own["modules"], []string{"base", "sale"}) || own["may_copy"] != nil || own["folders"] != nil || own["version"][0] != "20.0+e-20260924" {
		t.Errorf("own: %v", own)
	}
}

func TestAListOfModulesComesInPages(t *testing.T) {
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	w.rows = `[("m%05d" % i, "installed", "19.0.1.0") for i in range(3000, 0, -1)]`
	w.driver("")
	var all []string
	marks := map[string]bool{}
	from, pages := "", 0
	for {
		r := w.facts("modules", from)
		all, pages = append(all, r["modules"]...), pages+1
		marks[r["fingerprint"][0]] = true
		if len(r["next"]) == 0 {
			break
		}
		from = r["next"][0]
	}
	if len(all) != 3000 || !slices.IsSorted(all) || len(marks) != 1 || pages < 3 {
		t.Errorf("%d modules, %d pages, %d marks", len(all), pages, len(marks))
	}
	w.rows = `[("m00001", "installed", "19.0.2.0")]`
	w.driver("")
	if r := w.facts("modules", ""); marks[r["fingerprint"][0]] {
		t.Error("another list has the same mark")
	}
}

// F1: a planted password stays away, also when Python stops with a traceback that holds it.
func TestNoSecretComesOutOfAFailure(t *testing.T) {
	for what, before := range map[string]string{
		"a traceback":      "    raise ValueError(kw['password'])",
		"printed":          "    print(kw['password'])",
		"written to error": "    sys.stderr.write(kw['password']); sys.stderr.flush(); os._exit(1)",
	} {
		w := newOdooFake(t)
		t.Setenv("PYTHONPATH", w.root)
		w.driver(before)
		if code, out := w.run(NewFacts(id, "modules", "")); code == 0 || !strings.Contains(out, `"event":"failed"`) {
			t.Errorf("%s: %d %s", what, code, out)
		}
	}
}

// F2: whatever code of the project makes Python say or do, the answer is "failed" with a word, and nothing of it.
func TestWhatPythonSaysIsNotBelieved(t *testing.T) {
	for what, c := range map[string]struct{ before, word string }{
		"a false end line":   {`    print('{"v":1,"event":"done","parts":0}')`, "bad_answer"},
		"10 MB":              {"    sys.stdout.write('x' * (10 << 20))", "too_large"},
		"never ends":         {"    import time; time.sleep(60)", "time_limit"},
		"a child that stays": {"    import subprocess; subprocess.Popen(['sleep', '60']); raise SystemExit(0)", "bad_answer"},
		"no database":        {"    raise Exception('could not connect')", "python_failed"},
	} {
		w := newOdooFake(t)
		t.Setenv("PYTHONPATH", w.root)
		w.driver(c.before)
		start := time.Now()
		code, out := w.run(NewFacts(id, "modules", ""))
		if want := `{"v":1,"event":"started","id":"` + id + `"}` + "\n" + `{"v":1,"event":"failed","error":"` + c.word + `"}` + "\n"; code == 0 || out != want || time.Since(start) > 20*time.Second {
			t.Errorf("%s: %d %s", what, code, out)
		}
	}
}

// F4: a name or a version that could be read as something else is refused by its place, and never shown.
func TestANameThatCannotBeUsedIsRefusedByItsPlace(t *testing.T) {
	bad := map[string]string{"a comma": "a,b", "a quote": `a'b`, "a double quote": `a"b`, "a line break": "a\nb", "a leading dash": "-rf", "5,000 characters": strings.Repeat("z", 5000), "a slash": "a/b", "empty": ""}
	for what, text := range bad {
		for _, field := range []string{"name", "version"} {
			if field == "version" && text == "" {
				continue // a module that is to be installed has none
			}
			w := newOdooFake(t)
			t.Setenv("PYTHONPATH", w.root)
			row := []string{"zz", "installed", "19.0"}
			row[map[string]int{"name": 0, "version": 2}[field]] = text
			w.rows = fmt.Sprintf(`[("aa", "installed", "19.0"), (%q, %q, %q)]`, row[0], row[1], row[2])
			w.driver("")
			r := w.facts("modules", "")
			if r["result"][0] != "refused" || r["modules"] != nil || len(r["reason"]) != 1 || !strings.Contains(r["reason"][0], "2 of database prod") || text != "" && len(text) > 1 && strings.Contains(r["reason"][0], text) {
				t.Errorf("%s in the %s: %v", what, field, r)
			}
		}
	}
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	w.rows = `[("aa", "planted-api-key", "19.0")]`
	w.driver("")
	if r := w.facts("modules", ""); r["result"][0] != "refused" {
		t.Errorf("a state nobody knows: %v", r)
	}
}

func TestFactsTakesNoOtherRequest(t *testing.T) {
	w := newOdooFake(t)
	for what, text := range map[string]string{"a check": NewCheck(id), "no question": `{"id":"` + id + `","request":"modules","version":2}`,
		"another question": NewFacts(id, "passwords", ""), "a from that is no name": NewFacts(id, "modules", "a b"), "broken": "{"} {
		if code, out := w.run(text); code == 0 || !strings.Contains(out, `"error":"bad_request"`) || w.read("given") != "" {
			t.Errorf("%s: %d %s", what, code, out)
		}
	}
	os.Remove(filepath.Join(w.requests, RequestFile))
	if code, out := w.run(""); code != 0 || out != `{"v":1,"event":"done"}`+"\n" {
		t.Errorf("no request: %d %s", code, out)
	}
}

// What the service's start command says counts over odoo.conf, as Odoo itself has it.
func TestWhatTheStartCommandSaysCounts(t *testing.T) {
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	w.write("elsewhere/acme/__manifest__.py", "{}")
	w.write("odoo.conf", "[options]\ndb_user = of_the_file\ndb_port = 1111\ndata_dir = "+w.root+"/nowhere\naddons_path = "+w.root+"/custom\n")
	w.more = func(f *Facts) { f.AddonsPath, f.DataDir = w.root+"/elsewhere", w.root+"/data" }
	r := w.facts("modules", "")
	if !slices.Equal(r["folders"], []string{w.root + "/odoo/addons", w.root + "/data/addons/20.0", w.root + "/elsewhere"}) || !slices.Contains(r["modules"], "prod/acme,to upgrade,19.0.1.0,2") {
		t.Errorf("%v", r)
	}
	// The list has the role and the port as the command line and the file give them together.
	if given := w.read("given"); !strings.Contains(given, "('user', 'odoo')") || !strings.Contains(given, "('port', 5432)") {
		t.Errorf("given to the driver: %s", given)
	}
}

func TestMoreModulesThanAreReadAreNoShorterList(t *testing.T) {
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	w.rows = `[("m%05d" % i, "installed", "19.0") for i in range(20001)]`
	w.driver("")
	if code, out := w.run(NewFacts(id, "modules", "")); code == 0 || !strings.Contains(out, `"error":"too_large"`) {
		t.Errorf("%d %.300s", code, out)
	}
}

// Job test 10, the reading half: one database that the role may not copy is enough for "no".
func TestARoleThatMayNotCopyADatabase(t *testing.T) {
	for _, databases := range [][]string{{"closed"}, {"prod", "closed"}} {
		w := newOdooFake(t)
		t.Setenv("PYTHONPATH", w.root)
		w.more = func(f *Facts) { f.Databases = databases }
		if r := w.facts("modules", ""); !slices.Equal(r["may_copy"], []string{"no"}) {
			t.Errorf("%v: %v", databases, r["may_copy"])
		}
	}
}

func TestPostgreSQLIsAskedWithTheSSLModeOfOdooConf(t *testing.T) {
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	w.write("odoo.conf", w.read("odoo.conf")+"db_sslmode = verify-full\n")
	w.facts("modules", "")
	if given := w.read("given"); !strings.Contains(given, "('sslmode', 'verify-full')") {
		t.Errorf("given to the driver: %s", given)
	}
}

// F1: Odoo 18 takes a line that is indented below addons_path as one more folder, and it can be a password.
func TestALineThatIsNoFolderIsNotShown(t *testing.T) {
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	w.write("odoo.conf", "[options]\ndata_dir = "+w.root+"/data\naddons_path = "+w.root+"/custom,\n  "+dbSecret+"\n")
	if r := w.facts("modules", ""); len(r["folders"]) != 3 || !slices.Contains(r["modules"], "prod/acme,to upgrade,19.0.1.0,2") {
		t.Errorf("%v", r)
	}
}

// A database server elsewhere is asked at one of the addresses of the yes, under its own name, and at no other.
func TestADatabaseServerElsewhereIsAskedAtItsAddress(t *testing.T) {
	listens, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listens.Close()
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	port := listens.Addr().(*net.TCPAddr).Port
	w.more = func(f *Facts) {
		f.Socket, f.Port, f.Addresses = "db.example.com", port, []string{"127.0.0.2", "127.0.0.1"}
	}
	w.write("odoo.conf", w.read("odoo.conf")+"db_host = db.example.com\n")
	w.facts("modules", "")
	if given := w.read("given"); !strings.Contains(given, "('host', 'db.example.com'), ('hostaddr', '127.0.0.1')") {
		t.Errorf("given to the driver: %s", given)
	}
	listens.Close()
	r := w.facts("modules", "")
	if r["result"][0] != "refused" || !strings.Contains(r["reason"][0], "db.example.com does not answer") || !strings.Contains(r["reason"][0], "sudo shiso-agent job allow databases --environment 41") {
		t.Errorf("%v", r)
	}
	// Odoo's own modules are on this server.
	if own := w.facts("own_modules", ""); own["result"][0] != "facts" {
		t.Errorf("%v", own)
	}
}

// A db_host that names this server by a loopback address goes to the driver as Odoo has it, with no other address.
func TestALoopbackDbHostGoesToTheDriver(t *testing.T) {
	w := newOdooFake(t)
	t.Setenv("PYTHONPATH", w.root)
	w.write("odoo.conf", w.read("odoo.conf")+"db_host = 127.0.0.1\n")
	w.facts("modules", "")
	if given := w.read("given"); !strings.Contains(given, "('host', '127.0.0.1'), ('hostaddr', None)") {
		t.Errorf("given to the driver: %s", given)
	}
}
