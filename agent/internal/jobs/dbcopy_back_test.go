package jobs

// "The database is there, with no copy and no old one" looks the same after it was put back and after its copy was
// lost. So root writes into copies.json which databases it saw back; without that mark the copy counts as lost.

import (
	"encoding/json"
	"slices"
	"testing"
)

// back are the marks of copies.json, in the order of the list.
func (c *copying) back() (marks []bool) {
	c.t.Helper()
	var r struct {
		Databases []struct{ Back bool }
	}
	if err := json.Unmarshal([]byte(c.read(copies41)), &r); err != nil {
		c.t.Fatalf("copies.json: %v", err)
	}
	for _, d := range r.Databases {
		marks = append(marks, d.Back)
	}
	return marks
}

func TestRootMarksOnlyTheDatabasesThatItSeesBack(t *testing.T) {
	c := copiedServer(t)
	if got := c.back(); !slices.Equal(got, []bool{false, false}) {
		t.Fatalf("marked before anything was put back: %v", got)
	}
	c.unit = func(job copyJob) string {
		answer := c.exchanges(job)
		c.there[job.Databases[1].Name] = aDatabase{"odoo", false}
		return answer
	}
	if word, _ := c.putBack(); word == "" {
		t.Fatal("a database that takes no connections is not back")
	}
	if got := c.back(); !slices.Equal(got, []bool{true, false}) {
		t.Errorf("%v", got)
	}
}

// The unit says done for a database whose copy is gone, as it cannot tell. Root can, by the missing mark.
func TestACopyThatWasLostIsNeverTakenForADatabaseThatIsBack(t *testing.T) {
	c := copiedServer(t)
	delete(c.there, c.wantNames()[1].Copy)
	if word, database := c.putBack(); word != "database_unclear" || database != c.l.Databases[1] {
		t.Errorf("%q %q", word, database)
	}
	if len(c.ran) != 0 || slices.Contains(c.back(), true) {
		t.Errorf("the unit ran %d times, marks %v", len(c.ran), c.back())
	}
}

// Once marked, putting back again is done, and the copies and old databases can be dropped.
func TestAMarkedDatabaseNeedsNoCopyAnyMore(t *testing.T) {
	c := exchangedServer(t)
	for range 2 {
		if word, database := c.putBack(); word != "" {
			t.Fatalf("%q %q", word, database)
		}
	}
	if got := c.back(); !slices.Equal(got, []bool{true, true}) {
		t.Errorf("%v", got)
	}
	if word, database := c.drop(); word != "" || c.read(copies41) != "" {
		t.Errorf("%q %q, copies.json %q", word, database, c.read(copies41))
	}
}

// For a PostgreSQL on another server there is no look of root's: the unit's "done" is all there is.
func TestForAServerElsewhereDoneMarksEveryDatabase(t *testing.T) {
	for _, row := range []struct {
		answer string
		want   []bool
	}{{unitSaid("database_unclear", 1), []bool{false, false}}, {unitSaid("done"), []bool{true, true}}} {
		c := copiedServer(t)
		c.l.Socket = "db.example.com"
		c.unit = func(copyJob) string { return row.answer }
		c.putBack()
		if got := c.back(); !slices.Equal(got, row.want) {
			t.Errorf("%v, want %v", got, row.want)
		}
	}
}
