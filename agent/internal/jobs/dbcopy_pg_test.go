//go:build realhost

package jobs

// The body of the copy unit against a real PostgreSQL, as a role that may create databases and no more. Odoo is a
// small stand-in that only reads odoo.conf; Python and psycopg2 are real. scripts/acceptance/database_copy.sh runs
// these as an ordinary user. A wrapper around psycopg2 notes every statement and can end the process before or
// after any one of them, which is what a kill or a power cut does.

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

type pgServer struct {
	t           *testing.T
	bin, socket string
}

// pgStart makes a server of its own in dir, with the log of write-ahead elsewhere so that a full disk stops no more
// than the statement that filled it.
func pgStart(t *testing.T, dir string) pgServer {
	t.Helper()
	dirs, _ := filepath.Glob("/usr/lib/postgresql/*/bin")
	if len(dirs) == 0 {
		t.Fatal("no PostgreSQL server here: run scripts/acceptance/database_copy.sh")
	}
	socket, err := os.MkdirTemp("/tmp", "pg")
	if err != nil {
		t.Fatal(err)
	}
	p := pgServer{t, dirs[len(dirs)-1], socket}
	data := filepath.Join(dir, "data")
	t.Cleanup(func() {
		exec.Command(filepath.Join(p.bin, "pg_ctl"), "-D", data, "-m", "immediate", "stop").Run()
		os.RemoveAll(socket)
		os.RemoveAll(data)
	})
	for _, c := range [][]string{
		{"initdb", "-D", data, "-X", filepath.Join(socket, "wal"), "-U", "postgres", "--auth=trust", "--encoding=UTF8", "--locale=C", "--no-sync"},
		{"pg_ctl", "-D", data, "-w", "-l", filepath.Join(socket, "log"), "-o", "-c listen_addresses= -c fsync=off -k " + socket, "start"},
	} {
		if out, err := exec.Command(filepath.Join(p.bin, c[0]), c[1:]...).CombinedOutput(); err != nil {
			t.Fatalf("%s: %v %s", c[0], err, out)
		}
	}
	p.sql("postgres", "CREATE ROLE client LOGIN CREATEDB")
	p.sql("postgres", "CREATE ROLE other LOGIN")
	return p
}

func (p pgServer) psql(role, database string) *exec.Cmd {
	return exec.Command(filepath.Join(p.bin, "psql"), "-X", "-A", "-t", "-q", "-v", "ON_ERROR_STOP=1", "-h", p.socket, "-d", conninfo(database)+" user="+role)
}

// sql is one statement as the superuser.
func (p pgServer) sql(database, statement string) string {
	p.t.Helper()
	c := p.psql("postgres", database)
	c.Args = append(c.Args, "-c", statement)
	out, err := c.CombinedOutput()
	if err != nil {
		p.t.Fatalf("%s: %v %s", statement, err, out)
	}
	if database != "postgres" { // its backend outlives psql for a moment, and would be "a connection to it"
		p.until("SELECT count(*) = 0 FROM pg_stat_activity WHERE usename = 'postgres' AND datname = " + literal(database))
	}
	return strings.TrimSpace(string(out))
}

func quoted(name string) string  { return `"` + strings.ReplaceAll(name, `"`, `""`) + `"` }
func literal(text string) string { return "'" + strings.ReplaceAll(text, "'", "''") + "'" }

// make is a database of this owner with one line that says whose it is.
func (p pgServer) make(name, owner, marker string) {
	p.t.Helper()
	p.sql("postgres", "CREATE DATABASE "+quoted(name)+" OWNER "+owner)
	p.sql(name, "CREATE TABLE marker (v text); INSERT INTO marker VALUES ("+literal(marker)+"); ALTER TABLE marker OWNER TO "+owner)
}

func (p pgServer) exists(name string) bool {
	return p.sql("postgres", "SELECT count(*) FROM pg_database WHERE datname = "+literal(name)) == "1"
}

// marker reads the line of a database, also of one that takes no connections.
func (p pgServer) marker(name string) string {
	p.t.Helper()
	if !p.exists(name) {
		return ""
	}
	closed := p.sql("postgres", "SELECT NOT datallowconn FROM pg_database WHERE datname = "+literal(name)) == "t"
	if closed {
		p.sql("postgres", "ALTER DATABASE "+quoted(name)+" ALLOW_CONNECTIONS true")
		defer p.sql("postgres", "ALTER DATABASE "+quoted(name)+" ALLOW_CONNECTIONS false")
	}
	return p.sql(name, "SELECT v FROM marker")
}

// rights are what PostgreSQL does not copy: owner, rights, connection limit and the settings, those per role too.
func (p pgServer) rights(name string) string {
	return p.sql("postgres", `SELECT pg_get_userbyid(d.datdba), d.datconnlimit,
 (SELECT string_agg(x::text, ',' ORDER BY x::text) FROM aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) x),
 (SELECT string_agg(s.setrole::text || ' ' || s.setconfig::text, ';' ORDER BY s.setrole) FROM pg_db_role_setting s WHERE s.setdatabase = d.oid)
 FROM pg_database d WHERE d.datname = `+literal(name))
}

// ours are the databases with the name of a copy or an old one.
func (p pgServer) ours() string {
	return p.sql("postgres", "SELECT coalesce(string_agg(datname, ' ' ORDER BY datname), '') FROM pg_database WHERE datname LIKE 'shiso-%'")
}

// session is somebody's open connection to a database; it is there when this returns.
func (p pgServer) session(role, database, program string) {
	p.t.Helper()
	c := p.psql(role, database)
	c.Args, c.Env = append(c.Args, "-c", "SELECT pg_sleep(120)"), append(os.Environ(), "PGAPPNAME="+program)
	if err := c.Start(); err != nil {
		p.t.Fatal(err)
	}
	p.t.Cleanup(func() { c.Process.Kill(); c.Wait() })
	p.until("SELECT count(*) = 1 FROM pg_stat_activity WHERE wait_event = 'PgSleep' AND application_name = " + literal(program))
}

func (p pgServer) until(question string) {
	p.t.Helper()
	for end := time.Now().Add(30 * time.Second); p.sql("postgres", question) != "t"; time.Sleep(20 * time.Millisecond) {
		if time.Now().After(end) {
			p.t.Fatalf("never true: %s", question)
		}
	}
}

// wrapper is loaded by Python at its start. It notes each statement with the limit and the name it ran under, notes
// every copy or old database that takes connections, and ends the process where the file "cut" says.
const wrapper = `
import json, os
HERE = os.path.dirname(os.path.abspath(__file__))
try:
    import psycopg2, psycopg2.extensions as extensions
except ImportError:
    psycopg2 = None
if psycopg2:
    real, count = psycopg2.connect, [0]

    def cut(when):
        try:
            wanted = open(HERE + "/cut").read().split()
        except OSError:
            return
        if wanted == [when, str(count[0])]:
            open(HERE + "/was_cut", "w").close()
            os._exit(9)

    def note(name, value):
        with open(HERE + "/" + name, "a") as f:
            f.write(json.dumps(value) + "\n")

    class Noting(extensions.cursor):
        def execute(self, query, vars=None):
            count[0] += 1
            cut("before")
            super().execute(query, vars)
            with self.connection.cursor(cursor_factory=extensions.cursor) as look:
                look.execute("SELECT current_setting('statement_timeout'), current_setting('application_name')")
                limit, program = look.fetchone()
            note("statements", [self.query.decode(), limit, program])
            other = real(self.connection.dsn)
            try:
                with other.cursor() as look:
                    look.execute("SELECT datname FROM pg_catalog.pg_database WHERE datallowconn"
                                 " AND (datname LIKE 'shiso-copy-%' OR datname LIKE 'shiso-old-%')")
                    for row in look.fetchall():
                        note("open", [row[0], self.query.decode()])
            finally:
                other.close()
            cut("after")

    def connect(*args, **kwargs):
        kwargs["cursor_factory"] = Noting
        return real(*args, **kwargs)

    psycopg2.connect = connect
`

// standInOdoo is as much of Odoo as reads odoo.conf.
var standInOdoo = map[string]string{
	"odoo-bin":                 "",
	"odoo/__init__.py":         "",
	"odoo/addons/__init__.py":  "",
	"odoo/release.py":          "version = '19.0'\n",
	"odoo/modules/__init__.py": "",
	"odoo/modules/module.py":   "def initialize_sys_path():\n    pass\n",
	"odoo/tools/__init__.py":   "",
	"odoo/tools/config.py": `import configparser


class Config(dict):
    def _parse_config(self, args):
        for i, a in enumerate(args):
            if a in ("-c", "--config"):
                read = configparser.RawConfigParser()
                read.read(args[i + 1])
                self.update(read["options"])
        for a in args:
            if a.startswith("--") and "=" in a:
                key, value = a[2:].split("=", 1)
                self[key.replace("-", "_")] = value

    parse_config = _parse_config


config = Config()
`,
}

type copyServer struct {
	pgServer
	s    server
	l    List
	shim string
	// marked are the databases whose order says that root saw them back.
	marked []string
}

func newCopyServer(t *testing.T, databases ...string) *copyServer {
	t.Helper()
	p := pgStart(t, t.TempDir())
	slices.Sort(databases)
	for _, name := range databases {
		p.make(name, "client", name)
	}
	w, shim := newWorld(t), t.TempDir()
	files := map[string]string{"sitecustomize.py": wrapper, "odoo.conf": "[options]\ndb_password = planted-secret\n",
		"python3": "#!/bin/sh\necho $$ >" + shim + "/pid\nPYTHONPATH=" + shim + " exec python3 \"$@\"\n"}
	for name, text := range standInOdoo {
		files[name] = text
	}
	for name, text := range files {
		path := filepath.Join(shim, name)
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	l := List{Version: 1, Name: "acme-prod", Environment: 41, Kind: "production", Service: "systemd:" + odoo, Conf: shim + "/odoo.conf",
		Databases: databases, Socket: p.socket, Port: 5432, User: "odoo", Role: "client", Repository: "git@git.example.com:acme/addons.git",
		Also: []string{}, Submodules: []string{}, HostKeys: []string{}}
	w.write(listPath(l.Name), l.text())
	if _, err := w.s.readList(l.Name); err != nil {
		t.Fatal(err)
	}
	return &copyServer{pgServer: p, s: w.s, l: l, shim: shim}
}

func (c *copyServer) copyName(i int) string { return "shiso-copy-e41-" + strconv.Itoa(i) }
func (c *copyServer) oldName(i int) string  { return "shiso-old-e41-" + strconv.Itoa(i) }

// ran is the answer of one run of the body: the word, the database it names, and all that was written.
type ran struct{ word, database, said string }

func (c *copyServer) body(verb string) func() ran {
	c.t.Helper()
	body, ok := any(c.s).(interface{ runTryCopy([]string, io.Writer) int })
	if !ok {
		c.t.Fatal("not built: want func (s server) runTryCopy(args []string, out io.Writer) int, the body of `job run try-copy`")
	}
	job := copyJob{Version: 1, Order: orderHash, Verb: verb, Modules: []string{}, Minutes: 7}
	for i, name := range c.l.Databases {
		job.Databases = append(job.Databases, copyNames{name, c.copyName(i), c.oldName(i)})
	}
	text, _ := json.Marshal(job)
	for i, name := range c.l.Databases {
		if old := `"old":"` + c.oldName(i) + `"`; slices.Contains(c.marked, name) {
			text = bytes.Replace(text, []byte(old), []byte(old+`,"back":true`), 1)
		}
	}
	folder := c.t.TempDir()
	if err := os.WriteFile(folder+"/job", append(text, '\n'), 0o400); err != nil {
		c.t.Fatal(err)
	}
	c.t.Setenv("CREDENTIALS_DIRECTORY", folder)
	return func() ran {
		var out bytes.Buffer
		body.runTryCopy([]string{"--environment", "41", "--name", "acme-prod", "--python", c.shim + "/python3", "--odoo", c.shim + "/odoo-bin"}, &out)
		r, answer := ran{word: "no answer", said: out.String()}, deploy.Gather{}
		for _, line := range strings.Split(r.said, "\n") {
			if !strings.HasPrefix(line, "{") {
				continue
			}
			ended, err := answer.Add(line)
			if failed, ok := err.(deploy.Failed); ok {
				r.word = string(failed)
			} else if err == nil && ended && len(answer.Result["result"]) == 1 {
				r.word = answer.Result["result"][0]
				if n := answer.Result["database"]; len(n) == 1 {
					if i, err := strconv.Atoi(n[0]); err == nil && i >= 0 && i < len(c.l.Databases) {
						r.database = c.l.Databases[i]
					}
				}
			}
		}
		return r
	}
}

// does runs one verb to its end; what the job writes for the journal is in said too.
func (c *copyServer) does(verb string) (r ran) {
	c.t.Helper()
	run := c.body(verb)
	journal := journalOf(c.t, func() { r = run() })
	r.said += journal
	if strings.Contains(r.said, "planted-secret") {
		c.t.Errorf("%s says the password: %s", verb, r.said)
	}
	return r
}

func (c *copyServer) done(verb string) {
	c.t.Helper()
	if r := c.does(verb); r.word != "done" {
		c.t.Fatalf("%s: %q %q\n%s", verb, r.word, r.database, r.said)
	}
}

func (c *copyServer) notes(name string) (all [][]string) {
	text, _ := os.ReadFile(c.shim + "/" + name)
	for _, line := range strings.Split(strings.TrimSpace(string(text)), "\n") {
		var note []string
		if json.Unmarshal([]byte(line), &note) == nil {
			all = append(all, note)
		}
	}
	return all
}

// never: no copy and no old database takes a connection after any statement, so no scheduled action runs on one.
func (c *copyServer) neverOpen() {
	c.t.Helper()
	if open := c.notes("open"); len(open) > 0 {
		c.t.Errorf("a copy or old database took connections: %q", open)
	}
}

// olds are the names of the old databases of these places, as ours lists them.
func (c *copyServer) olds(places ...int) string {
	var all []string
	for _, i := range places {
		all = append(all, c.oldName(i))
	}
	return strings.Join(all, " ")
}

func (c *copyServer) state() string {
	var all []string
	for _, name := range c.l.Databases {
		all = append(all, name+": "+c.marker(name)+" | "+c.rights(name)+" | "+
			c.sql("postgres", "SELECT datallowconn FROM pg_database WHERE datname = "+literal(name)))
	}
	return strings.Join(all, "\n")
}

func (c *copyServer) settings() {
	c.t.Helper()
	first := quoted(c.l.Databases[len(c.l.Databases)-1])
	for _, statement := range []string{
		"ALTER DATABASE " + first + " SET work_mem = '7MB'",
		"ALTER ROLE client IN DATABASE " + first + " SET statement_timeout = '9min'",
		"REVOKE CONNECT, TEMPORARY ON DATABASE " + first + " FROM PUBLIC",
		"GRANT CONNECT ON DATABASE " + first + " TO other",
		"ALTER DATABASE " + first + " CONNECTION LIMIT 33",
	} {
		c.sql("postgres", statement)
	}
}

func TestCopyPGACopyIsClosedAndEqualAndPutsBackWhatWas(t *testing.T) {
	c := newCopyServer(t, "prod", "Prod", "select", "a.b-c", "n"+strings.Repeat("x", 62))
	c.settings()
	before := c.state()
	c.done("copy")
	for i, name := range c.l.Databases {
		if got := c.marker(c.copyName(i)); got != name {
			t.Errorf("the copy of %s holds %q", name, got)
		}
		if got, want := c.rights(c.copyName(i)), c.rights(name); got != want {
			t.Errorf("the copy of %s has %q, not %q", name, got, want)
		}
		if c.sql("postgres", "SELECT datallowconn FROM pg_database WHERE datname = "+literal(c.copyName(i))) != "f" {
			t.Errorf("the copy of %s takes connections", name)
		}
	}
	if after := c.state(); after != before {
		t.Errorf("copying changed the databases:\n%s\nwas\n%s", after, before)
	}
	major, _ := strconv.Atoi(c.sql("postgres", "SELECT current_setting('server_version_num')::int / 10000"))
	created := 0
	for _, note := range c.notes("statements") {
		query := strings.ToUpper(note[0])
		if !strings.Contains(query, "CREATE DATABASE") {
			continue
		}
		created++
		if !strings.Contains(query, "ALLOW_CONNECTIONS") || major >= 15 && !strings.Contains(query, "FILE_COPY") {
			t.Errorf("version %d: %s", major, note[0])
		}
		if note[1] != "7min" || !strings.Contains(note[2], "shiso") {
			t.Errorf("it runs with the limit %q under the name %q", note[1], note[2])
		}
	}
	if created != len(c.l.Databases) {
		t.Errorf("%d databases were made for %d: was the wrapper loaded?", created, len(c.l.Databases))
	}
	for _, name := range c.l.Databases { // the update
		c.sql(name, "UPDATE marker SET v = 'updated'")
		c.sql("postgres", "ALTER DATABASE "+quoted(name)+" SET work_mem = '9MB'")
	}
	c.session("client", c.l.Databases[0], "left-behind") // whoever is still there is ended
	c.done("put_back")
	if after := c.state(); after != before {
		t.Errorf("put back:\n%s\nwas\n%s", after, before)
	}
	if left := c.ours(); left != c.olds(0, 1, 2, 3, 4) {
		t.Errorf("left: %s", left)
	}
	c.marked = c.l.Databases
	c.done("drop")
	if left := c.ours(); left != "" {
		t.Errorf("left: %s", left)
	}
	c.done("put_back")
	if after := c.state(); after != before {
		t.Errorf("a second time:\n%s", after)
	}
	c.marked = nil // alone and without its mark, a database has lost its copy
	if r := c.does("put_back"); r.word != "database_unclear" {
		t.Errorf("%q\n%s", r.word, r.said)
	}
	c.neverOpen()
}

func TestCopyPGAnOpenConnectionRefusesAndNobodyIsThrownOut(t *testing.T) {
	c := newCopyServer(t, "crm", "prod")
	c.session("other", "prod", "their-import")
	r := c.does("copy")
	if r.word != "database_in_use" || r.database != "prod" {
		t.Errorf("%q %q\n%s", r.word, r.database, r.said)
	}
	if !strings.Contains(r.said, "their-import") || !strings.Contains(r.said, "other") {
		t.Errorf("the journal names neither program nor role: %s", r.said)
	}
	if c.sql("postgres", "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'their-import'") != "1" {
		t.Error("the connection was thrown out")
	}
	if c.exists(c.copyName(1)) {
		t.Error("a copy of the database in use")
	}
	c.done("drop")
	if left := c.ours(); left != "" || c.marker("crm") != "crm" {
		t.Errorf("left %q", left)
	}
}

func TestCopyPGACopyThatCannotBeMadeEqualIsSaidBeforeAnyUpdate(t *testing.T) {
	c := newCopyServer(t, "prod")
	c.sql("postgres", `ALTER DATABASE prod SET log_statement = 'all'`) // only a superuser can give this to the copy
	before := c.state()
	if r := c.does("copy"); r.word != "copy_not_equal" || r.database != "prod" {
		t.Errorf("%q %q\n%s", r.word, r.database, r.said)
	}
	if after := c.state(); after != before {
		t.Errorf("%s\nwas\n%s", after, before)
	}
}

func TestCopyPGARoleThatMayNotCopyChangesNothing(t *testing.T) {
	c := newCopyServer(t, "prod")
	c.sql("postgres", "ALTER ROLE client NOCREATEDB")
	before := c.state()
	if r := c.does("copy"); r.word == "done" || r.word == "no answer" {
		t.Errorf("%q\n%s", r.word, r.said)
	}
	if after := c.state(); after != before || c.ours() != "" {
		t.Errorf("%s, %s", after, c.ours())
	}
}

func TestCopyPGADatabaseInTheWayIsNotTouched(t *testing.T) {
	c := newCopyServer(t, "prod")
	c.make(c.copyName(0), "client", "somebody's")
	if r := c.does("copy"); r.word != "copy_in_the_way" {
		t.Errorf("%q\n%s", r.word, r.said)
	}
	if got := c.marker(c.copyName(0)); got != "somebody's" {
		t.Errorf("it holds %q", got)
	}
}

// Every line of the table: what is there decides, and what fits no line is left for a person.
func TestCopyPGPuttingBackGoesByWhatIsThere(t *testing.T) {
	for name, row := range map[string]struct {
		name, copy, old bool
		want            string // the marker of the database afterwards; "" for database_unclear
	}{
		"database and copy": {true, true, false, "copy"},
		"copy and old":      {false, true, true, "copy"},
		"database and old":  {true, false, true, "new"},
		"database alone":    {true, false, false, ""},
		"copy alone":        {false, true, false, ""},
		"old alone":         {false, false, true, ""},
		"nothing":           {false, false, false, ""},
		"all three":         {true, true, true, ""},
	} {
		t.Run(name, func(t *testing.T) {
			c := newCopyServer(t, "crm", "prod")
			c.sql("postgres", "DROP DATABASE prod")
			for _, d := range []struct {
				there          bool
				database, mark string
			}{{row.name, "prod", "new"}, {row.copy, c.copyName(1), "copy"}, {row.old, c.oldName(1), "old"}} {
				if d.there {
					c.make(d.database, "client", d.mark)
					if d.database != "prod" {
						c.sql("postgres", "ALTER DATABASE "+quoted(d.database)+" ALLOW_CONNECTIONS false")
					}
				}
			}
			before := c.ours() + " " + c.marker("prod")
			c.marked = []string{"crm"} // the other database has neither copy nor old one
			r := c.does("put_back")
			if row.want == "" {
				if r.word != "database_unclear" || r.database != "prod" || c.ours()+" "+c.marker("prod") != before {
					t.Errorf("%q %q, there is %q, was %q", r.word, r.database, c.ours()+" "+c.marker("prod"), before)
				}
				return
			}
			left := ""
			if row.copy || row.old {
				left = c.olds(1)
			}
			if r.word != "done" || c.marker("prod") != row.want || c.ours() != left {
				t.Errorf("%q: prod holds %q, left %q\n%s", r.word, c.marker("prod"), c.ours(), r.said)
			}
			if c.sql("postgres", "SELECT datallowconn FROM pg_database WHERE datname = 'prod'") != "t" {
				t.Error("prod takes no connections")
			}
			c.marked = c.l.Databases
			c.done("drop")
			if c.ours() != "" || c.marker("prod") != row.want {
				t.Errorf("after the drop: prod holds %q, left %q", c.marker("prod"), c.ours())
			}
			c.done("put_back")
			c.neverOpen()
		})
	}
}

// An interrupted DROP DATABASE can leave a database behind that PostgreSQL has marked as broken.
func TestCopyPGACopyThatIsNotWholeIsNeverPutBack(t *testing.T) {
	c := newCopyServer(t, "prod")
	c.done("copy")
	c.sql("postgres", "UPDATE pg_database SET datconnlimit = -2 WHERE datname = "+literal(c.copyName(0)))
	if r := c.does("put_back"); r.word != "database_unclear" || r.database != "prod" {
		t.Errorf("%q %q\n%s", r.word, r.database, r.said)
	}
	if c.marker("prod") != "prod" || !c.exists(c.copyName(0)) || c.exists(c.oldName(0)) {
		t.Errorf("something moved: %q, %q", c.marker("prod"), c.ours())
	}
	c.done("drop")
	if left := c.ours(); left != "" {
		t.Errorf("left: %s", left)
	}
}

func TestCopyPGDroppingTakesCopiesAndOldOnesAndTriesEach(t *testing.T) {
	c := newCopyServer(t, "crm", "prod")
	c.done("copy")
	c.make(c.oldName(0), "postgres", "old") // the role cannot drop this one
	c.sql("postgres", "ALTER DATABASE "+quoted(c.oldName(0))+" ALLOW_CONNECTIONS false")
	c.marked = []string{"crm"}
	r := c.does("drop")
	if r.word == "done" || r.word == "no answer" || r.database != "crm" {
		t.Errorf("%q %q\n%s", r.word, r.database, r.said)
	}
	if c.exists(c.copyName(1)) {
		t.Error("one that cannot be dropped keeps the other database's copy")
	}
	c.sql("postgres", "ALTER DATABASE "+quoted(c.oldName(0))+" OWNER TO client")
	c.marked = nil
	if r := c.does("drop"); r.word != "database_unclear" || !c.exists(c.oldName(0)) {
		t.Errorf("an old one without the mark: %q\n%s", r.word, r.said)
	}
	c.marked = []string{"crm"}
	c.sql("postgres", "ALTER DATABASE "+quoted(c.oldName(0))+" ALLOW_CONNECTIONS true")
	if r := c.does("drop"); r.word != "not_dropped" || !c.exists(c.oldName(0)) {
		t.Errorf("an open old one: %q\n%s", r.word, r.said)
	}
	c.sql("postgres", "ALTER DATABASE "+quoted(c.oldName(0))+" ALLOW_CONNECTIONS false")
	c.done("drop")
	c.done("drop")
	if left := c.ours(); left != "" || c.marker("crm") != "crm" || c.marker("prod") != "prod" {
		t.Errorf("left %q", left)
	}
}

// cutAt runs the verb and ends Python before or after its k-th statement; false when there is no such statement.
func (c *copyServer) cutAt(verb, when string, k int) bool {
	c.t.Helper()
	os.Remove(c.shim + "/was_cut")
	if err := os.WriteFile(c.shim+"/cut", []byte(when+" "+strconv.Itoa(k)), 0o644); err != nil {
		c.t.Fatal(err)
	}
	r := c.does(verb)
	os.Remove(c.shim + "/cut")
	_, err := os.Stat(c.shim + "/was_cut")
	if err == nil && r.word == "done" {
		c.t.Errorf("%s ended %s statement %d says done", verb, when, k)
	}
	if err != nil && r.word != "done" {
		c.t.Fatalf("%s without a cut at statement %d: %q\n%s", verb, k, r.word, r.said)
	}
	return err == nil
}

func TestCopyPGACutAnywhereInCopyingEndsWell(t *testing.T) {
	c := newCopyServer(t, "crm", "prod")
	c.settings()
	before := c.state()
	for _, when := range []string{"before", "after"} {
		k := 1
		for ; k < 100 && c.cutAt("copy", when, k); k++ {
			if after := c.state(); after != before {
				t.Fatalf("cut %s %d changed the databases:\n%s", when, k, after)
			}
			c.done("drop")
			if left := c.ours(); left != "" {
				t.Fatalf("cut %s %d: left %s", when, k, left)
			}
		}
		if k < 4 || k == 100 {
			t.Fatalf("%d statements %s: was the wrapper loaded?", k, when)
		}
		c.done("drop")
	}
	c.neverOpen()
}

func TestCopyPGACutAnywhereInPuttingBackEndsWell(t *testing.T) {
	c := newCopyServer(t, "crm", "prod")
	c.settings()
	before := c.state()
	for _, when := range []string{"before", "after"} {
		k := 1
		for ; k < 100; k++ {
			c.marked = nil
			c.done("copy")
			for _, name := range c.l.Databases {
				c.sql(name, "UPDATE marker SET v = 'updated'")
			}
			cut := c.cutAt("put_back", when, k)
			c.done("put_back")
			if after := c.state(); after != before || c.ours() != c.olds(0, 1) {
				t.Fatalf("cut %s %d:\n%s\nwas\n%s\nleft %q", when, k, after, before, c.ours())
			}
			c.marked = c.l.Databases
			c.done("drop")
			if left := c.ours(); left != "" {
				t.Fatalf("cut %s %d: left %s", when, k, left)
			}
			if !cut {
				break
			}
		}
		if k < 4 || k == 100 {
			t.Fatalf("%d statements %s: was the wrapper loaded?", k, when)
		}
	}
	c.neverOpen()
}

// A CREATE DATABASE goes on in the server after its client has died. A lock on the database holds it back here, so
// that the client can be killed while it waits.
func TestCopyPGACreateThatOutlivesItsClientIsEndedFirst(t *testing.T) {
	c := newCopyServer(t, "prod")
	lock := c.psql("postgres", "postgres")
	in, err := lock.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := lock.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { in.Close(); lock.Wait() })
	io.WriteString(in, "BEGIN; COMMENT ON DATABASE prod IS 'held';\n")
	c.until("SELECT count(*) = 1 FROM pg_stat_activity WHERE state = 'idle in transaction'")
	run, ended := c.body("copy"), make(chan ran, 1)
	go func() { ended <- run() }()
	const creating = "FROM pg_stat_activity WHERE query ILIKE '%CREATE DATABASE%' AND query NOT ILIKE '%pg_stat_activity%' AND state = 'active'"
	c.until("SELECT count(*) = 1 " + creating)
	text, _ := os.ReadFile(c.shim + "/pid")
	pid, err := strconv.Atoi(strings.TrimSpace(string(text)))
	if err != nil || syscall.Kill(pid, syscall.SIGKILL) != nil {
		t.Fatalf("Python cannot be killed: %q %v", text, err)
	}
	<-ended
	c.until("SELECT count(*) = 1 " + creating) // it is still there, as the case wants it
	c.done("drop")
	if n := c.sql("postgres", "SELECT count(*) "+creating); n != "0" {
		t.Errorf("drop answered while a copy can still appear: %s", n)
	}
	io.WriteString(in, "COMMIT;\n")
	c.until("SELECT count(*) = 0 FROM pg_stat_activity WHERE state = 'idle in transaction'")
	c.until("SELECT count(*) = 0 " + creating)
	if left := c.ours(); left != "" {
		t.Errorf("a copy appeared after the drop: %s", left)
	}
}

// /small is a small disk of its own, which the acceptance script mounts.
func TestCopyPGAFullDiskLeavesTheDatabaseAndNoCopy(t *testing.T) {
	if _, err := os.Stat("/small"); err != nil {
		t.Skip("no small disk at /small")
	}
	dir, err := os.MkdirTemp("/small", "pg")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(dir) })
	p := pgStart(t, dir)
	p.make("prod", "client", "prod")
	p.sql("prod", "CREATE TABLE big (v text); ALTER TABLE big ALTER v SET STORAGE EXTERNAL; INSERT INTO big SELECT repeat('x', 1000000) FROM generate_series(1, 60)")
	var disk syscall.Statfs_t
	if err := syscall.Statfs(dir, &disk); err != nil {
		t.Fatal(err)
	}
	fill := int64(disk.Bavail)*disk.Bsize - 30<<20
	if fill > 0 {
		if out, err := exec.Command("fallocate", "-l", strconv.FormatInt(fill, 10), dir+"/fill").CombinedOutput(); err != nil {
			t.Fatalf("%v %s", err, out)
		}
	}
	c := newCopyServer(t, "unused")
	c.pgServer, c.l.Databases, c.l.Socket = p, []string{"prod"}, p.socket
	if err := os.WriteFile(c.s.at(listPath(c.l.Name)), []byte(c.l.text()), 0o644); err != nil {
		t.Fatal(err)
	}
	if r := c.does("copy"); r.word == "done" || r.word == "no answer" || r.database != "prod" {
		t.Errorf("%q %q\n%s", r.word, r.database, r.said)
	}
	if c.ours() != "" || c.sql("prod", "SELECT count(*) FROM big") != "60" {
		t.Errorf("left %q", c.ours())
	}
}
