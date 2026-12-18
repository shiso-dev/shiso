package taskrun

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/journal"
)

// Post sends one result body to POST /agent/v1/tasks/{id}/result (client.Client.PostResult).
type Post func(ctx context.Context, taskID string, body []byte) error

// Reporter sends journal transitions to the platform in journal order (sections 6.4 and 10.1):
// one at a time per task, the next only after a 2xx for the previous. A transition the platform
// refuses for good (404, 409, 400, 413) is abandoned, so one bad entry cannot wedge the queue;
// network errors, 429, 5xx and authentication hiccups are retried with full-jitter backoff,
// indefinitely. A revoked or wrong-host answer stops the reporting: the main loop ends the agent.
type Reporter struct {
	Journal *journal.Journal
	Post    Post
	Log     *slog.Logger
	// Tick is how often the journal is looked at without a wake-up (default 10 s).
	Tick time.Duration

	wake chan struct{}
}

func NewReporter(j *journal.Journal, post Post, log *slog.Logger) *Reporter {
	if log == nil {
		log = slog.Default()
	}
	return &Reporter{Journal: j, Post: post, Log: log, Tick: 10 * time.Second, wake: make(chan struct{}, 1)}
}

// Wake asks for a pass now.
func (r *Reporter) Wake() {
	select {
	case r.wake <- struct{}{}:
	default:
	}
}

// Body is the result document of one transition (task-result.json).
func Body(taskID string, t journal.Transition) []byte {
	doc := struct {
		TaskID     string          `json:"task_id"`
		State      string          `json:"state"`
		Output     json.RawMessage `json:"output"`
		ErrorCode  *string         `json:"error_code"`
		JournalSeq uint64          `json:"journal_seq"`
	}{TaskID: taskID, State: string(t.State), Output: t.Output, JournalSeq: t.Seq}
	if t.ErrorCode != "" {
		doc.ErrorCode = &t.ErrorCode
	}
	if t.State == journal.Succeeded && len(doc.Output) == 0 {
		doc.Output = json.RawMessage(`{}`)
	}
	b, _ := json.Marshal(doc)
	return b
}

// RejectionBody reports a refusal that has no journal entry (wrong_agent, wrong_host), as a
// best effort; the platform answers a task that is not assigned to the caller with 404.
func RejectionBody(taskID, code string) []byte {
	return Body(taskID, journal.Transition{State: journal.Rejected, Seq: 1, ErrorCode: code})
}

// Run reports until ctx ends.
func (r *Reporter) Run(ctx context.Context) {
	failures := 0
	for ctx.Err() == nil {
		wait := r.Tick
		switch err := r.Drain(ctx); {
		case errors.Is(err, errStop):
			wait = time.Hour // revoked or wrong host: nothing more is sent
		case err != nil:
			failures++
			wait = backoff(failures)
			r.Log.Warn("results not delivered; will retry", "error", err, "retry_in", wait.Round(time.Millisecond))
		default:
			failures = 0
		}
		select {
		case <-ctx.Done():
		case <-r.wake:
		case <-time.After(wait):
		}
	}
}

var errStop = errors.New("the platform refused this agent")

// Drain makes one pass over the unsettled journal entries. It returns nil when everything
// pending was delivered, errStop when the platform revoked the agent, else the transient error.
func (r *Reporter) Drain(ctx context.Context) error {
	entries, err := r.Journal.Unsettled()
	if err != nil {
		return err
	}
	for _, entry := range entries {
		for _, t := range entry.Transitions {
			if t.Acked {
				continue
			}
			if err := r.deliver(ctx, entry.TaskID, t); err != nil {
				return err
			}
		}
	}
	return nil
}

func (r *Reporter) deliver(ctx context.Context, taskID string, t journal.Transition) error {
	err := r.Post(ctx, taskID, Body(taskID, t))
	var ae *client.APIError
	switch {
	case err == nil:
		return r.Journal.Ack(taskID, t.Seq, false)
	case !errors.As(err, &ae):
		return err
	case ae.Code == "agent_revoked" || ae.Code == "wrong_host":
		return errStop
	case ae.Status == http.StatusNotFound || ae.Status == http.StatusConflict ||
		ae.Status == http.StatusBadRequest || ae.Status == http.StatusRequestEntityTooLarge:
		r.Log.Error("the platform refused this result for good; abandoned",
			"task_id", taskID, "state", t.State, "status", ae.Status, "code", ae.Code)
		return r.Journal.Ack(taskID, t.Seq, true)
	}
	return err // 401 (clock, key), 426, 429, 5xx: transient
}

func backoff(failures int) time.Duration {
	ceiling := 60 * time.Second
	if failures < 7 {
		ceiling = min(ceiling, time.Second<<(failures-1))
	}
	return time.Duration(rand.Int64N(int64(ceiling))) + 1
}
