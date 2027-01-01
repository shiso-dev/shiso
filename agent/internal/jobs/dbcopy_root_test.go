package jobs

// Root's side of the database copy. The unit works as Odoo's user and beside the client's code, so what it says is
// that user's word: root writes down what was asked, and sees for itself before it believes "done".

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

var orderHash = strings.Repeat("b", 64)

type copyNames struct {
	Name string `json:"name"`
	Copy string `json:"copy"`
	Old  string `json:"old"`
}

type copyJob struct {
	Version   int         `json:"version"`
	Order     string      `json:"order"`
	Verb      string      `json:"verb"`
	Databases []copyNames `json:"databases"`
	Modules   []string    `json:"modules"`
	Minutes   int         `json:"minutes"`
}

type aDatabase struct {
	owner string
	open  bool
}

// copying is a server with two databases, on which the unit and PostgreSQL are stand-ins.
type copying struct {
	*deploying
	l       List
	there   map[string]aDatabase // what PostgreSQL holds
	ran     []copyJob            // what the unit was started for
	unit    func(copyJob) string // what the unit does, and says into the journal
	started func()               // at its start, before it does anything
}

func newCopying(t *testing.T) *copying {
	t.Helper()
	d := deployable(t, databases("prod", "crm"))
	c := &copying{deploying: d, l: d.list(), there: map[string]aDatabase{"prod": {"odoo", true}, "crm": {"odoo", true}, "else": {"other", true}}}
	c.unit = c.does
	run := d.s.run
	d.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		last := args[len(args)-1]
		switch {
		case name == "systemctl" && args[0] == "start" && last == copyUnit41:
			d.calls = append(d.calls, name+" "+strings.Join(args, " "))
			if c.started != nil {
				c.started()
			}
			var job copyJob
			if err := json.Unmarshal([]byte(d.read(copyOrder41)), &job); err != nil {
				t.Errorf("the unit was started without a readable %s: %v", copyOrder41, err)
			}
			c.ran = append(c.ran, job)
			d.journal = c.unit(job)
			return "", ctx.Err()
		case name == "psql" && strings.Contains(last, "pg_shdepend"):
			d.calls = append(d.calls, name+" "+strings.Join(args, " "))
			return c.catalogue(), nil
		}
		return run(ctx, uid, name, args...)
	}
	d.calls = nil
	return c
}

func (c *copying) catalogue() string {
	all, open := [][]any{}, [][]any{}
	for name, d := range c.there {
		all = append(all, []any{name, d.owner == "odoo", d.owner == "odoo", false, d.owner})
		if d.open {
			open = append(open, []any{name, true, false, false})
		}
	}
	b, _ := json.Marshal(map[string]any{"found": true, "strong": false, "databases": all, "doors": open})
	return string(b) + "\n"
}

// unitSaid is what the unit writes: "done", or one word and the place of the database in the order.
func unitSaid(word string, database ...int) string {
	var b bytes.Buffer
	out := deploy.Output{W: &b}
	out.Start("")
	result := deploy.Result{"result": {word}}
	for _, n := range database {
		result["database"] = []string{strconv.Itoa(n)}
	}
	out.Done(result)
	return b.String()
}

// does is a unit that does what it is asked.
func (c *copying) does(job copyJob) string {
	for _, d := range job.Databases {
		switch job.Verb {
		case "copy":
			c.there[d.Copy] = aDatabase{c.there[d.Name].owner, false}
		case "put_back":
			if copied, ok := c.there[d.Copy]; ok {
				c.there[d.Old] = aDatabase{c.there[d.Name].owner, false}
				c.there[d.Name] = aDatabase{copied.owner, true}
				delete(c.there, d.Copy)
			}
		case "drop":
			delete(c.there, d.Copy)
			delete(c.there, d.Old)
		}
	}
	return unitSaid("done")
}

func (c *copying) copy(ctx context.Context) (string, string) {
	c.t.Helper()
	f, ok := any(c.s).(interface {
		copyDatabases(context.Context, List, string, int) (string, string)
	})
	if !ok {
		c.t.Fatal("not built: want func (s server) copyDatabases(ctx, l List, order string, minutes int) (word, database string)")
	}
	return f.copyDatabases(ctx, c.l, orderHash, 7)
}

func (c *copying) putBack() (string, string) {
	c.t.Helper()
	f, ok := any(c.s).(interface {
		putDatabasesBack(context.Context, List, string, int) (string, string)
	})
	if !ok {
		c.t.Fatal("not built: want func (s server) putDatabasesBack(ctx, l List, order string, minutes int) (word, database string)")
	}
	return f.putDatabasesBack(context.Background(), c.l, orderHash, 7)
}

func (c *copying) drop() (string, string) {
	c.t.Helper()
	f, ok := any(c.s).(interface {
		dropCopies(context.Context, List, string, bool) (string, string)
	})
	if !ok {
		c.t.Fatal("not built: want func (s server) dropCopies(ctx, l List, order string, wentBack bool) (word, database string)")
	}
	return f.dropCopies(context.Background(), c.l, orderHash, false)
}

func (c *copying) wantNames() (all []copyNames) {
	for i, name := range c.l.Databases {
		all = append(all, copyNames{name, "shiso-copy-e41-" + strconv.Itoa(i), "shiso-old-e41-" + strconv.Itoa(i)})
	}
	return all
}

func (c *copying) record() (r struct {
	Version   int
	Order     string
	Databases []copyNames
}) {
	c.t.Helper()
	if err := json.Unmarshal([]byte(c.read(copies41)), &r); err != nil {
		c.t.Errorf("copies.json: %v", err)
	}
	return r
}

// The record is on the disk before the first copy is made, and it stays: a copy without it is a database like any other.
func TestTheCopiesAreWrittenDownBeforeTheUnitStarts(t *testing.T) {
	c := newCopying(t)
	seen := ""
	modes := func() {
		for path, never := range map[string]os.FileMode{copies41: 0o022, copyOrder41: 0o077} {
			info, err := os.Lstat(c.s.at(path))
			if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&never != 0 {
				t.Errorf("%s: %v %v", path, err, info)
			}
		}
	}
	c.started = func() { seen = c.read(copies41); modes() }
	if word, database := c.copy(context.Background()); word != "" || database != "" {
		t.Fatalf("%q %q", word, database)
	}
	if seen == "" || seen != c.read(copies41) {
		t.Errorf("copies.json at the start of the unit: %q", seen)
	}
	if r := c.record(); r.Version != 1 || r.Order != orderHash || !slices.Equal(r.Databases, c.wantNames()) {
		t.Errorf("copies.json: %+v", r)
	}
	if len(c.ran) != 1 {
		t.Fatalf("the unit ran %d times", len(c.ran))
	}
	if j := c.ran[0]; j.Version != 1 || j.Order != orderHash || j.Verb != "copy" || j.Minutes != 7 || !slices.Equal(j.Databases, c.wantNames()) {
		t.Errorf("update.json: %+v", j)
	}
}

// Root asks the catalogue as the user PostgreSQL runs as, and never connects to a client's database.
func TestRootLooksAtTheCopiesItself(t *testing.T) {
	for name, spoil := range map[string]func(c *copying, second string){
		"not there":         func(c *copying, second string) { delete(c.there, second) },
		"another owner":     func(c *copying, second string) { c.there[second] = aDatabase{"other", false} },
		"takes connections": func(c *copying, second string) { c.there[second] = aDatabase{"odoo", true} },
	} {
		t.Run(name, func(t *testing.T) {
			c := newCopying(t)
			c.unit = func(job copyJob) string {
				answer := c.does(job)
				spoil(c, job.Databases[1].Copy)
				return answer
			}
			if word, database := c.copy(context.Background()); word == "" || database != c.l.Databases[1] {
				t.Errorf("the unit's done was believed: %q %q", word, database)
			}
		})
	}
	t.Run("the server gives no answer", func(t *testing.T) {
		c := newCopying(t)
		run := c.s.run
		c.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
			if name == "psql" && len(c.ran) > 0 {
				return "", errors.New("psql: no answer")
			}
			return run(ctx, uid, name, args...)
		}
		if word, _ := c.copy(context.Background()); word == "" {
			t.Error("a copy that nobody saw counts")
		}
	})
	t.Run("asks postgres only", func(t *testing.T) {
		c := newCopying(t)
		c.copy(context.Background())
		asked := 0
		for _, call := range c.calls {
			if strings.HasPrefix(call, "psql ") {
				asked++
				if !strings.Contains(call, "dbname='postgres'") {
					t.Errorf("root connects to a client's database: %.200s", call)
				}
			}
		}
		if asked == 0 {
			t.Error("root did not look")
		}
	})
}

// A PostgreSQL on another server cannot be asked by root: there the word of the unit has to do.
func TestForAServerElsewhereTheUnitsWordCounts(t *testing.T) {
	c := newCopying(t)
	c.l.Socket = "db.example.com"
	if word, _ := c.copy(context.Background()); word != "" {
		t.Errorf("%q", word)
	}
	if slices.ContainsFunc(c.calls, func(call string) bool { return strings.HasPrefix(call, "psql ") }) {
		t.Error("root asked a server that it cannot reach")
	}
	c = newCopying(t)
	c.l.Socket = "db.example.com"
	c.unit = func(copyJob) string { return unitSaid("database_in_use", 1) }
	if word, database := c.copy(context.Background()); word != "database_in_use" || database != c.l.Databases[1] {
		t.Errorf("%q %q", word, database)
	}
}

func TestARefusalOfTheUnitIsHandedOnWithItsDatabase(t *testing.T) {
	for _, word := range []string{"database_in_use", "copy_not_equal", "copy_in_the_way", "database_unclear", "no_right_to_copy"} {
		c := newCopying(t)
		c.unit = func(copyJob) string { return unitSaid(word, 1) }
		if got, database := c.copy(context.Background()); got != word || database != c.l.Databases[1] {
			t.Errorf("%s: %q %q", word, got, database)
		}
		if c.read(copies41) == "" {
			t.Errorf("%s: copies.json is gone, so nobody drops what was made", word)
		}
	}
}

func TestNoAnswerAndAnUnknownWordAreNeverDone(t *testing.T) {
	const planted = "planted-word rm -rf"
	for name, answer := range map[string]func(c *copying, job copyJob) string{
		"nothing":            func(c *copying, job copyJob) string { c.does(job); return "" },
		"cut off":            func(c *copying, job copyJob) string { text := c.does(job); return text[:len(text)/2] },
		"not the lines":      func(c *copying, job copyJob) string { c.does(job); return "done\n" },
		"a word of its own":  func(c *copying, job copyJob) string { c.does(job); return unitSaid(planted) },
		"another of systemd": func(c *copying, job copyJob) string { c.does(job); c.startFails = true; return unitSaid("done") },
	} {
		t.Run(name, func(t *testing.T) {
			c := newCopying(t)
			c.unit = func(job copyJob) string { return answer(c, job) }
			run := c.s.run
			c.s.run = func(ctx context.Context, uid int, program string, args ...string) (string, error) {
				text, err := run(ctx, uid, program, args...)
				if c.startFails && program == "systemctl" && args[0] == "start" {
					err = errors.New("the unit failed")
				}
				return text, err
			}
			if word, _ := c.copy(context.Background()); word == "" || strings.Contains(word, "planted") {
				t.Errorf("%q", word)
			}
		})
	}
}

func TestACopyThatPassesItsEndIsTimeLimitAndTheUnitIsStopped(t *testing.T) {
	c := newCopying(t)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	c.started = cancel
	if word, _ := c.copy(ctx); word != "time_limit" {
		t.Errorf("%q", word)
	}
	if last := slices.Index(c.calls, "systemctl start --wait -- "+copyUnit41); last < 0 || !slices.Contains(c.calls[last:], "systemctl stop -- "+copyUnit41) {
		t.Errorf("the unit is left running: %v", c.calls)
	}
}

// A database with the name of a copy that no record names is somebody's: it is never overwritten, dropped, or
// written into a record, which would hide it from the look at the rules.
func TestADatabaseInTheWayIsNeverTouched(t *testing.T) {
	for _, name := range []string{"shiso-copy-e41-0", "shiso-old-e41-1"} {
		c := newCopying(t)
		c.there[name] = aDatabase{"odoo", true}
		if word, _ := c.copy(context.Background()); word != "copy_in_the_way" {
			t.Errorf("%s: %q", name, word)
		}
		if len(c.ran) != 0 || c.read(copies41) != "" || c.there[name] != (aDatabase{"odoo", true}) {
			t.Errorf("%s: unit ran %d times, copies.json %q", name, len(c.ran), c.read(copies41))
		}
	}
}

func TestKeptCopiesAreNotWrittenOver(t *testing.T) {
	c := newCopying(t)
	kept := copiesRecord(c.l.Databases...)
	c.write(copies41, kept)
	if word, _ := c.copy(context.Background()); word == "" || len(c.ran) != 0 || c.read(copies41) != kept {
		t.Errorf("%q, ran %d, %q", word, len(c.ran), c.read(copies41))
	}
}

func TestNoCopyIsMadeWhenTheRecordCannotBeWritten(t *testing.T) {
	c := newCopying(t)
	if err := os.MkdirAll(filepath.Join(c.s.at(copies41), "full"), 0o700); err != nil {
		t.Fatal(err)
	}
	if word, _ := c.copy(context.Background()); word == "" || len(c.ran) != 0 {
		t.Errorf("%q, the unit ran %d times", word, len(c.ran))
	}
}

// copiedServer is one whose databases were copied, and then changed by an update.
func copiedServer(t *testing.T) *copying {
	t.Helper()
	c := newCopying(t)
	if word, database := c.copy(context.Background()); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	c.ran, c.calls = nil, nil
	return c
}

// The record says what was copied, not the list of today.
func TestPuttingBackGoesByTheRecordAndKeepsIt(t *testing.T) {
	c := copiedServer(t)
	record, names := c.read(copies41), c.wantNames()
	c.l.Databases = c.l.Databases[:1]
	if word, database := c.putBack(); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	if len(c.ran) != 1 || c.ran[0].Verb != "put_back" || c.ran[0].Minutes != 7 || !slices.Equal(c.ran[0].Databases, names) {
		t.Errorf("update.json: %+v", c.ran)
	}
	if strings.ReplaceAll(c.read(copies41), `,"back":true`, "") != record { // only the marks are new
		t.Errorf("copies.json: %q", c.read(copies41))
	}
}

func TestPuttingBackAndDroppingNeedARecordThatCanBeBelieved(t *testing.T) {
	for name, record := range map[string]string{
		"none":                   "",
		"not JSON":               "{",
		"an unknown version":     strings.Replace(copiesRecord("crm", "prod"), `"version":1`, `"version":2`, 1),
		"another environment's":  strings.ReplaceAll(copiesRecord("crm", "prod"), "-e41-", "-e42-"),
		"a database as its copy": strings.Replace(copiesRecord("crm", "prod"), "shiso-copy-e41-0", "else", 1),
	} {
		t.Run(name, func(t *testing.T) {
			c := copiedServer(t)
			if record == "" {
				if err := os.Remove(c.s.at(copies41)); err != nil {
					t.Fatal(err)
				}
			} else {
				c.write(copies41, record)
			}
			if word, _ := c.putBack(); word == "" || len(c.ran) != 0 {
				t.Errorf("put back: %q, the unit ran %d times", word, len(c.ran))
			}
			// With no record there is nothing to drop; a record that cannot be believed drops nothing and stays.
			if word, _ := c.drop(); (word == "") != (record == "") || len(c.ran) != 0 || c.read(copies41) != record {
				t.Errorf("drop: %q, the unit ran %d times, copies.json %q", word, len(c.ran), c.read(copies41))
			}
		})
	}
}

// Opening Odoo on the unit's word alone would open it on half a database.
func TestRootSeesThatTheDatabasesAreBack(t *testing.T) {
	for name, spoil := range map[string]func(c *copying, d copyNames){
		"the database is gone":    func(c *copying, d copyNames) { delete(c.there, d.Name) },
		"the copy is still there": func(c *copying, d copyNames) { c.there[d.Copy] = aDatabase{"odoo", false} },
		"closed to connections":   func(c *copying, d copyNames) { c.there[d.Name] = aDatabase{"odoo", false} },
	} {
		t.Run(name, func(t *testing.T) {
			c := copiedServer(t)
			c.unit = func(job copyJob) string {
				answer := c.does(job)
				spoil(c, job.Databases[1])
				return answer
			}
			if word, database := c.putBack(); word == "" || database != c.l.Databases[1] {
				t.Errorf("%q %q", word, database)
			}
		})
	}
}

func TestACopyThatCannotBeDroppedKeepsTheRecordForTheNextTry(t *testing.T) {
	for name, refuses := range map[string]func(c *copying, job copyJob) string{
		"the unit says so": func(c *copying, job copyJob) string {
			delete(c.there, job.Databases[0].Copy)
			return unitSaid("not_dropped", 1)
		},
		"only root sees it": func(c *copying, job copyJob) string {
			delete(c.there, job.Databases[0].Copy)
			return unitSaid("done")
		},
	} {
		t.Run(name, func(t *testing.T) {
			c := copiedServer(t)
			record := c.read(copies41)
			c.unit = func(job copyJob) string { return refuses(c, job) }
			if word, database := c.drop(); word == "" || database != c.l.Databases[1] {
				t.Errorf("%q %q", word, database)
			}
			if c.read(copies41) != record {
				t.Fatalf("copies.json: %q", c.read(copies41))
			}
			c.unit = c.does
			if word, _ := c.drop(); word != "" || c.read(copies41) != "" {
				t.Errorf("the next try: %q, copies.json %q", word, c.read(copies41))
			}
		})
	}
}

// Only copies and old databases go, and only those of the record; with none there is nothing to do.
func TestDroppingTakesTheCopiesAndTheRecordAway(t *testing.T) {
	c := copiedServer(t)
	names := c.wantNames()
	if word, database := c.drop(); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	if len(c.ran) != 1 || c.ran[0].Verb != "drop" || !slices.Equal(c.ran[0].Databases, names) {
		t.Errorf("update.json: %+v", c.ran)
	}
	if c.read(copies41) != "" || len(c.there) != 3 {
		t.Errorf("copies.json %q, databases %v", c.read(copies41), c.there)
	}
	if word, _ := c.drop(); word != "" || len(c.ran) != 1 {
		t.Errorf("a second time: %q, the unit ran %d times", word, len(c.ran))
	}
}

// The unit's body: it does only what a whole order of this environment names. The stand-in Python leaves a mark when
// it is reached; the order itself is read from the credential that systemd gave.
func TestTheCopyBodyTakesOnlyAWholeOrderOfItsOwnDatabases(t *testing.T) {
	d := deployable(t, databases("prod", "crm"))
	mark := d.python + "/reached"
	d.write0(d.python+"/python3", "#!/bin/sh\ncat >/dev/null\n: >"+mark+"\n")
	if err := os.Chmod(d.python+"/python3", 0o755); err != nil {
		t.Fatal(err)
	}
	body, ok := any(d.s).(interface{ runTryCopy([]string, io.Writer) int })
	if !ok {
		t.Fatal("not built: want func (s server) runTryCopy(args []string, out io.Writer) int, the body of `job run try-copy`")
	}
	l := d.list()
	good := copyJob{Version: 1, Order: orderHash, Verb: "copy", Modules: []string{}, Minutes: 7}
	for i, name := range l.Databases {
		good.Databases = append(good.Databases, copyNames{name, "shiso-copy-e41-" + strconv.Itoa(i), "shiso-old-e41-" + strconv.Itoa(i)})
	}
	run := func(environment string, text string) (reached bool, said string) {
		folder := t.TempDir()
		if text != "" {
			if err := os.WriteFile(folder+"/job", []byte(text), 0o400); err != nil {
				t.Fatal(err)
			}
		}
		t.Setenv("CREDENTIALS_DIRECTORY", folder)
		os.Remove(mark)
		var out bytes.Buffer
		body.runTryCopy([]string{"--environment", environment, "--name", "acme-prod", "--python", d.python + "/python3", "--odoo", "/opt/odoo/odoo-bin"}, &out)
		_, err := os.Stat(mark)
		return err == nil, out.String()
	}
	text := func(change func(j *copyJob)) string {
		j := good
		j.Databases = slices.Clone(good.Databases)
		change(&j)
		b, _ := json.Marshal(j)
		return string(b) + "\n"
	}
	if os.Geteuid() != 0 { // as root it does nothing at all
		if reached, said := run("41", text(func(*copyJob) {})); !reached {
			t.Fatalf("a whole order does not reach Python: %s", said)
		}
	}
	for what, order := range map[string]string{
		"no credential":           "",
		"not JSON":                "copy\n",
		"an unknown verb":         text(func(j *copyJob) { j.Verb = "erase" }),
		"an unknown version":      text(func(j *copyJob) { j.Version = 2 }),
		"a database of another":   text(func(j *copyJob) { j.Databases[0].Name = "else" }),
		"a name with a quote":     text(func(j *copyJob) { j.Databases[0].Name = `prod"; DROP DATABASE else; --` }),
		"a copy that is a client": text(func(j *copyJob) { j.Databases[0].Copy = "else" }),
		"an old that is a client": text(func(j *copyJob) { j.Databases[0].Old = l.Databases[1] }),
		"a neighbour's copy":      text(func(j *copyJob) { j.Databases[0].Copy = "shiso-copy-e42-0" }),
		"two on one copy":         text(func(j *copyJob) { j.Databases[1].Copy = j.Databases[0].Copy }),
		"no database":             text(func(j *copyJob) { j.Databases = nil }),
	} {
		if reached, said := run("41", order); reached || strings.Contains(said, `"done"`) {
			t.Errorf("%s: reached %v: %s", what, reached, said)
		}
	}
	if reached, _ := run("42", text(func(*copyJob) {})); reached {
		t.Error("an order for the list of another environment reaches Python")
	}
}
