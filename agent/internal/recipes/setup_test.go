package recipes

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
)

// restarting is a helper that a setup restarts: for a while after the start nobody can read the journal.
type restarting struct {
	*jobHost
	away int // reads that fail
}

func (h *restarting) JournalRead(ctx context.Context, unit, cursor string, since, until int64, limit int) ([]byte, bool, error) {
	if h.starts > 0 && h.away > 0 {
		h.away--
		return nil, false, errors.New("connection refused")
	}
	return h.jobHost.JournalRead(ctx, unit, cursor, since, until, limit)
}

func ready(t *testing.T, away int) *restarting {
	h := newJobHost(t)
	h.lines = func(id string) []string {
		return []string{`{"v":1,"event":"started","id":"` + id + `"}`, `{"v":1,"event":"part","n":1,"key":"result","value":"ready"}`,
			`{"v":1,"event":"part","n":2,"key":"text","value":"SHISO may"}`, `{"v":1,"event":"part","n":3,"key":"others","value":"2"}`, `{"v":1,"event":"done","parts":3}`}
	}
	return &restarting{h, away}
}

func TestASetupIsAnsweredAfterTheHelperWasAway(t *testing.T) {
	h := ready(t, 5)
	got, err := AskSetup(context.Background(), h, deployUnit, h.folder, setup.Request{Environment: 41}, 10*time.Second, time.Millisecond)
	if err != nil || got["result"] != "ready" || got["others"] != int64(2) || h.away != 0 {
		t.Fatalf("%v %v, still away for %d", got, err, h.away)
	}
	h.empty(t)
}

func TestAHelperThatStaysAwayEndsTheTask(t *testing.T) {
	h := ready(t, 1<<30)
	began := time.Now()
	got, err := askJob(context.Background(), h, deployUnit, h.folder, question{patience: 50 * time.Millisecond, mode: 0o600, read: setupOutput,
		text: func(id string) string { return setup.Request{ID: id}.Text() }}, 10*time.Second, time.Millisecond)
	if err == nil || time.Since(began) > 5*time.Second {
		t.Fatalf("%v %v after %s", got, err, time.Since(began))
	}
	h.empty(t)
}
