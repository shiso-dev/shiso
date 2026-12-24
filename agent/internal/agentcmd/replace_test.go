package agentcmd

import (
	"context"
	"encoding/json"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/state"
)

// The installer throws the new key away after a refusal, and keeps it when nobody knows whether the
// platform accepted it.
func TestEnrollTellsARefusedTokenFromNoAnswer(t *testing.T) {
	b := newBox(t)
	err := Enroll(context.Background(), b.env, b.cfg, strings.ReplaceAll(token, "B", "C"))
	if Code(err) != ExitTokenRefused {
		t.Errorf("refused: %v (code %d)", err, Code(err))
	}
	silent := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(502) }))
	defer silent.Close()
	b.cfg.PlatformURL = silent.URL
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := Enroll(ctx, b.env, b.cfg, token); Code(err) != ExitFailure {
		t.Errorf("no answer: %v (code %d)", err, Code(err))
	}
}

func TestEnrollNamesThePreviousPlatformOnlyWhenThereIsOne(t *testing.T) {
	for _, previous := range []string{"", "https://old.example.com"} {
		b := newBox(t)
		b.env.PreviousURL = previous
		b.enroll()
		var body map[string]any
		if err := json.Unmarshal(b.stub.bodies[0], &body); err != nil {
			t.Fatal(err)
		}
		if got, sent := body["previous_platform_url"]; sent != (previous != "") || sent && got != previous {
			t.Errorf("previous %q: sent %v %v", previous, sent, got)
		}
		// An older platform refuses a field that it does not know.
		delete(body, "previous_platform_url")
		if got := strings.Join(slices.Sorted(maps.Keys(body)), " "); got != "agent_version machine_id protocol public_key token" {
			t.Errorf("previous %q: the fields are %s", previous, got)
		}
	}
}

// The installer stops the old agent before the new one is enrolled: what it has finished goes out then, or never.
func TestAFinishedResultIsDeliveredDuringTheStop(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.env.Clock = &fastClock{}
	b.stub.mu.Lock()
	b.stub.tasks = [][]byte{serveable(taskID, "m1", 1500)}
	b.stub.mu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	waitFor(t, func() bool { return slices.Contains(b.stub.posted(), taskID+"/started") })
	cancel()
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if got := b.stub.posted(); !slices.Contains(got, taskID+"/succeeded") {
		t.Errorf("delivered: %v", got)
	}
}

// The installer starts `enroll` inside a folder whose parent only root can enter.
func TestEnrollInTheFolderItIsStartedIn(t *testing.T) {
	b := newBox(t)
	dir := t.TempDir()
	t.Chdir(dir)
	b.cfg.StateDir, b.cfg.KeyPath = ".", "agent.key"
	b.enroll()
	if _, err := state.LoadEnrolment(dir); err != nil {
		t.Error(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "agent.key")); err != nil {
		t.Error(err)
	}
}
