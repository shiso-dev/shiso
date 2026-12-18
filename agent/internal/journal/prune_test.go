package journal

import (
	"bytes"
	"fmt"
	"os"
	"testing"
	"time"
)

// settleAt journals a task through accepted, started and succeeded, acknowledges every
// transition, and stamps the transitions with the given time.
func settleAt(t *testing.T, j *Journal, id string, gen uint64, at time.Time, output []byte) {
	t.Helper()
	j.now = func() time.Time { return at }
	defer func() { j.now = time.Now }()
	mustAccept(t, j, task(id, "h-"+id, "host:1", gen, true), Created)
	if res, err := j.Start(id, at); err != nil || res.Refused != "" {
		t.Fatalf("Start %s: %+v %v", id, res, err)
	}
	e, err := j.Finish(id, Succeeded, output, "")
	if err != nil {
		t.Fatal(err)
	}
	for _, tr := range e.Transitions {
		if err := j.Ack(id, tr.Seq, false); err != nil {
			t.Fatal(err)
		}
	}
}

func ids(t *testing.T, j *Journal, path string) []string {
	t.Helper()
	j.Close()
	all, _, err := ReadAll(path)
	if err != nil {
		t.Fatal(err)
	}
	var out []string
	for _, e := range all {
		out = append(out, e.TaskID)
	}
	return out
}

// OPS-7: Prune(before) removes the settled entries whose last transition is older than before,
// and only those; the fence bucket is never touched (decisions 0020, 0183).
func TestPruneRemovesOnlyOldSettledEntriesAndNeverTheFence(t *testing.T) {
	j, path := open(t)
	now := time.Now()
	settleAt(t, j, "old-settled", 1, now.Add(-8*24*time.Hour), []byte(`{}`))
	settleAt(t, j, "recent-settled", 2, now.Add(-24*time.Hour), []byte(`{}`))

	j.now = func() time.Time { return now.Add(-9 * 24 * time.Hour) }
	mustAccept(t, j, task("old-open", "h-open", "host:1", 3, true), Created) // accepted, never finished
	if _, err := j.Start("old-open", now); err != nil {
		t.Fatal(err)
	}
	mustAccept(t, j, task("old-unacked", "h-un", "host:1", 4, true), Created)
	if _, err := j.Start("old-unacked", now); err != nil {
		t.Fatal(err)
	}
	if _, err := j.Finish("old-unacked", Failed, []byte(`{}`), "x"); err != nil { // terminal, nothing acknowledged
		t.Fatal(err)
	}
	j.now = time.Now

	removed, err := j.Prune(now.Add(-7 * 24 * time.Hour))
	if err != nil || removed != 1 {
		t.Fatalf("Prune = %d, %v; want 1 removed", removed, err)
	}
	if g, _ := j.MaxGeneration("host:1"); g != 4 {
		t.Fatalf("max generation after prune = %d; the fence must not move", g)
	}
	// the pruned task id may not be replayed below the fence either
	if out, _, err := j.Accept(task("late", "h-late", "host:1", 1, true)); err != nil || out != StaleFence {
		t.Fatalf("a mutation below the fence after a prune: %v %v", out, err)
	}
	got := ids(t, j, path)
	want := []string{"recent-settled", "old-open", "old-unacked", "late"}
	if len(got) != len(want) {
		t.Fatalf("entries after prune: %v, want %v", got, want)
	}
}

// OPS-7: the file stays within a size limit: pruned pages are reused, so a journal that takes in
// and prunes the same volume every cycle does not grow cycle after cycle.
func TestThePrunedJournalFileStopsGrowing(t *testing.T) {
	j, path := open(t)
	big := append(append([]byte(`{"v":"`), bytes.Repeat([]byte("x"), 60*1024)...), []byte(`"}`)...)
	now := time.Now()
	size := func() int64 {
		fi, err := os.Stat(path)
		if err != nil {
			t.Fatal(err)
		}
		return fi.Size()
	}
	gen := uint64(0)
	cycle := func(n int) {
		for i := 0; i < 40; i++ {
			gen++
			settleAt(t, j, fmt.Sprintf("c%d-%d", n, i), gen, now.Add(-10*24*time.Hour), big)
		}
		if _, err := j.Prune(now.Add(-7 * 24 * time.Hour)); err != nil {
			t.Fatal(err)
		}
	}
	cycle(0)
	first := size()
	for n := 1; n < 5; n++ {
		cycle(n)
	}
	if last := size(); last > first+first/4 {
		t.Fatalf("the journal grew from %d to %d bytes over 4 more prune cycles", first, last)
	}
}
