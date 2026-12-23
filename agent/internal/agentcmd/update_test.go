package agentcmd

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/journal"
	"github.com/shiso-dev/shiso/agent/internal/update"
)

func (b *box) startRun(t *testing.T) (stop func() error) {
	t.Helper()
	b.env.Clock = &fastClock{}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	return func() error { cancel(); return <-done }
}

func (b *box) probation(version, tok string) {
	b.t.Helper()
	raw, _ := json.Marshal(update.Probation{Version: version, Token: tok})
	if err := os.MkdirAll(filepath.Join(b.cfg.StateDir, "update"), 0o700); err != nil {
		b.t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(b.cfg.StateDir, "update", "probation.json"), raw, 0o644); err != nil {
		b.t.Fatal(err)
	}
}

func (b *box) health() (update.Probation, bool) {
	raw, err := os.ReadFile(filepath.Join(b.cfg.StateDir, "update", "health.json"))
	var p update.Probation
	return p, err == nil && json.Unmarshal(raw, &p) == nil
}

func TestAnAgentInProbationHeartbeatsAnswersTheUpdaterAndTakesNoWork(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.probation("0.1.0", "token-1")
	// An accepted task found in the journal at start-up must not be re-run either.
	j, err := journal.Open(filepath.Join(b.cfg.StateDir, JournalFile))
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := j.Accept(journal.New{TaskID: "44444444-4444-4444-8444-444444444444", Type: "noop.marker", Resource: "host:1",
		ArgsSHA256: "x", Generation: 1, Mutation: true, ExpiresAt: time.Now().Add(time.Hour),
		Envelope: serveable("44444444-4444-4444-8444-444444444444", "left-over", 0)}); err != nil {
		t.Fatal(err)
	}
	j.Close()
	b.stub.mu.Lock()
	b.stub.tasks = [][]byte{serveable(taskID, "m1", 0)}
	b.stub.mu.Unlock()
	stop := b.startRun(t)
	waitFor(t, func() bool { _, ok := b.health(); return ok })
	if h, _ := b.health(); h.Token != "token-1" || h.Version != "0.1.0" {
		t.Fatalf("%+v", h)
	}
	time.Sleep(300 * time.Millisecond) // the fast clock polls every few ms if it is allowed to
	if n := b.stub.count("/agent/v1/tasks/next"); n != 0 {
		t.Fatalf("an agent in probation asked for work %d times", n)
	}
	for _, name := range []string{"m1", "left-over"} {
		if _, err := os.Stat(filepath.Join(b.cfg.StateDir, "markers", name)); err == nil {
			t.Fatalf("task %s ran during probation", name)
		}
	}

	// The updater commits: it removes the probation file. Now the agent works.
	if err := os.Remove(filepath.Join(b.cfg.StateDir, "update", "probation.json")); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool {
		_, e1 := os.Stat(filepath.Join(b.cfg.StateDir, "markers", "m1"))
		_, e2 := os.Stat(filepath.Join(b.cfg.StateDir, "markers", "left-over"))
		return e1 == nil && e2 == nil
	})
	if err := stop(); err != nil {
		t.Fatal(err)
	}
}

func TestOnlyTheProbationOfThisVersionCounts(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.probation("9.9.9", "someone-elses") // the old agent, started again by a rollback
	b.stub.mu.Lock()
	b.stub.tasks = [][]byte{serveable(taskID, "m1", 0)}
	b.stub.mu.Unlock()
	stop := b.startRun(t)
	waitFor(t, func() bool { _, err := os.Stat(filepath.Join(b.cfg.StateDir, "markers", "m1")); return err == nil })
	if _, ok := b.health(); ok {
		t.Fatal("an agent that is not in probation must not write a health file")
	}
	if err := stop(); err != nil {
		t.Fatal(err)
	}
}

func TestAHookCanKeepTheAgentFromReportingHealthy(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.probation("0.1.0", "token-1")
	b.env.Hook = func(point string) error {
		if point == "health" {
			return fmt.Errorf("never healthy")
		}
		return nil
	}
	stop := b.startRun(t)
	waitFor(t, func() bool { return b.stub.count("/agent/v1/heartbeat") >= 1 })
	time.Sleep(100 * time.Millisecond)
	if _, ok := b.health(); ok {
		t.Fatal("health was written")
	}
	_ = stop()
}

func TestAHookCanMakeRunFailAtStart(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.env.Hook = func(point string) error {
		if point == "start" {
			return fmt.Errorf("broken on purpose")
		}
		return nil
	}
	if err := Run(context.Background(), b.env, b.cfg); err == nil || b.stub.count("/agent/v1/heartbeat") != 0 {
		t.Fatalf("%v", err)
	}
}

// --- checking for releases ----------------------------------------------------------------------

func releaseFiles(t *testing.T, priv ed25519.PrivateKey, version string) map[string][]byte {
	t.Helper()
	agent, helper := []byte("agent-"+version), []byte("helper-"+version)
	entry := func(b []byte) string {
		s := sha256.Sum256(b)
		return fmt.Sprintf(`{"sha256": "%x", "size": %d}`, s, len(b))
	}
	manifest := []byte(fmt.Sprintf("{\n  \"version\": %q,\n  \"os\": \"linux\",\n  \"arch\": \"amd64\",\n  \"files\": {\n    \"shiso-agent-linux-amd64\": %s,\n    \"shiso-agent-helper-linux-amd64\": %s\n  }\n}\n",
		version, entry(agent), entry(helper)))
	return map[string][]byte{
		"manifest.json": manifest, "manifest.json.sig": []byte(base64.StdEncoding.EncodeToString(ed25519.Sign(priv, manifest))),
		"shiso-agent-linux-amd64": agent, "shiso-agent-helper-linux-amd64": helper,
	}
}

func TestAnAgentStagesANewerSignedReleaseAtStartAndOnlyWithAKey(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	staged := func(b *box) string { return filepath.Join(b.cfg.StateDir, "update", "staged", "request.json") }

	b := newBox(t)
	b.enroll()
	b.stub.mu.Lock()
	b.stub.dist = releaseFiles(t, priv, "0.2.0")
	b.stub.mu.Unlock()
	b.cfg.AutoUpdate = true
	b.env.ReleaseKey = pub
	stop := b.startRun(t)
	waitFor(t, func() bool { _, err := os.Stat(staged(b)); return err == nil })
	for name, want := range b.stub.dist {
		got, err := os.ReadFile(filepath.Join(b.cfg.StateDir, "update", "staged", name))
		if err != nil || !bytes.Equal(got, want) {
			t.Fatalf("%s: %v", name, err)
		}
	}
	if err := stop(); err != nil {
		t.Fatal(err)
	}

	for name, tweak := range map[string]func(*box){
		"no release key compiled in": func(b *box) { b.env.ReleaseKey = nil },
		"auto_update = off":          func(b *box) { b.cfg.AutoUpdate = false },
	} {
		t.Run(name, func(t *testing.T) {
			b := newBox(t)
			b.enroll()
			b.stub.mu.Lock()
			b.stub.dist = releaseFiles(t, priv, "0.2.0")
			b.stub.mu.Unlock()
			b.cfg.AutoUpdate = true
			b.env.ReleaseKey = pub
			tweak(b)
			stop := b.startRun(t)
			waitFor(t, func() bool { return b.stub.count("/agent/v1/heartbeat") >= 1 })
			time.Sleep(200 * time.Millisecond)
			if err := stop(); err != nil {
				t.Fatal(err)
			}
			b.stub.mu.Lock()
			paths := append([]string(nil), b.stub.paths...)
			b.stub.mu.Unlock()
			for _, p := range paths {
				if strings.HasPrefix(p, "/agent/v1/dist/") {
					t.Fatalf("a request for %s: this agent must not check for updates", p)
				}
			}
			if _, err := os.Stat(staged(b)); err == nil {
				t.Fatal("staged a release")
			}
		})
	}
}

func TestTheStagerWaitsWhileATaskIsAcceptedOrStarted(t *testing.T) {
	pub, _, _ := ed25519.GenerateKey(rand.Reader)
	b := newBox(t)
	b.cfg.AutoUpdate = true
	b.env.ReleaseKey = pub
	if err := os.MkdirAll(b.cfg.StateDir, 0o700); err != nil {
		t.Fatal(err)
	}
	j, err := journal.Open(filepath.Join(b.cfg.StateDir, JournalFile))
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	busy := b.env.updates(b.cfg).stager(b.cfg, j).Busy
	if busy() {
		t.Fatal("an empty journal is not busy")
	}
	task := journal.New{TaskID: "t1", Type: "noop.marker", Resource: "host:1", ArgsSHA256: "h", Generation: 1, Mutation: true,
		ExpiresAt: time.Now().Add(time.Hour), Envelope: []byte(`{}`)}
	j.Accept(task)
	if !busy() {
		t.Fatal("an accepted task is work in flight")
	}
	j.Start("t1", time.Now())
	if !busy() {
		t.Fatal("a started task is work in flight")
	}
	j.Finish("t1", journal.Succeeded, []byte(`{}`), "")
	if busy() { // finished, even if not yet acknowledged by the platform
		t.Fatal("a finished task is not in flight")
	}
}

func TestJournalDumpListsEveryTaskAndTransition(t *testing.T) {
	b := newBox(t)
	path := filepath.Join(b.cfg.StateDir, JournalFile)
	if err := os.MkdirAll(b.cfg.StateDir, 0o700); err != nil {
		t.Fatal(err)
	}
	j, err := journal.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	j.Accept(journal.New{TaskID: "t1", Type: "noop.marker", Resource: "host:1", ArgsSHA256: "h", Generation: 3, Mutation: true, ExpiresAt: time.Now().Add(time.Hour), Envelope: []byte(`{}`)})
	j.Start("t1", time.Now())
	j.Finish("t1", journal.Succeeded, []byte(`{}`), "")
	j.Close()
	var out bytes.Buffer
	if err := JournalDump(path, &out); err != nil {
		t.Fatal(err)
	}
	want := "journal schema 1, 1 tasks\nt1 noop.marker host:1 gen=3 accepted#1,started#2,succeeded#3\n"
	if out.String() != want {
		t.Fatalf("got %q want %q", out.String(), want)
	}
}

func TestApplyUpdateRefusesToRunWithoutRoot(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("running as root")
	}
	b := newBox(t)
	err := ApplyUpdate(context.Background(), b.env, b.cfg, time.Second)
	if Code(err) != ExitUsage || !strings.Contains(err.Error(), "must run as root") {
		t.Fatalf("%v", err)
	}
}
