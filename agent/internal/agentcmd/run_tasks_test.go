package agentcmd

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/journal"
	"github.com/shiso-dev/shiso/agent/internal/taskrun"
)

const taskID = "22222222-2222-4222-8222-222222222222"

// serveable is a noop.marker envelope for the test agent, valid for a day on the fast clock.
func serveable(id, name string, sleepMS int64) []byte {
	args := map[string]any{"name": name, "sleep_ms": sleepMS}
	sum, _ := canonicaljson.ArgsSHA256(args)
	now := time.Now().UTC()
	doc := map[string]any{
		"task_id": id, "agent_id": agentID, "protocol": int64(1), "type": "noop.marker", "type_version": int64(1),
		"operation_id": "33333333-3333-4333-8333-333333333333", "step_id": "step-1", "args": args,
		"args_sha256": sum, "resource": "host:1", "fencing_generation": int64(1), "authority_ref": "approval:1",
		"issued_at": now.Add(-time.Minute).Format("2006-01-02T15:04:05Z"), "expires_at": now.Add(20 * time.Hour).Format("2006-01-02T15:04:05Z"),
	}
	b, err := canonicaljson.Marshal(doc)
	if err != nil {
		panic(err)
	}
	return b
}

func (s *stub) posted() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return append([]string(nil), s.results...)
}

func TestRunExecutesAServedTaskAndReportsEveryStateInOrder(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.env.Clock = &fastClock{}
	b.stub.mu.Lock()
	b.stub.tasks = [][]byte{serveable(taskID, "m1", 0)}
	b.stub.mu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	want := []string{taskID + "/accepted", taskID + "/started", taskID + "/succeeded"}
	waitFor(t, func() bool { return strings.Join(b.stub.posted(), ",") == strings.Join(want, ",") })
	cancel()
	if err := <-done; err != nil {
		t.Fatalf("run ended with %v", err)
	}
	marker, err := os.ReadFile(filepath.Join(b.cfg.StateDir, "markers", "m1"))
	if err != nil || strings.TrimSpace(string(marker)) != taskID {
		t.Fatalf("marker %q, %v", marker, err)
	}
	j, err := journal.Open(filepath.Join(b.cfg.StateDir, JournalFile))
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	if open, _ := j.Unsettled(); len(open) != 0 {
		t.Fatalf("everything was acknowledged, so nothing is unsettled: %+v", open)
	}
}

func TestRunEndsWithTheWrongHostCodeWhenTheMachineIDChangesBeforeATask(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.env.Clock = &fastClock{}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	waitFor(t, func() bool { return b.stub.count("/agent/v1/tasks/next") >= 1 })

	b.setMachineID(otherID) // the state directory now sits on another host
	b.stub.mu.Lock()
	b.stub.tasks = [][]byte{serveable(taskID, "m1", 0)}
	b.stub.mu.Unlock()
	err := <-done
	if Code(err) != ExitWrongHost || !errors.Is(err, taskrun.ErrWrongHost) {
		t.Fatalf("got %v (code %d), want exit code %d", err, Code(err), ExitWrongHost)
	}
	if _, statErr := os.Stat(filepath.Join(b.cfg.StateDir, "markers", "m1")); statErr == nil {
		t.Fatal("the task ran on the wrong host")
	}
	j, err := journal.Open(filepath.Join(b.cfg.StateDir, JournalFile))
	if err != nil {
		t.Fatal(err)
	}
	defer j.Close()
	if _, err := j.Get(taskID); !errors.Is(err, journal.ErrNotFound) {
		t.Fatalf("the journal must stay untouched: %v", err)
	}
	if !strings.Contains(b.logs.String(), "wrong_host") {
		t.Fatalf("the log must say why:\n%s", b.logs.String())
	}
	for _, r := range b.stub.posted() {
		if strings.HasSuffix(r, "/succeeded") {
			t.Fatalf("reported success from the wrong host: %v", b.stub.posted())
		}
	}
}
