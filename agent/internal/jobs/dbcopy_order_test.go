package jobs

// The order of the end of putting back: the databases are exchanged, root looks, root writes its marks, and only
// then is anything dropped. The unit here is a stand-in of its own, which keeps the old database.

import (
	"context"
	"errors"
	"io/fs"
	"maps"
	"os"
	"slices"
	"strings"
	"testing"
)

func exchanging(t *testing.T) *copying {
	t.Helper()
	c := newCopying(t)
	c.unit = c.exchanges
	return c
}

func (c *copying) exchanges(job copyJob) string {
	for _, d := range job.Databases {
		copied, ok := c.there[d.Copy]
		switch {
		case job.Verb == "copy":
			c.there[d.Copy] = aDatabase{c.there[d.Name].owner, false}
		case job.Verb == "put_back" && ok:
			c.there[d.Old] = aDatabase{c.there[d.Name].owner, false}
			c.there[d.Name] = aDatabase{copied.owner, true}
			delete(c.there, d.Copy)
		case job.Verb == "drop":
			delete(c.there, d.Copy)
			delete(c.there, d.Old)
		}
	}
	return unitSaid("done")
}

func exchangedServer(t *testing.T) *copying {
	t.Helper()
	c := exchanging(t)
	if word, database := c.copy(context.Background()); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	c.ran, c.calls = nil, nil
	return c
}

func (c *copying) verbs() (all []string) {
	for _, job := range c.ran {
		all = append(all, job.Verb)
	}
	return all
}

func (c *copying) marked() int { return strings.Count(c.read(copies41), `"back":true`) }

func (c *copying) wantWhole(what string) {
	c.t.Helper()
	for _, name := range c.l.Databases {
		if c.there[name] != (aDatabase{"odoo", true}) {
			c.t.Errorf("%s: %s is %+v", what, name, c.there[name])
		}
	}
}

func TestTheOldDatabaseStaysUntilItsMarkIsWrittenAndTheUnitIsToldTheMark(t *testing.T) {
	c := exchangedServer(t)
	if word, database := c.putBack(); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	if _, old := c.there["shiso-old-e41-1"]; !old || c.marked() != 2 || !slices.Equal(c.verbs(), []string{"put_back"}) {
		t.Fatalf("old there %v, %d marks, ran %v", old, c.marked(), c.verbs())
	}
	order := ""
	c.started = func() { order = c.read(copyOrder41) }
	if word, database := c.drop(); word != "" || len(c.there) != 3 || c.read(copies41) != "" {
		t.Errorf("%q %q, %v, %q", word, database, c.there, c.read(copies41))
	}
	if strings.Count(order, `"back":true`) != 2 {
		t.Errorf("the unit was not told the marks: %q", order)
	}
}

// Only an exchange leaves the database, no copy and the old one, both of one owner.
func TestRootBelievesBackOnlyForWhatAnExchangeLeaves(t *testing.T) {
	for name, spoil := range map[string]func(c *copying, d copyNames){
		"the copy was dropped, nothing exchanged": func(c *copying, d copyNames) { delete(c.there, d.Old) },
		"another owner": func(c *copying, d copyNames) { c.there[d.Name] = aDatabase{"other", true} },
	} {
		t.Run(name, func(t *testing.T) {
			c := exchangedServer(t)
			c.unit = func(job copyJob) string {
				answer := c.exchanges(job)
				spoil(c, job.Databases[1])
				return answer
			}
			if word, database := c.putBack(); word != "database_unclear" || database != c.l.Databases[1] || c.marked() != 1 {
				t.Errorf("%q %q, %d marks", word, database, c.marked())
			}
		})
	}
}

// All eight states of one database, with and without its mark.
func TestRootStartsNoDropForADatabaseThatIsNotThereOrUnclear(t *testing.T) {
	type row struct{ name, copy, old, back, closed bool }
	var rows []row
	for i := range 16 {
		rows = append(rows, row{name: i&1 != 0, copy: i&2 != 0, old: i&4 != 0, back: i&8 != 0})
	}
	rows = append(rows, row{name: true, copy: true, closed: true})
	for _, r := range rows {
		c := exchangedServer(t)
		d := c.wantNames()[1]
		for name, there := range map[string]bool{d.Name: r.name, d.Copy: r.copy, d.Old: r.old} {
			delete(c.there, name)
			if there {
				c.there[name] = aDatabase{"odoo", name == d.Name && !r.closed}
			}
		}
		if r.back {
			c.write(copies41, strings.Replace(c.read(copies41), d.Old+`"`, d.Old+`","back":true`, 1))
		}
		before, record := maps.Clone(c.there), c.read(copies41)
		// The end of a way back: the first database has no mark in any row, so nothing is started.
		if word, database := c.s.dropCopies(context.Background(), c.l, orderHash, true); word != "database_unclear" ||
			database != c.l.Databases[0] || len(c.ran) != 0 || !maps.Equal(c.there, before) || c.read(copies41) != record {
			t.Errorf("%+v, way back: %q %q, ran %v, %v", r, word, database, c.verbs(), c.there)
		}
		word, database := c.drop()
		if !r.name || r.closed || r.old && !r.back {
			if word != "database_unclear" || database != d.Name || len(c.ran) != 0 || !maps.Equal(c.there, before) || c.read(copies41) != record {
				t.Errorf("%+v: %q %q, ran %v, %v", r, word, database, c.verbs(), c.there)
			}
		} else if word != "" || c.read(copies41) != "" {
			t.Errorf("%+v: %q %q", r, word, database)
		}
	}
}

// cut ends root where the panic is, as a kill does.
func cut(f func()) {
	defer func() { _ = recover() }()
	f()
}

// blocked makes the next writing of copies.json fail, as on a full disk, until the returned function is called.
func (c *copying) blocked() (free func()) {
	c.t.Helper()
	half := c.s.at(copies41 + ".new")
	if err := os.MkdirAll(half+"/full", 0o700); err != nil {
		c.t.Fatal(err)
	}
	return func() {
		if err := os.RemoveAll(half); err != nil {
			c.t.Fatal(err)
		}
	}
}

// Before and after each write of putting back: update.json, the unit, root's look, copies.json.
func TestRootCutAroundEveryWriteOfPuttingBackEndsWell(t *testing.T) {
	for name, stop := range map[string]func(c *copying){
		"before the unit does anything": func(c *copying) {
			c.started = func() { panic("cut") }
			cut(func() { c.putBack() })
		},
		"after the unit": func(c *copying) {
			c.unit = func(job copyJob) string { c.exchanges(job); panic("cut") }
			cut(func() { c.putBack() })
		},
		"at the look after the unit": func(c *copying) {
			run := c.s.run
			c.s.run = func(ctx context.Context, uid int, program string, args ...string) (string, error) {
				if program == "psql" && len(c.ran) > 0 {
					panic("cut")
				}
				return run(ctx, uid, program, args...)
			}
			cut(func() { c.putBack() })
			c.s.run = run
		},
		"the marks cannot be written": func(c *copying) {
			free := c.blocked()
			if word, _ := c.putBack(); word == "" {
				c.t.Error("done without marks")
			}
			free()
		},
		"after the marks": func(c *copying) { c.putBack() },
	} {
		t.Run(name, func(t *testing.T) {
			c := exchangedServer(t)
			stop(c)
			c.started, c.unit = nil, c.exchanges
			if word, database := c.putBack(); word != "" {
				t.Fatalf("%q %q", word, database)
			}
			c.wantWhole("put back")
			if word, database := c.drop(); word != "" || c.read(copies41) != "" || len(c.there) != 3 {
				t.Errorf("%q %q, %v", word, database, c.there)
			}
		})
	}
}

func TestMarksThatCannotBeWrittenLeaveEveryOldDatabase(t *testing.T) {
	c := exchangedServer(t)
	free := c.blocked()
	c.putBack()
	if word, _ := c.drop(); word != "database_unclear" || len(c.there) != 5 {
		t.Errorf("%q, %v", word, c.there)
	}
	free()
	if word, database := c.putBack(); word != "" {
		t.Errorf("%q %q", word, database)
	}
}

// A server elsewhere cannot be asked by root, so the unit looks before any name is written down.
func TestForAServerElsewhereTheUnitLooksBeforeTheRecordIsWritten(t *testing.T) {
	c := exchanging(t)
	c.l.Socket = "db.example.com"
	var records []bool
	c.started = func() { records = append(records, c.read(copies41) != "") }
	if word, _ := c.copy(context.Background()); word != "" || !slices.Equal(c.verbs(), []string{"look", "copy"}) || !slices.Equal(records, []bool{false, true}) {
		t.Errorf("%q, ran %v, a record at each start %v", word, c.verbs(), records)
	}

	c = exchanging(t)
	c.l.Socket = "db.example.com"
	c.unit = func(copyJob) string { return unitSaid("copy_in_the_way", 1) }
	word, database := c.copy(context.Background())
	if word != "copy_in_the_way" || database != c.l.Databases[1] || c.read(copies41) != "" || len(c.ran) != 1 {
		t.Errorf("somebody's copy is written down: %q %q, ran %v, %q", word, database, c.verbs(), c.read(copies41))
	}
}

func TestOnThisServerADatabaseThatIsNotThereIsWrittenNowhere(t *testing.T) {
	c := exchanging(t)
	delete(c.there, "prod")
	if word, database := c.copy(context.Background()); word != "database_unclear" || database != "prod" || c.read(copies41) != "" || len(c.ran) != 0 {
		t.Errorf("%q %q, ran %v, %q", word, database, c.verbs(), c.read(copies41))
	}
}

func TestNoOrderForTheUnitStaysAfterItsRun(t *testing.T) {
	c := exchanging(t)
	gone := func(after string) {
		t.Helper()
		if _, err := os.Lstat(c.s.at(copyOrder41)); !errors.Is(err, fs.ErrNotExist) {
			t.Errorf("after %s: %v", after, err)
		}
	}
	c.copy(context.Background())
	gone("copy")
	c.putBack()
	gone("put back")
	c.unit = func(copyJob) string { return unitSaid("not_dropped", 1) }
	c.drop()
	gone("a drop that failed")
}
