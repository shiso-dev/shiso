package jobs

// Dropping is the one step that nobody can undo. These are the cases in which it must start nothing: a way back that
// did not reach every database, and a record that another order left. Each database here has contents, so that the
// question is whether the good ones are still there.

import (
	"context"
	"encoding/json"
	"io"
	"maps"
	"os"
	"strconv"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

var otherOrder = strings.Repeat("c", 64)

func (c *copying) dropAs(order string, wentBack bool) (string, string) {
	return c.s.dropCopies(context.Background(), c.l, order, wentBack)
}

func (c *copying) putBackAs(ctx context.Context, order string) (string, string) {
	return c.s.putDatabasesBack(ctx, c.l, order, 7)
}

// updatedServer holds the good contents in each copy and updated ones in each database. contents follows what the
// stand-in unit does.
func updatedServer(t *testing.T) (c *copying, contents map[string]string) {
	t.Helper()
	c = exchangedServer(t)
	contents = map[string]string{}
	for _, d := range c.wantNames() {
		contents[d.Name], contents[d.Copy] = "updated", "good "+d.Name
	}
	c.unit = func(job copyJob) string {
		for _, d := range job.Databases {
			_, copied := c.there[d.Copy]
			switch {
			case job.Verb == "put_back" && copied:
				contents[d.Old], contents[d.Name] = contents[d.Name], contents[d.Copy]
				delete(contents, d.Copy)
			case job.Verb == "drop":
				delete(contents, d.Copy)
				delete(contents, d.Old)
			}
		}
		return c.exchanges(job)
	}
	return c, contents
}

func (c *copying) wantTheGoodOnes(contents map[string]string) {
	c.t.Helper()
	for _, d := range c.wantNames() {
		if contents[d.Name] != "good "+d.Name && contents[d.Copy] != "good "+d.Name {
			c.t.Errorf("the good contents of %s are gone: %v", d.Name, contents)
		}
	}
}

// wantNoDrop is a drop that starts nothing and changes nothing.
func (c *copying) wantNoDrop(order string, wentBack bool, word, database string) {
	c.t.Helper()
	there, record, ran := maps.Clone(c.there), c.read(copies41), len(c.ran)
	got, of := c.dropAs(order, wentBack)
	if got != word || of != database || len(c.ran) != ran || !maps.Equal(c.there, there) || c.read(copies41) != record {
		c.t.Errorf("%q %q, want %q %q; the unit ran %d times more; %v", got, of, word, database, len(c.ran)-ran, c.there)
	}
}

func TestAfterAWayBackThatDidNotReachEveryDatabaseNothingIsDropped(t *testing.T) {
	for _, place := range []string{"", "db.example.com"} {
		for _, done := range []int{0, 1} { // how many databases were exchanged
			for _, end := range []string{"an error", "a cut", "a time limit"} {
				t.Run(place+" "+strconv.Itoa(done)+" "+end, func(t *testing.T) {
					c, contents := updatedServer(t)
					if place != "" {
						c.l.Socket = place
					}
					ctx, cancel := context.WithCancel(context.Background())
					defer cancel()
					whole := c.unit
					c.unit = func(job copyJob) string {
						job.Databases = job.Databases[:done]
						whole(job)
						switch end {
						case "a cut":
							panic("cut")
						case "a time limit":
							cancel()
						}
						return unitSaid("copy_failed")
					}
					cut(func() { c.putBackAs(ctx, orderHash) })
					c.unit = whole
					// On this server root marks what it saw back, unless it was cut itself.
					unmarked := 0
					if place == "" && end != "a cut" {
						unmarked = done
					}
					c.wantNoDrop(orderHash, true, "database_unclear", c.l.Databases[unmarked])
					c.wantTheGoodOnes(contents)
				})
			}
		}
	}
}

func TestAfterAWholeWayBackTheRestIsDropped(t *testing.T) {
	c, contents := updatedServer(t)
	if word, database := c.putBackAs(context.Background(), orderHash); word != "" {
		t.Fatalf("%q %q", word, database)
	}
	if word, database := c.dropAs(orderHash, true); word != "" || c.read(copies41) != "" || len(c.there) != 3 {
		t.Errorf("%q %q, %v", word, database, c.there)
	}
	c.wantTheGoodOnes(contents)
}

// A copy that was lost is not dropped over: the record is the only witness of it.
func TestOnTheWayBackALostCopyKeepsTheRecord(t *testing.T) {
	c, _ := updatedServer(t)
	delete(c.there, c.wantNames()[1].Copy)
	if word, _ := c.putBackAs(context.Background(), orderHash); word != "database_unclear" {
		t.Fatalf("%q", word)
	}
	c.wantNoDrop(orderHash, true, "database_unclear", c.l.Databases[0])
}

func TestTheCopiesOfAnotherOrderAreLeftAlone(t *testing.T) {
	c, contents := updatedServer(t)
	if word, _ := c.s.copyDatabases(context.Background(), c.l, otherOrder, 7); word != "copy_kept" {
		t.Fatalf("%q", word)
	}
	for _, wentBack := range []bool{false, true} {
		c.wantNoDrop(otherOrder, wentBack, "copy_kept", "")
	}
	record := c.read(copies41)
	if word, _ := c.putBackAs(context.Background(), otherOrder); word != "copy_kept" || len(c.ran) != 0 || c.read(copies41) != record {
		t.Errorf("put back: %q, ran %v", word, c.verbs())
	}
	c.wantTheGoodOnes(contents)
}

// A database that takes no connections could be copied and then never let its copy be dropped.
func TestAClosedDatabaseIsRefusedBeforeItIsWrittenDown(t *testing.T) {
	c := exchanging(t)
	c.there["prod"] = aDatabase{"odoo", false}
	if word, database := c.copy(context.Background()); word != "database_unclear" || database != "prod" || c.read(copies41) != "" || len(c.ran) != 0 {
		t.Errorf("%q %q, ran %v, %q", word, database, c.verbs(), c.read(copies41))
	}
}

func TestRootRefusesABrokenCopy(t *testing.T) {
	c := exchanging(t)
	run := c.s.run
	c.s.run = func(ctx context.Context, uid int, program string, args ...string) (string, error) {
		text, err := run(ctx, uid, program, args...)
		if program == "psql" && len(c.ran) > 0 {
			var answer map[string]any
			if e := json.Unmarshal([]byte(text), &answer); e != nil {
				t.Fatal(e)
			}
			answer["broken"] = []string{"shiso-copy-e41-1"}
			b, _ := json.Marshal(answer)
			text = string(b) + "\n"
		}
		return text, err
	}
	if word, database := c.copy(context.Background()); word != "copy_not_equal" || database != c.l.Databases[1] {
		t.Errorf("%q %q", word, database)
	}
}

// journal is what root writes while f runs.
func journal(t *testing.T, f func()) string {
	t.Helper()
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	old := os.Stderr
	os.Stderr = w
	defer func() { os.Stderr = old }()
	f()
	w.Close()
	text, _ := io.ReadAll(r)
	return string(text)
}

func TestRootSaysWhatItFoundWhenADatabaseIsUnclear(t *testing.T) {
	for name, ask := range map[string]func(c *copying) (string, string){
		"put back":           func(c *copying) (string, string) { return c.putBackAs(context.Background(), orderHash) },
		"drop":               func(c *copying) (string, string) { return c.dropAs(orderHash, false) },
		"drop, the way back": func(c *copying) (string, string) { return c.dropAs(orderHash, true) },
	} {
		t.Run(name, func(t *testing.T) {
			c := exchangedServer(t)
			first := c.wantNames()[0]
			delete(c.there, first.Copy)
			c.there[first.Name] = aDatabase{"odoo", name != "drop"}
			var word string
			said := journal(t, func() { word, _ = ask(c) })
			for _, want := range []string{`"` + first.Name + `" `, `owner "odoo"`, `"` + first.Copy + `" not there`, `"` + first.Old + `" not there`} {
				if word != "database_unclear" || !strings.Contains(said, want) || strings.Count(said, "\n") != 1 {
					t.Errorf("%q, want %s in one line: %q", word, want, said)
				}
			}
		})
	}
}

// A mark is the word true, in the one spelling that root writes.
func TestAMarkThatRootDidNotWriteIsNotBelieved(t *testing.T) {
	c := exchangedServer(t)
	raw, end := c.read(copies41), `41-1"}`
	for _, text := range []string{
		strings.Replace(raw, end, `41-1","back":"true"}`, 1),
		strings.Replace(raw, end, `41-1","Back":true}`, 1),
		strings.Replace(raw, end, `41-1","back":false}`, 1),
		raw + raw,
	} {
		if _, err := deploy.ParseCopies([]byte(text), c.l.Environment); err == nil {
			t.Errorf("believed: %s", text)
		}
	}
}
