package update

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/journal"
)

func (w *world) run(a *Applier) Result {
	w.t.Helper()
	res, err := a.Apply(context.Background())
	must(w.t, err)
	return res
}

func (w *world) requestGone() {
	w.t.Helper()
	for _, name := range []string{"request.json", "manifest.json", "shiso-agent-linux-amd64"} {
		if _, err := os.Lstat(filepath.Join(w.l.StateDir, "update", "staged", name)); err == nil {
			w.t.Fatalf("%s was not consumed", name)
		}
	}
}

func TestACorrectReleaseIsInstalledAndCommitted(t *testing.T) {
	w := newWorld(t)
	history := w.entries()
	journalBefore := w.fileHash(w.journal())
	w.stage(rel{})
	res := w.run(w.applier())
	if res.Outcome != OutcomeCommitted || res.Version != "0.2.0" {
		t.Fatalf("%+v\n%s", res, w.logs)
	}
	if w.read(w.l.AgentBin) != "new-good-agent" || w.read(w.l.HelperBin) != "new-helper" {
		t.Fatal("both binaries must be replaced together")
	}
	if fi, _ := os.Stat(w.l.AgentBin); fi.Mode().Perm() != 0o755 {
		t.Fatalf("mode %v", fi.Mode())
	}
	w.sys.assertCalls(t, "stop:"+AgentUnit, "restart:"+HelperUnit, "start:"+AgentUnit)
	if got := w.fileHash(w.journal()); got != journalBefore {
		t.Fatal("the journal changed although the fake agent did not touch it")
	}
	if !reflect.DeepEqual(w.entries(), history) {
		t.Fatal("history changed")
	}
	for _, p := range []string{w.l.AgentBin + ".prev", w.l.HelperBin + ".prev", filepath.Join(w.l.RootDir, "pending.json"),
		filepath.Join(w.l.RootDir, "journal.snapshot"), filepath.Join(w.l.StateDir, probationName), filepath.Join(w.l.StateDir, healthName)} {
		if _, err := os.Lstat(p); err == nil {
			t.Errorf("%s must be gone after the commit", p)
		}
	}
	if last := w.lastUpdate(); last.Outcome != "committed" || last.Version != "0.2.0" || last.From != "0.1.0" {
		t.Fatalf("%+v", last)
	}
	w.requestGone()
}

func TestWithNoRequestNothingHappens(t *testing.T) {
	w := newWorld(t)
	before := w.snapshotState()
	if res := w.run(w.applier()); res.Outcome != OutcomeNone {
		t.Fatalf("%+v", res)
	}
	w.assertUntouched(before, "no request")
}

func TestARemovedHelperIsNotInstalledOnTheHost(t *testing.T) {
	w := newWorld(t)
	must(t, os.Remove(w.l.HelperBin)) // installed with --without-helper
	w.stage(rel{})
	if res := w.run(w.applier()); res.Outcome != OutcomeCommitted {
		t.Fatalf("%+v", res)
	}
	if _, err := os.Lstat(w.l.HelperBin); err == nil {
		t.Fatal("the updater installed a helper the operator did not want")
	}
	w.sys.assertCalls(t, "stop:"+AgentUnit, "start:"+AgentUnit)
}

func TestEveryRefusalChangesNothingAtAll(t *testing.T) {
	_, otherKey, _ := ed25519.GenerateKey(rand.Reader)
	older := rel{version: "0.0.9"}
	cases := []struct {
		name   string
		r      rel
		tweak  func(*Applier)
		reason string
	}{
		{"signed by another key", rel{signWith: otherKey}, nil, "bad_signature"},
		{"manifest bytes changed after signing", rel{manifest: func(m []byte) []byte { return append(m, ' ') }}, nil, "bad_signature"},
		{"agent binary changed after the manifest", rel{binary: func(b []byte) []byte { return append(b, 'x') }}, nil, "file_mismatch"},
		{"same version again", rel{version: "0.1.0"}, nil, "not_newer"},
		{"an older, validly signed release (downgrade replay)", older, nil, "not_newer"},
		{"a prerelease of the installed version", rel{version: "0.1.0-rc.1"}, nil, "not_newer"},
		{"wrong architecture, validly signed", rel{goarch: "arm64"}, nil, "wrong_platform"},
		{"wrong os, validly signed", rel{goos: "darwin"}, nil, "wrong_platform"},
		{"a build with no release key", rel{}, func(a *Applier) { a.Key = nil }, "no_release_key"},
		{"a build with another key", rel{}, func(a *Applier) { a.Key, _, _ = ed25519.GenerateKey(rand.Reader) }, "bad_signature"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			w := newWorld(t)
			before := w.snapshotState()
			w.stage(c.r)
			a := w.applier()
			if c.tweak != nil {
				c.tweak(a)
			}
			res := w.run(a)
			if res.Outcome != OutcomeRefused || res.Reason != c.reason {
				t.Fatalf("%+v, want refused %s\n%s", res, c.reason, w.logs)
			}
			w.assertUntouched(before, c.name)
			w.requestGone()
			if last := w.lastUpdate(); last.Outcome != "refused" || last.Reason != c.reason {
				t.Fatalf("%+v", last)
			}
			if res := w.run(w.applier()); res.Outcome != OutcomeNone { // consumed: it does not loop
				t.Fatalf("the request came back: %+v", res)
			}
		})
	}
}

func TestStagedFilesChangedAfterTheAgentCheckedAreRefused(t *testing.T) {
	w := newWorld(t)
	before := w.snapshotState()
	w.stage(rel{})
	must(t, os.WriteFile(filepath.Join(w.l.StateDir, "update", "staged", "shiso-agent-linux-amd64"), []byte("evil"), 0o600))
	if res := w.run(w.applier()); res.Outcome != OutcomeRefused || res.Reason != "file_mismatch" {
		t.Fatalf("%+v", res)
	}
	w.assertUntouched(before, "tampered after staging")
}

func TestWhatIsVerifiedIsWhatIsInstalledEvenIfTheStagedFilesChangeMidway(t *testing.T) {
	w := newWorld(t)
	w.stage(rel{})
	dir := filepath.Join(w.l.StateDir, "update", "staged")
	a := w.applier()
	a.AfterCopy = func() { // the agent swaps the staged files after the updater copied them
		must(t, os.WriteFile(filepath.Join(dir, "shiso-agent-linux-amd64"), []byte("evil"), 0o600))
		must(t, os.WriteFile(filepath.Join(dir, "shiso-agent-helper-linux-amd64"), []byte("evil"), 0o600))
		older := rel{version: "0.0.1", signWith: w.priv, agent: []byte("a"), helper: []byte("b")}
		m, s, _, _ := older.bytes()
		must(t, os.WriteFile(filepath.Join(dir, "manifest.json"), m, 0o600))
		must(t, os.WriteFile(filepath.Join(dir, "manifest.json.sig"), s, 0o600))
	}
	if res := w.run(a); res.Outcome != OutcomeCommitted {
		t.Fatalf("%+v\n%s", res, w.logs)
	}
	if w.read(w.l.AgentBin) != "new-good-agent" || w.read(w.l.HelperBin) != "new-helper" {
		t.Fatal("the installed bytes are not the verified copy")
	}
}

func TestRollbackCases(t *testing.T) {
	cases := []struct {
		name, agent, reason string
		prepare             func(*world)
	}{
		{"the new binary exits at start", "new-exit", "new_agent_exited", nil},
		{"the new binary exits and is restarted by systemd", "new-flap", "new_agent_exited", nil},
		{"the new binary never becomes healthy", "new-hang", "health_timeout", nil},
		{"a health file with the wrong token is not health", "new-wrong-token", "health_timeout", nil},
		{"a stale health file from before does not count either", "new-hang", "health_timeout", func(w *world) {
			must(t, w.l.WriteHealth(Probation{Version: "0.2.0", Token: "left-over"}))
		}},
		{"the new binary migrated the journal forward and then exited", "new-migrate-exit", "new_agent_exited", nil},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			w := newWorld(t)
			history := w.entries()
			before := w.snapshotState()
			if c.prepare != nil {
				c.prepare(w)
			}
			w.stage(rel{agent: []byte(c.agent)})
			res := w.run(w.applier())
			if res.Outcome != OutcomeRolledBack || res.Reason != c.reason {
				t.Fatalf("%+v, want rolled back (%s)\n%s", res, c.reason, w.logs)
			}
			if got := w.snapshotState(); got != before {
				t.Fatalf("rollback did not restore agent, helper and journal byte for byte:\n%+v\n%+v", before, got)
			}
			j, err := journal.Open(w.journal()) // the old binary opens it: not a newer schema
			must(t, err)
			j.Close()
			if !reflect.DeepEqual(w.entries(), history) {
				t.Fatal("history changed")
			}
			w.sys.assertCalls(t, "stop:"+AgentUnit, "restart:"+HelperUnit, "start:"+AgentUnit, "stop:"+AgentUnit, "restart:"+HelperUnit, "start:"+AgentUnit)
			if st, _ := w.sys.State(AgentUnit); st.Active != "active" {
				t.Fatalf("the old agent must be running again: %+v", st)
			}
			for _, p := range []string{w.l.AgentBin + ".prev", w.l.HelperBin + ".prev", filepath.Join(w.l.StateDir, probationName)} {
				if _, err := os.Lstat(p); err == nil {
					t.Errorf("%s left behind", p)
				}
			}
			w.requestGone()
			if last := w.lastUpdate(); last.Outcome != "rolled_back" || last.Version != "0.2.0" || last.Reason != c.reason {
				t.Fatalf("%+v", last)
			}
			// It is not tried again on this host, even if the agent asks again.
			w.stage(rel{})
			if res := w.run(w.applier()); res.Outcome != OutcomeRefused || res.Reason != "previously_failed" {
				t.Fatalf("%+v", res)
			}
		})
	}
}

func TestAJournalMigratedByTheBrokenBinaryIsReplacedByTheSnapshot(t *testing.T) {
	w := newWorld(t)
	w.stage(rel{agent: []byte("new-migrate-exit")})
	a := w.applier()
	w.run(a)
	_, v, err := journal.ReadAll(w.journal())
	if err != nil || v != 1 {
		t.Fatalf("the journal must be schema 1 again: %d %v", v, err)
	}
}

func TestAFreshHostWithoutAJournalLosesTheOneTheBrokenBinaryMade(t *testing.T) {
	w := newWorld(t)
	must(t, os.Remove(w.journal()))
	w.stage(rel{agent: []byte("new-exit")})
	if res := w.run(w.applier()); res.Outcome != OutcomeRolledBack {
		t.Fatalf("%+v", res)
	}
	if _, err := os.Lstat(w.journal()); err == nil {
		t.Fatal("a journal that did not exist before the update must not exist after the rollback")
	}
}

func TestAKilledUpdaterIsRecoveredAtTheNextRun(t *testing.T) {
	for _, phase := range []string{"pending", "stopped", "snapshot", "swapped:shiso-agent-linux-amd64", "swapped:shiso-agent-helper-linux-amd64", "started"} {
		t.Run(phase, func(t *testing.T) {
			w := newWorld(t)
			history := w.entries()
			before := w.snapshotState()
			w.stage(rel{agent: []byte("new-migrate-exit")})
			a := w.applier()
			a.StopAfter = phase
			if _, err := a.Apply(context.Background()); !errors.Is(err, errStopped) {
				t.Fatalf("want the test stop, got %v", err)
			}
			// the next run has no request (the killed one consumed nothing), only the leftovers
			w.sys.mu.Lock()
			w.sys.calls = nil
			w.sys.mu.Unlock()
			res := w.run(w.applier())
			if res.Outcome != OutcomeRolledBack || res.Reason != "interrupted_update" {
				t.Fatalf("%+v\n%s", res, w.logs)
			}
			if got := w.snapshotState(); got != before {
				t.Fatalf("not restored:\n%+v\n%+v", before, got)
			}
			if !reflect.DeepEqual(w.entries(), history) {
				t.Fatal("history changed")
			}
			j, err := journal.Open(w.journal())
			must(t, err)
			j.Close()
		})
	}
}

func TestAnUpdaterKilledAfterTheCommitDecisionOnlyCleansUp(t *testing.T) {
	w := newWorld(t)
	w.stage(rel{})
	a := w.applier()
	a.StopAfter = "commit"
	if _, err := a.Apply(context.Background()); !errors.Is(err, errStopped) {
		t.Fatalf("%v", err)
	}
	res := w.run(w.applier())
	if res.Outcome != OutcomeCommitted {
		t.Fatalf("%+v", res)
	}
	if w.read(w.l.AgentBin) != "new-good-agent" {
		t.Fatal("a commit must never be rolled back")
	}
	if _, err := os.Lstat(w.l.AgentBin + ".prev"); err == nil {
		t.Fatal(".prev left")
	}
}

func TestPlantedLinksAndPipesInTheStateDirectoryAreNeverFollowed(t *testing.T) {
	t.Run("a staged binary that is a link", func(t *testing.T) {
		w := newWorld(t)
		before := w.snapshotState()
		w.stage(rel{})
		target := filepath.Join(w.outside, "secret")
		must(t, os.WriteFile(target, []byte("top secret"), 0o600))
		staged := filepath.Join(w.l.StateDir, "update", "staged", "shiso-agent-linux-amd64")
		must(t, os.Remove(staged))
		must(t, os.Symlink(target, staged))
		res := w.run(w.applier())
		if res.Outcome != OutcomeRefused || res.Reason != "staged_unusable" {
			t.Fatalf("%+v", res)
		}
		w.assertUntouched(before, "link")
		if entries, _ := os.ReadDir(filepath.Join(w.l.RootDir, "work")); len(entries) != 0 {
			t.Fatal("the link's target was copied into the root directory")
		}
	})
	t.Run("a FIFO in place of the manifest does not hang", func(t *testing.T) {
		w := newWorld(t)
		before := w.snapshotState()
		w.stage(rel{})
		fifo := filepath.Join(w.l.StateDir, "update", "staged", "manifest.json")
		must(t, os.Remove(fifo))
		must(t, syscall.Mkfifo(fifo, 0o600))
		if res := w.run(w.applier()); res.Outcome != OutcomeRefused || res.Reason != "staged_unusable" {
			t.Fatalf("%+v", res)
		}
		w.assertUntouched(before, "fifo")
	})
	t.Run("an oversized staged manifest", func(t *testing.T) {
		w := newWorld(t)
		before := w.snapshotState()
		w.stage(rel{})
		f, _ := os.OpenFile(filepath.Join(w.l.StateDir, "update", "staged", "manifest.json"), os.O_WRONLY|os.O_TRUNC, 0)
		must(t, f.Truncate(1<<20))
		f.Close()
		if res := w.run(w.applier()); res.Outcome != OutcomeRefused || res.Reason != "staged_unusable" {
			t.Fatalf("%+v", res)
		}
		w.assertUntouched(before, "oversize")
	})
	t.Run("update/ replaced by a link to another directory", func(t *testing.T) {
		w := newWorld(t)
		w.stage(rel{})
		must(t, os.RemoveAll(filepath.Join(w.l.StateDir, "update")))
		must(t, os.Symlink(w.outside, filepath.Join(w.l.StateDir, "update")))
		must(t, os.MkdirAll(filepath.Join(w.outside, "staged"), 0o755))
		must(t, os.WriteFile(filepath.Join(w.outside, "staged", "request.json"), []byte("{}"), 0o600))
		before := w.snapshotState()
		res, err := w.applier().Apply(context.Background())
		if err != nil || res.Outcome == OutcomeCommitted {
			t.Fatalf("%+v %v", res, err)
		}
		w.assertUntouched(before, "directory link")
		if entries, _ := os.ReadDir(w.outside); len(entries) != 1 { // only "staged": nothing written outside
			t.Fatalf("something was written outside the state directory: %v", entries)
		}
	})
	t.Run("probation.json, last-update.json and health.json planted as links", func(t *testing.T) {
		w := newWorld(t)
		victimFile := filepath.Join(w.outside, "victim")
		must(t, os.WriteFile(victimFile, []byte("untouched"), 0o600))
		for _, name := range []string{probationName, lastUpdateName, healthName} {
			must(t, os.Symlink(victimFile, filepath.Join(w.l.StateDir, name)))
		}
		w.stage(rel{agent: []byte("new-hang")})
		res := w.run(w.applier())
		if res.Outcome != OutcomeRolledBack {
			t.Fatalf("%+v\n%s", res, w.logs)
		}
		if w.read(victimFile) != "untouched" {
			t.Fatal("the updater wrote through a planted link")
		}
	})
	t.Run("journal.db planted as a link", func(t *testing.T) {
		w := newWorld(t)
		victimFile := filepath.Join(w.outside, "victim")
		must(t, os.WriteFile(victimFile, []byte("untouched"), 0o600))
		must(t, os.Remove(w.journal()))
		must(t, os.Symlink(victimFile, w.journal()))
		w.stage(rel{})
		res := w.run(w.applier())
		if res.Outcome != OutcomeRolledBack || res.Reason != "snapshot_failed" {
			t.Fatalf("%+v", res)
		}
		if w.read(victimFile) != "untouched" {
			t.Fatal("the victim changed")
		}
		if w.read(w.l.AgentBin) != "old-agent" {
			t.Fatal("swapped despite the failed snapshot")
		}
	})
}

// The path unit starts the updater again for as long as the request exists. Whatever stands in its
// place, one run must clear it, inside the state directory only.
func TestWhateverStandsInPlaceOfTheRequestIsClearedByOneRun(t *testing.T) {
	fill := func(t *testing.T, dir string) {
		must(t, os.MkdirAll(filepath.Join(dir, "request.json", "deep"), 0o755))
		must(t, os.WriteFile(filepath.Join(dir, "request.json", "deep", "file"), []byte("x"), 0o600))
	}
	for name, plant := range map[string]func(t *testing.T, w *world, update string){
		"a folder that is not empty": func(t *testing.T, w *world, update string) { fill(t, filepath.Join(update, "staged")) },
		"staged is a link to another folder": func(t *testing.T, w *world, update string) {
			fill(t, w.outside)
			must(t, os.RemoveAll(filepath.Join(update, "staged")))
			must(t, os.Symlink(w.outside, filepath.Join(update, "staged")))
		},
		"update is a link to another folder": func(t *testing.T, w *world, update string) {
			fill(t, filepath.Join(w.outside, "staged"))
			must(t, os.RemoveAll(update))
			must(t, os.Symlink(w.outside, update))
		},
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			before := w.snapshotState()
			plant(t, w, filepath.Join(w.l.StateDir, "update"))
			count := func() (n int) {
				must(t, filepath.WalkDir(w.outside, func(string, os.DirEntry, error) error { n++; return nil }))
				return n
			}
			kept := count()
			if _, err := w.applier().Apply(context.Background()); err != nil {
				t.Fatal(err)
			}
			if _, err := os.Stat(filepath.Join(w.l.StateDir, requestName)); err == nil {
				t.Fatal("the request still exists: the updater would be started again and again")
			}
			w.assertUntouched(before, name)
			if got := count(); got != kept {
				t.Fatalf("something outside the state directory was changed: %d entries, before %d", got, kept)
			}
		})
	}
}

func TestAJournalOverTheLimitIsNotCopied(t *testing.T) {
	w := newWorld(t)
	w.stage(rel{})
	must(t, os.Truncate(w.journal(), 1<<30+1)) // sparse: it takes no room, a copy would
	res := w.run(w.applier())
	if res.Outcome != OutcomeRolledBack || res.Reason != "snapshot_failed" || !strings.Contains(res.Detail, "allowed") {
		t.Fatalf("%+v", res)
	}
	if w.read(w.l.AgentBin) != "old-agent" {
		t.Fatal("swapped without a copy of the journal")
	}
	for _, name := range []string{"journal.snapshot", "journal.snapshot.tmp"} {
		if _, err := os.Lstat(filepath.Join(w.l.RootDir, name)); err == nil {
			t.Fatalf("%s is left", name)
		}
	}
}

func TestARollbackThatCannotFinishKeepsItsRecordAndIsRetried(t *testing.T) {
	w := newWorld(t)
	w.stage(rel{agent: []byte("new-exit")})
	a := w.applier()
	// make the restore of the helper fail: its .prev disappears under a directory of that name
	a.Sys = &breakingSys{fakeSys: w.sys, onStart: func() {
		os.Remove(w.l.HelperBin + ".prev")
		must(t, os.Mkdir(w.l.HelperBin+".prev", 0o755))
	}}
	if _, err := a.Apply(context.Background()); err == nil || !strings.Contains(err.Error(), "incomplete") {
		t.Fatalf("want an incomplete rollback, got %v", err)
	}
	if _, err := os.Stat(filepath.Join(w.l.RootDir, "pending.json")); err != nil {
		t.Fatal("the pending record must stay so that the next run retries")
	}
}

type breakingSys struct {
	*fakeSys
	onStart func()
	once    bool
}

func (b *breakingSys) Start(unit string) error {
	err := b.fakeSys.Start(unit)
	if !b.once {
		b.once = true
		b.onStart()
	}
	return err
}

// The updater unit runs with UMask=0077. The files it leaves for the agent to read must still be
// readable by it: the first acceptance run found probation.json written 0600 root:root, so the new
// agent never saw its probation, never reported healthy, and was rolled back.
func TestFilesTheAgentMustReadStayReadableUnderTheUnitsUmask(t *testing.T) {
	old := syscall.Umask(0o077)
	defer syscall.Umask(old)
	w := newWorld(t)
	w.stage(rel{agent: []byte("new-inspect")})
	w.timeout = 100 * time.Millisecond
	if res := w.run(w.applier()); res.Outcome != OutcomeRolledBack {
		t.Fatalf("%+v", res)
	}
	if w.sys.probationMode != 0o644 {
		t.Fatalf("probation.json had mode %v while the new agent had to read it", w.sys.probationMode)
	}
	fi, err := os.Stat(filepath.Join(w.l.StateDir, lastUpdateName))
	must(t, err)
	if fi.Mode().Perm() != 0o644 {
		t.Fatalf("last-update.json has mode %v", fi.Mode().Perm())
	}
}
