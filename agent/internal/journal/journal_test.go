package journal

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	bolt "go.etcd.io/bbolt"
)

func open(t *testing.T) (*Journal, string) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "journal.db")
	j, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { j.Close() })
	return j, path
}

func task(id, hash, resource string, gen uint64, mutation bool) New {
	return New{TaskID: id, Type: "noop.marker", Resource: resource, ArgsSHA256: hash, Generation: gen,
		Mutation: mutation, ExpiresAt: time.Now().Add(time.Hour), Envelope: []byte(`{"task_id":"` + id + `"}`)}
}

func mustAccept(t *testing.T, j *Journal, n New, want Outcome) Entry {
	t.Helper()
	out, e, err := j.Accept(n)
	if err != nil || out != want {
		t.Fatalf("Accept(%s) = %v, %v; want %v", n.TaskID, out, err, want)
	}
	return e
}

func TestStateMachineOneTransactionPerStep(t *testing.T) {
	j, _ := open(t)
	e := mustAccept(t, j, task("t1", "h1", "host:1", 3, true), Created)
	if e.Latest().State != Accepted || e.Latest().Seq != 1 {
		t.Fatalf("accepted entry: %+v", e.Transitions)
	}
	res, err := j.Start("t1", time.Now())
	if err != nil || res.Refused != "" || res.Entry.Latest().State != Started || res.Entry.Latest().Seq != 2 {
		t.Fatalf("Start: %+v %v", res, err)
	}
	if g, _ := j.MaxGeneration("host:1"); g != 3 {
		t.Fatalf("the generation is persisted with started: %d", g)
	}
	done, err := j.Finish("t1", Succeeded, []byte(`{"ok":1}`), "")
	if err != nil || done.Latest().State != Succeeded || done.Latest().Seq != 3 {
		t.Fatalf("Finish: %+v %v", done, err)
	}
	if _, err := j.Finish("t1", Failed, nil, "execution_error"); !errors.Is(err, ErrState) {
		t.Fatalf("a finished task cannot finish again: %v", err)
	}
	if _, err := j.Start("t1", time.Now()); !errors.Is(err, ErrState) {
		t.Fatalf("a finished task cannot start again: %v", err)
	}
}

func TestSameTaskIDSameHashIsAReplayAndDifferentHashIsAConflict(t *testing.T) {
	j, _ := open(t)
	mustAccept(t, j, task("t1", "h1", "host:1", 1, true), Created)
	again := mustAccept(t, j, task("t1", "h1", "host:1", 1, true), Replay)
	if len(again.Transitions) != 1 {
		t.Fatalf("a replay writes nothing: %+v", again.Transitions)
	}
	kept := mustAccept(t, j, task("t1", "OTHER", "host:1", 1, true), Conflict)
	if kept.ArgsSHA256 != "h1" || len(kept.Transitions) != 1 {
		t.Fatalf("the original entry is untouched: %+v", kept)
	}
	if _, _, err := j.Reject(task("t1", "OTHER", "host:1", 1, true), "schema_invalid"); err != nil {
		t.Fatal(err)
	}
	if got, _ := j.Get("t1"); len(got.Transitions) != 1 {
		t.Fatalf("a refusal never overwrites an existing entry: %+v", got.Transitions)
	}
}

func TestLowerGenerationIsRejectedEqualAndHigherAreNot(t *testing.T) {
	j, _ := open(t)
	mustAccept(t, j, task("a", "ha", "host:1", 5, true), Created)
	if _, err := j.Start("a", time.Now()); err != nil {
		t.Fatal(err)
	}
	stale := mustAccept(t, j, task("b", "hb", "host:1", 4, true), StaleFence)
	if s := stale.Latest(); s.State != Rejected || s.ErrorCode != "stale_fence" {
		t.Fatalf("stale: %+v", s)
	}
	mustAccept(t, j, task("c", "hc", "host:1", 5, true), Created) // equal: several steps, one lease
	mustAccept(t, j, task("d", "hd", "host:1", 6, true), Created)
	if g, _ := j.MaxGeneration("host:1"); g != 5 {
		t.Fatalf("accepting does not raise the maximum, starting does: %d", g)
	}
	// d starts first (generation 6); c, accepted earlier at 5, is now stale when it starts.
	if res, _ := j.Start("d", time.Now()); res.Refused != "" {
		t.Fatalf("d: %+v", res)
	}
	res, err := j.Start("c", time.Now())
	if err != nil || res.Refused != "stale_fence" || res.Entry.Latest().State != Rejected {
		t.Fatalf("c must be refused at start: %+v %v", res, err)
	}
	// other resources and observations are independent of the maximum
	mustAccept(t, j, task("e", "he", "host:2", 1, true), Created)
	mustAccept(t, j, task("f", "hf", "host:1", 0, false), Created)
	if _, err := j.Start("f", time.Now()); err != nil {
		t.Fatal(err)
	}
	if g, _ := j.MaxGeneration("host:1"); g != 6 {
		t.Fatalf("an observation leaves the maximum alone: %d", g)
	}
}

func TestStartRefusesAnExpiredTask(t *testing.T) {
	j, _ := open(t)
	n := task("t1", "h1", "host:1", 1, true)
	n.ExpiresAt = time.Now().Add(-time.Second)
	mustAccept(t, j, n, Created)
	res, err := j.Start("t1", time.Now())
	if err != nil || res.Refused != "expired" {
		t.Fatalf("%+v %v", res, err)
	}
	if g, _ := j.MaxGeneration("host:1"); g != 0 {
		t.Fatalf("a refused task leaves the maximum alone: %d", g)
	}
}

func TestSequenceRisesAcrossTasksAndAckSettlesEntries(t *testing.T) {
	j, _ := open(t)
	mustAccept(t, j, task("a", "ha", "host:1", 1, true), Created)
	b := mustAccept(t, j, task("b", "hb", "host:2", 1, true), Created)
	if b.Latest().Seq != 2 {
		t.Fatalf("one sequence for the whole journal: %d", b.Latest().Seq)
	}
	open1, _ := j.Unsettled()
	if len(open1) != 2 || open1[0].TaskID != "a" {
		t.Fatalf("both are unsettled, oldest first: %+v", open1)
	}
	j.Start("a", time.Now())
	j.Finish("a", Succeeded, []byte(`{}`), "")
	for _, seq := range []uint64{1, 3, 4} {
		if err := j.Ack("a", seq, false); err != nil {
			t.Fatal(err)
		}
	}
	if got, _ := j.Unsettled(); len(got) != 1 || got[0].TaskID != "b" {
		t.Fatalf("a is terminal and fully acknowledged, so it leaves the open set: %+v", got)
	}
	if err := j.Ack("a", 99, false); !errors.Is(err, ErrNotFound) {
		t.Fatalf("unknown sequence: %v", err)
	}
}

func TestStateSurvivesReopen(t *testing.T) {
	j, path := open(t)
	mustAccept(t, j, task("a", "ha", "host:1", 7, true), Created)
	j.Start("a", time.Now())
	j.Close()
	again, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer again.Close()
	if g, _ := again.MaxGeneration("host:1"); g != 7 {
		t.Fatalf("generation after reopen: %d", g)
	}
	if e, err := again.Get("a"); err != nil || e.Latest().State != Started {
		t.Fatalf("%+v %v", e, err)
	}
}

func fileHash(t *testing.T, path string) [32]byte {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return sha256.Sum256(b)
}

func TestANewerSchemaIsRefusedWithoutTouchingTheFile(t *testing.T) {
	j, path := open(t)
	mustAccept(t, j, task("a", "ha", "host:1", 1, true), Created)
	if err := j.db.Update(func(tx *bolt.Tx) error {
		return tx.Bucket(bucketMeta).Put(keyVersion, []byte(strconv.Itoa(Version+1)))
	}); err != nil {
		t.Fatal(err)
	}
	j.Close()
	before := fileHash(t, path)
	info, _ := os.Stat(path)
	if _, err := Open(path); !errors.Is(err, ErrNewerVersion) {
		t.Fatalf("want ErrNewerVersion, got %v", err)
	}
	if fileHash(t, path) != before {
		t.Fatal("the journal file changed while being refused")
	}
	if after, _ := os.Stat(path); !after.ModTime().Equal(info.ModTime()) {
		t.Fatal("the journal file was written while being refused")
	}
}

func TestOpenWritesTheVersionKey(t *testing.T) {
	j, _ := open(t)
	v, err := func() (int, error) { return readVersion(j.db) }()
	if err != nil || v != Version {
		t.Fatalf("journal_version = %d, %v", v, err)
	}
}

// --- crash safety: a real kill -9 inside and after a transaction --------------------------------

func TestHelperCrash(t *testing.T) {
	mode, path := os.Getenv("JOURNAL_CRASH_MODE"), os.Getenv("JOURNAL_CRASH_PATH")
	if mode == "" {
		t.Skip("helper process")
	}
	j, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	switch mode {
	case "mid-transaction": // the transaction has written but not committed when the process dies
		j.db.Update(func(tx *bolt.Tx) error {
			e := newEntry(task("lost", "h", "host:1", 9, true))
			if err := j.transition(tx, &e, Accepted, nil, ""); err != nil {
				return err
			}
			syscall.Kill(os.Getpid(), syscall.SIGKILL)
			return nil
		})
	case "after-commit":
		if _, _, err := j.Accept(task("kept", "h", "host:1", 9, true)); err != nil {
			t.Fatal(err)
		}
		if _, err := j.Start("kept", time.Now()); err != nil {
			t.Fatal(err)
		}
		syscall.Kill(os.Getpid(), syscall.SIGKILL)
	}
	t.Fatal("not reached")
}

func crash(t *testing.T, mode, path string) {
	t.Helper()
	cmd := exec.Command(os.Args[0], "-test.run=^TestHelperCrash$")
	cmd.Env = append(os.Environ(), "JOURNAL_CRASH_MODE="+mode, "JOURNAL_CRASH_PATH="+path)
	err := cmd.Run()
	var ee *exec.ExitError
	if !errors.As(err, &ee) || ee.Sys().(syscall.WaitStatus).Signal() != syscall.SIGKILL {
		t.Fatalf("the helper should have died of SIGKILL, got %v", err)
	}
}

func TestKillMinusNineInsideATransactionLeavesNoTrace(t *testing.T) {
	path := filepath.Join(t.TempDir(), "journal.db")
	j, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	mustAccept(t, j, task("before", "h", "host:1", 1, true), Created)
	j.Close()

	crash(t, "mid-transaction", path)

	j, err = Open(path)
	if err != nil {
		t.Fatalf("the journal must reopen after a kill: %v", err)
	}
	defer j.Close()
	if _, err := j.Get("lost"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("the uncommitted entry must not exist: %v", err)
	}
	if g, _ := j.MaxGeneration("host:1"); g != 0 {
		t.Fatalf("no generation from an uncommitted transaction: %d", g)
	}
	if e, err := j.Get("before"); err != nil || e.Latest().State != Accepted {
		t.Fatalf("committed state is intact: %+v %v", e, err)
	}
}

func TestKillMinusNineAfterCommitKeepsStartedAndTheGeneration(t *testing.T) {
	path := filepath.Join(t.TempDir(), "journal.db")
	crash(t, "after-commit", path)
	j, err := Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	e, err := j.Get("kept")
	if err != nil || e.Latest().State != Started {
		t.Fatalf("started was committed: %+v %v", e, err)
	}
	if g, _ := j.MaxGeneration("host:1"); g != 9 {
		t.Fatalf("started and the generation are one transaction: %d", g)
	}
	if got, _ := j.Unsettled(); len(got) != 1 || got[0].TaskID != "kept" {
		t.Fatalf("the open set survived: %+v", got)
	}
}

// --- schema migration (packet A7, decision 0035) ------------------------------------------------

func migrationSteps(applied *[]int, failAt int) []Step {
	step := func(n int) Step {
		return func(tx *bolt.Tx) error {
			*applied = append(*applied, n)
			if _, err := tx.CreateBucketIfNotExists([]byte("v" + strconv.Itoa(n+1))); err != nil {
				return err
			}
			if n == failAt {
				return errors.New("boom")
			}
			return nil
		}
	}
	return []Step{step(1), step(2)}
}

func versionOf(t *testing.T, path string) int {
	t.Helper()
	_, v, err := ReadAll(path)
	if err != nil {
		t.Fatal(err)
	}
	return v
}

func TestTheShippedStepsMatchTheShippedVersion(t *testing.T) {
	if len(steps) != Version-1 {
		t.Fatalf("Version %d needs %d steps, have %d", Version, Version-1, len(steps))
	}
}

func TestMigrationRunsEveryStepInOrderInOneTransactionAndKeepsTheHistory(t *testing.T) {
	j, path := open(t)
	mustAccept(t, j, task("a", "ha", "host:1", 1, true), Created)
	j.Close()
	var applied []int
	m, err := openWith(path, migrationSteps(&applied, 0))
	if err != nil {
		t.Fatal(err)
	}
	if got := fmt.Sprint(applied); got != "[1 2]" {
		t.Fatalf("steps applied %s, want [1 2] in order", got)
	}
	if _, err := m.Get("a"); err != nil {
		t.Fatalf("the history survived the migration: %v", err)
	}
	m.Close()
	if v := versionOf(t, path); v != 3 {
		t.Fatalf("version %d after two steps, want 3", v)
	}
	again := []int{}
	m, err = openWith(path, migrationSteps(&again, 0))
	if err != nil || len(again) != 0 {
		t.Fatalf("a migrated file is not migrated again: %v %v", err, again)
	}
	m.Close()
}

func TestAFailingStepLeavesTheFileByteIdentical(t *testing.T) {
	j, path := open(t)
	mustAccept(t, j, task("a", "ha", "host:1", 1, true), Created)
	j.Close()
	before := fileHash(t, path)
	var applied []int
	if _, err := openWith(path, migrationSteps(&applied, 2)); err == nil || !strings.Contains(err.Error(), "boom") {
		t.Fatalf("want the step's error, got %v", err)
	}
	if fmt.Sprint(applied) != "[1 2]" {
		t.Fatalf("step 1 ran before step 2 failed: %v", applied)
	}
	if fileHash(t, path) != before {
		t.Fatal("a failed migration changed the journal file (step 1 was not rolled back)")
	}
	if v := versionOf(t, path); v != 1 {
		t.Fatalf("version %d, want 1", v)
	}
	j, err := Open(path) // and the file still opens with the shipped schema
	if err != nil {
		t.Fatal(err)
	}
	j.Close()
}

func TestAnOlderAgentRefusesAMigratedFileUntouched(t *testing.T) {
	j, path := open(t)
	j.Close()
	var applied []int
	m, err := openWith(path, migrationSteps(&applied, 0))
	if err != nil {
		t.Fatal(err)
	}
	m.Close()
	before := fileHash(t, path)
	if _, err := Open(path); !errors.Is(err, ErrNewerVersion) { // this build ships schema 1
		t.Fatalf("want ErrNewerVersion, got %v", err)
	}
	if fileHash(t, path) != before {
		t.Fatal("refusing the newer file changed it")
	}
}

func TestReadAllListsEveryEntryWithoutWriting(t *testing.T) {
	j, path := open(t)
	mustAccept(t, j, task("a", "ha", "host:1", 1, true), Created)
	mustAccept(t, j, task("b", "hb", "host:2", 1, true), Created)
	j.Close()
	before := fileHash(t, path)
	entries, v, err := ReadAll(path)
	if err != nil || v != Version || len(entries) != 2 || entries[0].TaskID != "a" {
		t.Fatalf("%+v %d %v", entries, v, err)
	}
	if fileHash(t, path) != before {
		t.Fatal("ReadAll wrote to the file")
	}
}
