package taskrun

import (
	"context"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/journal"
)

// platform is a stand-in for POST /result: it records what it accepted, and can be switched down.
type platform struct {
	mu     sync.Mutex
	down   bool
	answer map[string]*client.APIError // "<task>/<state>" -> error to answer once
	got    []string                    // "<task>/<state>/<seq>" in arrival order
}

func (p *platform) post(_ context.Context, taskID string, body []byte) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.down {
		return &client.APIError{Status: 503, Code: "internal_error"}
	}
	var doc struct {
		State      string          `json:"state"`
		Output     json.RawMessage `json:"output"`
		ErrorCode  *string         `json:"error_code"`
		JournalSeq uint64          `json:"journal_seq"`
	}
	if err := json.Unmarshal(body, &doc); err != nil {
		panic(err)
	}
	key := taskID + "/" + doc.State
	if e, ok := p.answer[key]; ok {
		delete(p.answer, key)
		return e
	}
	p.got = append(p.got, key)
	return nil
}

func (p *platform) received() []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]string(nil), p.got...)
}

func TestReporterSendsEveryStateInJournalOrderAndAcknowledgesIt(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3})
	r.settled(1)
	p := &platform{}
	rep := NewReporter(r.j, p.post, nil)
	if err := rep.Drain(t.Context()); err != nil {
		t.Fatal(err)
	}
	if got := p.received(); len(got) != 3 || got[0] != uid(1)+"/accepted" || got[1] != uid(1)+"/started" || got[2] != uid(1)+"/succeeded" {
		t.Fatalf("%v", got)
	}
	if open, _ := r.j.Unsettled(); len(open) != 0 {
		t.Fatalf("everything acknowledged: %+v", open)
	}
	if err := rep.Drain(t.Context()); err != nil || len(p.received()) != 3 {
		t.Fatalf("nothing is sent twice: %v %v", err, p.received())
	}
}

// Acceptance 6 (agent half): the platform is down; the journal keeps everything; reporting resumes.
func TestPlatformDownTheTaskStillRunsAndReportingResumesInOrder(t *testing.T) {
	r := newRig(t)
	p := &platform{down: true}
	rep := NewReporter(r.j, p.post, nil)
	r.handle(opts{n: 1, gen: 3})
	r.handle(opts{n: 2, gen: 3, resource: "host:2"})
	r.settled(1)
	r.settled(2)
	for range 3 {
		if err := rep.Drain(t.Context()); err == nil {
			t.Fatal("a down platform is an error to retry")
		}
	}
	open, _ := r.j.Unsettled()
	if len(open) != 2 || len(r.e.Unfinished()) != 2 {
		t.Fatalf("both tasks stay unfinished: %d", len(open))
	}
	if r.marker("m1") != uid(1) || r.marker("m2") != uid(2) {
		t.Fatal("the effects ran although nothing could be reported")
	}
	// the agent restarts in the dark, then the platform returns
	r.build()
	if err := r.e.Recover(); err != nil {
		t.Fatal(err)
	}
	p.mu.Lock()
	p.down = false
	p.mu.Unlock()
	if err := NewReporter(r.j, p.post, nil).Drain(t.Context()); err != nil {
		t.Fatal(err)
	}
	got := p.received()
	if len(got) != 6 {
		t.Fatalf("all six states arrive: %v", got)
	}
	for _, id := range []int{1, 2} {
		var order []string
		for _, g := range got {
			if len(g) > 36 && g[:36] == uid(id) {
				order = append(order, g[37:])
			}
		}
		if len(order) != 3 || order[0] != "accepted" || order[1] != "started" || order[2] != "succeeded" {
			t.Fatalf("task %d arrived out of order: %v", id, order)
		}
	}
	if open, _ := r.j.Unsettled(); len(open) != 0 {
		t.Fatalf("%+v", open)
	}
}

func TestReporterAbandonsWhatThePlatformRefusesForGoodAndKeepsGoing(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3})
	r.settled(1)
	p := &platform{answer: map[string]*client.APIError{
		uid(1) + "/accepted": {Status: http.StatusNotFound, Code: "task_not_found"},
		uid(1) + "/started":  {Status: http.StatusConflict, Code: "invalid_transition"},
	}}
	if err := NewReporter(r.j, p.post, nil).Drain(t.Context()); err != nil {
		t.Fatal(err)
	}
	e, _ := r.j.Get(uid(1))
	if !e.Transitions[0].Abandoned || !e.Transitions[1].Abandoned || e.Transitions[2].Abandoned || !e.Settled() {
		t.Fatalf("%+v", e.Transitions)
	}
	if got := p.received(); len(got) != 1 || got[0] != uid(1)+"/succeeded" {
		t.Fatalf("%v", got)
	}
}

func TestReporterStopsWhenRevokedAndRetriesTransientErrors(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3})
	r.settled(1)
	p := &platform{answer: map[string]*client.APIError{uid(1) + "/accepted": {Status: 401, Code: "agent_revoked"}}}
	rep := NewReporter(r.j, p.post, nil)
	if err := rep.Drain(t.Context()); err != errStop {
		t.Fatalf("revoked must stop the reporting, got %v", err)
	}
	if e, _ := r.j.Get(uid(1)); e.Transitions[0].Acked {
		t.Fatal("a refused post is not an acknowledgement")
	}
	p.answer = map[string]*client.APIError{uid(1) + "/accepted": {Status: 429, Code: "rate_limited"}}
	if err := rep.Drain(t.Context()); err == nil || err == errStop {
		t.Fatalf("429 is retried: %v", err)
	}
	if err := rep.Drain(t.Context()); err != nil || len(p.received()) != 3 {
		t.Fatalf("the retry delivers: %v %v", err, p.received())
	}
}

func TestReporterRunDeliversOnWake(t *testing.T) {
	r := newRig(t)
	p := &platform{}
	rep := NewReporter(r.j, p.post, nil)
	r.build(func(c *Config) { c.Wake = rep.Wake })
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan struct{})
	go func() { rep.Run(ctx); close(done) }()
	r.handle(opts{n: 1, gen: 3})
	deadline := time.Now().Add(5 * time.Second)
	for len(p.received()) < 3 {
		if time.Now().After(deadline) {
			t.Fatalf("not delivered: %v", p.received())
		}
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	<-done
}

func TestResultBodiesMatchTheSchemaShape(t *testing.T) {
	now := time.Now()
	for _, tr := range []journal.Transition{
		{State: journal.Accepted, Seq: 1, At: now},
		{State: journal.Started, Seq: 2, At: now},
		{State: journal.Succeeded, Seq: 3, At: now}, // no stored output: still an object
		{State: journal.Succeeded, Seq: 3, At: now, Output: json.RawMessage(`{"a":1}`)},
		{State: journal.Failed, Seq: 4, At: now, ErrorCode: "interrupted", Output: json.RawMessage(`{"message":"x"}`)},
		{State: journal.Rejected, Seq: 5, At: now, ErrorCode: "stale_fence"},
	} {
		b := Body(uid(1), tr)
		doc, err := canonicaljson.Parse(b)
		if err != nil {
			t.Fatalf("%s: %v", b, err)
		}
		m := doc.(map[string]any)
		switch tr.State {
		case journal.Accepted, journal.Started:
			if m["output"] != nil || m["error_code"] != nil {
				t.Errorf("%s", b)
			}
		case journal.Succeeded:
			if _, ok := m["output"].(map[string]any); !ok || m["error_code"] != nil {
				t.Errorf("%s", b)
			}
		case journal.Rejected:
			if m["output"] != nil || m["error_code"] == nil {
				t.Errorf("%s", b)
			}
		case journal.Failed:
			if m["error_code"] == nil {
				t.Errorf("%s", b)
			}
		}
	}
}

// The Go envelope validation agrees with every envelope vector of the contract.
func TestEnvelopeVectors(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "docs", "protocol", "vectors", "envelopes.json"))
	if err != nil {
		t.Fatal(err)
	}
	var file struct {
		Cases []struct {
			ID            string          `json:"id"`
			Schema        string          `json:"schema"`
			Document      json.RawMessage `json:"document"`
			SchemaError   json.RawMessage `json:"schema_error"`
			SemanticError string          `json:"semantic_error"`
			ReceiverAgent string          `json:"receiver_agent_id"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(raw, &file); err != nil {
		t.Fatal(err)
	}
	checked := 0
	for _, c := range file.Cases {
		if c.Schema != "task-envelope.json" {
			continue
		}
		checked++
		t.Run(c.ID, func(t *testing.T) {
			env, err := ParseEnvelope(c.Document)
			invalid := string(c.SchemaError) != "null" || c.SemanticError == "non_integer_number"
			if invalid {
				if err == nil {
					t.Fatalf("must be refused (%s %s)", c.SchemaError, c.SemanticError)
				}
				return
			}
			if err != nil {
				t.Fatalf("must be accepted: %v", err)
			}
			switch c.SemanticError {
			case "wrong_agent":
				if env.AgentID == c.ReceiverAgent {
					t.Fatal("the vector is addressed to another agent")
				}
			case "args_hash_mismatch":
				if sum, _ := canonicaljson.ArgsSHA256(env.Args); sum == env.ArgsSHA256 {
					t.Fatal("hash matches")
				}
			case "":
				if sum, _ := canonicaljson.ArgsSHA256(env.Args); sum != env.ArgsSHA256 {
					t.Fatalf("a valid vector has the hash of its args: %s", sum)
				}
			}
		})
	}
	if checked != 18 {
		t.Fatalf("expected the 18 task-envelope vectors, ran %d", checked)
	}
}
