package taskrun

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/journal"
)

func TestATaskRunsAndIsJournalledStepByStep(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3})
	e := r.settled(1)
	want(t, r.states(1), "accepted", "started", "succeeded")
	if string(e.Transitions[2].Output) != `{"marker":"m1","sleep_ms":0}` {
		t.Fatalf("output %s", e.Transitions[2].Output)
	}
	if r.marker("m1") != uid(1) || r.runs("m1") != 1 {
		t.Fatalf("marker %q, runs %d", r.marker("m1"), r.runs("m1"))
	}
	if g, _ := r.j.MaxGeneration("host:1"); g != 3 {
		t.Fatalf("generation %d", g)
	}
	seqs := []uint64{e.Transitions[0].Seq, e.Transitions[1].Seq, e.Transitions[2].Seq}
	if !(seqs[0] < seqs[1] && seqs[1] < seqs[2]) {
		t.Fatalf("journal_seq must rise: %v", seqs)
	}
}

// Acceptance 1: a replayed task has no second effect.
func TestReplayedTaskHasNoSecondEffect(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3})
	r.settled(1)
	before := len(r.states(1))
	for range 3 {
		r.handle(opts{n: 1, gen: 3}) // the platform offers it again
	}
	time.Sleep(100 * time.Millisecond)
	r.e.Wait(2 * time.Second)
	if r.runs("m1") != 1 {
		t.Fatalf("the effect began %d times", r.runs("m1"))
	}
	if len(r.states(1)) != before {
		t.Fatalf("a replay wrote to the journal: %v", r.states(1))
	}
}

func TestSameTaskIDWithDifferentArgsIsRejectedAndTheOriginalIsUntouched(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3})
	r.settled(1)
	r.handle(opts{n: 1, gen: 3, args: map[string]any{"name": "other"}}) // same task_id, other args and hash
	time.Sleep(100 * time.Millisecond)
	want(t, r.states(1), "accepted", "started", "succeeded")
	if r.runs("other") != 0 || r.runs("m1") != 1 {
		t.Fatal("the conflicting task must not run")
	}
	e, _ := r.j.Get(uid(1))
	if e.ArgsSHA256 == "" {
		t.Fatal("original entry lost")
	}
}

// Acceptance 2 (host half): a lower generation is rejected, an equal one runs, a higher one raises the maximum.
func TestStaleGenerationIsRejectedOnTheHost(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 5})
	r.settled(1)
	r.handle(opts{n: 2, gen: 4})
	r.settled(2)
	want(t, r.states(2), "rejected/stale_fence")
	if r.runs("m2") != 0 {
		t.Fatal("a stale task must not run")
	}
	r.handle(opts{n: 3, gen: 5}) // equal: several steps of one operation share a lease
	r.settled(3)
	want(t, r.states(3), "accepted", "started", "succeeded")
	r.handle(opts{n: 4, gen: 7})
	r.settled(4)
	if g, _ := r.j.MaxGeneration("host:1"); g != 7 {
		t.Fatalf("maximum %d", g)
	}
	r.handle(opts{n: 5, gen: 6})
	r.settled(5)
	want(t, r.states(5), "rejected/stale_fence")
}

func TestAMutationWithGenerationZeroIsRejectedAndAnObservationIsNot(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 0})
	r.settled(1)
	want(t, r.states(1), "rejected/invalid_fence")
	r.handle(opts{n: 2, typ: "host.facts", args: map[string]any{}, gen: 0})
	r.settled(2)
	want(t, r.states(2), "accepted", "started", "succeeded")
	if g, _ := r.j.MaxGeneration("host:1"); g != 0 {
		t.Fatalf("an observation does not touch the maximum: %d", g)
	}
	// the envelope cannot turn a mutation into an observation: only the registry decides
	r.handle(opts{n: 3, typ: "noop.marker", gen: 0})
	r.settled(3)
	want(t, r.states(3), "rejected/invalid_fence")
}

// Acceptance 3: a task for another agent is refused and never journalled.
func TestATaskForAnotherAgentIsRefusedBeforeJournalling(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3, agent: agentB})
	if _, err := r.j.Get(uid(1)); !errors.Is(err, journal.ErrNotFound) {
		t.Fatalf("a foreign task must not be journalled: %v", err)
	}
	if open, _ := r.j.Unsettled(); len(open) != 0 {
		t.Fatalf("%+v", open)
	}
	if len(r.refused) != 1 || r.refused[0] != [2]string{uid(1), "wrong_agent"} {
		t.Fatalf("best-effort wrong_agent report: %v", r.refused)
	}
	if r.runs("m1") != 0 {
		t.Fatal("it ran")
	}
	if g, _ := r.j.MaxGeneration("host:1"); g != 0 {
		t.Fatal("it touched the fence")
	}
	// even when the rest of the envelope is garbage, a readable foreign agent_id wins
	r.handle(opts{n: 2, agent: agentB, mutate: func(d map[string]any) { delete(d, "step_id") }})
	if _, err := r.j.Get(uid(2)); !errors.Is(err, journal.ErrNotFound) {
		t.Fatalf("a foreign, malformed task must not be journalled: %v", err)
	}
}

// Acceptance 4: malformed envelopes are rejected with the schema code.
func TestMalformedEnvelopesAreRejectedWithSchemaInvalid(t *testing.T) {
	cases := map[string]opts{
		"missing step_id":         {mutate: func(d map[string]any) { delete(d, "step_id") }},
		"extra field":             {mutate: func(d map[string]any) { d["extra"] = int64(1) }},
		"uppercase hash":          {mutate: func(d map[string]any) { d["args_sha256"] = strings.ToUpper(d["args_sha256"].(string)) }},
		"bad resource":            {mutate: func(d map[string]any) { d["resource"] = "Host/1" }},
		"negative generation":     {mutate: func(d map[string]any) { d["fencing_generation"] = int64(-1) }},
		"bad timestamp":           {mutate: func(d map[string]any) { d["issued_at"] = "2026-10-21 12:00:00" }},
		"expires before issue":    {mutate: func(d map[string]any) { d["expires_at"] = "2026-10-21T11:00:00Z" }},
		"lifetime over 24 h":      {mutate: func(d map[string]any) { d["expires_at"] = "2026-10-23T12:00:00Z" }},
		"args not an object":      {mutate: func(d map[string]any) { d["args"] = "x" }},
		"float generation":        {rawReplace: [2]string{`"fencing_generation":3`, `"fencing_generation":3.0`}},
		"float in args":           {rawReplace: [2]string{`"name":"m`, `"x":1.5,"name":"m`}},
		"integral float protocol": {rawReplace: [2]string{`"protocol":1`, `"protocol":1.0`}},
		"duplicate key":           {rawReplace: [2]string{`"protocol":1`, `"protocol":1,"protocol":1`}},
		"string too long":         {mutate: func(d map[string]any) { d["args"] = map[string]any{"name": "m", "x": strings.Repeat("a", 4097)} }},
	}
	n := 0
	for name, o := range cases {
		n++
		o.n, o.gen = n, 3
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			r.handle(o)
			r.settled(n)
			want(t, r.states(n), "rejected/schema_invalid")
			if r.runs(fmt.Sprintf("m%d", n)) != 0 {
				t.Fatal("ran")
			}
		})
	}
	t.Run("not JSON: nothing to name, nothing journalled", func(t *testing.T) {
		r := newRig(t)
		if err := r.e.Handle(t.Context(), []byte("not json")); err != nil {
			t.Fatal(err)
		}
		if open, _ := r.j.Unsettled(); len(open) != 0 {
			t.Fatal("journalled")
		}
	})
}

func TestSemanticRefusals(t *testing.T) {
	cases := map[string]struct {
		o    opts
		code string
	}{
		"unknown type":            {opts{typ: "no.such_type", gen: 3, args: map[string]any{}}, "unsupported_type"},
		"unknown type version":    {opts{gen: 3, mutate: func(d map[string]any) { d["type_version"] = int64(2) }}, "unsupported_type_version"},
		"protocol out of range":   {opts{gen: 3, mutate: func(d map[string]any) { d["protocol"] = int64(2) }}, "unsupported_protocol"},
		"args invalid":            {opts{gen: 3, args: map[string]any{"name": "../etc/passwd"}}, "args_invalid"},
		"args unknown member":     {opts{gen: 3, args: map[string]any{"name": "ok", "path": "/x"}}, "args_invalid"},
		"sleep out of range":      {opts{gen: 3, args: map[string]any{"name": "ok", "sleep_ms": int64(9999999)}}, "args_invalid"},
		"hash mismatch":           {opts{gen: 3, mutate: func(d map[string]any) { d["args_sha256"] = strings.Repeat("0", 64) }}, "args_hash_mismatch"},
		"expired":                 {opts{gen: 3, ttl: time.Minute}, "expired"},
		"facts takes no argument": {opts{typ: "host.facts", args: map[string]any{"x": int64(1)}}, "args_invalid"},
	}
	n := 100
	for name, c := range cases {
		n++
		c.o.n = n
		t.Run(name, func(t *testing.T) {
			r := newRig(t)
			if c.code == "expired" {
				r.now = epoch.Add(2 * time.Minute)
			}
			r.handle(c.o)
			r.settled(c.o.n)
			want(t, r.states(c.o.n), "rejected/"+c.code)
		})
	}
}

// Carry-forward from A4: the machine ID is read again before every task.
func TestMachineIDChangeBeforeATaskIsRefusedAndTheAgentStops(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3})
	r.settled(1)
	r.setMachine("ffffffffffffffffffffffffffffffff")
	err := r.e.Handle(t.Context(), opts{n: 2, gen: 4}.envelope())
	if !errors.Is(err, ErrWrongHost) {
		t.Fatalf("want ErrWrongHost, got %v", err)
	}
	if _, err := r.j.Get(uid(2)); !errors.Is(err, journal.ErrNotFound) {
		t.Fatal("the journal must stay untouched on a wrong host")
	}
	if r.runs("m2") != 0 {
		t.Fatal("ran on the wrong host")
	}
	if g, _ := r.j.MaxGeneration("host:1"); g != 3 {
		t.Fatalf("fence touched: %d", g)
	}
	if len(r.refused) != 1 || r.refused[0][1] != "wrong_host" {
		t.Fatalf("best-effort report: %v", r.refused)
	}
	// a machine ID that changes while the task waits for its lock is caught before it starts
	r2 := newRig(t)
	unlock, err := r2.e.Locks.Lock(t.Context(), "host:1", time.Second)
	if err != nil {
		t.Fatal(err)
	}
	r2.handle(opts{n: 3, gen: 3})
	r2.setMachine("ffffffffffffffffffffffffffffffff")
	unlock()
	r2.e.Wait(5 * time.Second)
	want(t, r2.states(3), "accepted")
	if r2.runs("m3") != 0 || len(r2.fatal) != 1 || !errors.Is(r2.fatal[0], ErrWrongHost) {
		t.Fatalf("runs %d fatal %v", r2.runs("m3"), r2.fatal)
	}
}

func TestConcurrentTasksOnOneResourceAreSerialised(t *testing.T) {
	r := newRig(t)
	sleep := func(name string) map[string]any { return map[string]any{"name": name, "sleep_ms": int64(300)} }
	r.handle(opts{n: 1, gen: 3, args: sleep("one")})
	r.handle(opts{n: 2, gen: 3, args: sleep("two")})
	r.handle(opts{n: 3, gen: 3, args: sleep("three")})
	first, second, third := r.settled(1), r.settled(2), r.settled(3)
	type span struct{ start, end time.Time }
	spans := []span{}
	for _, e := range []journal.Entry{first, second, third} {
		spans = append(spans, span{e.Transitions[1].At, e.Transitions[2].At})
	}
	for i := range spans {
		for j := i + 1; j < len(spans); j++ {
			if spans[i].start.Before(spans[j].end) && spans[j].start.Before(spans[i].end) {
				t.Fatalf("effects %d and %d overlapped: %v", i, j, spans)
			}
		}
	}
}

// Each effect ends only when the other one has begun too, so no clock is needed to see both at once.
func TestTasksOnTwoResourcesRunSideBySide(t *testing.T) {
	var begun atomic.Int32
	both := make(chan struct{})
	r := newRig(t, func(c *Config) {
		c.Types = map[string]Type{"noop.marker": {Name: "noop.marker", Version: 1, Mutation: true, Timeout: time.Minute,
			ValidateArgs: func(map[string]any) error { return nil },
			Run: func(ctx context.Context, _ RunContext) (map[string]any, error) {
				if begun.Add(1) == 2 {
					close(both)
				}
				select {
				case <-both:
					return map[string]any{}, nil
				case <-ctx.Done():
					return nil, ctx.Err()
				}
			}}}
	})
	r.handle(opts{n: 1, gen: 3, resource: "host:2"})
	r.handle(opts{n: 2, gen: 3, resource: "host:3"})
	for n := 1; n <= 2; n++ {
		r.settled(n)
		want(t, r.states(n), "accepted", "started", "succeeded")
	}
}

func TestLockTimeoutRejectsTheTask(t *testing.T) {
	r := newRig(t, func(c *Config) { c.LockTimeout = 150 * time.Millisecond })
	unlock, err := r.e.Locks.Lock(t.Context(), "host:1", time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer unlock()
	r.handle(opts{n: 1, gen: 3})
	r.settled(1)
	want(t, r.states(1), "accepted", "rejected/lock_timeout")
	if r.runs("m1") != 0 {
		t.Fatal("ran without the lock")
	}
	if g, _ := r.j.MaxGeneration("host:1"); g != 0 {
		t.Fatal("a task that never started must not raise the maximum")
	}
}

// Acceptance 5 (agent half): a started task is never run again after a restart.
func TestRestartAfterAKillReportsInterruptedAndDoesNotRerun(t *testing.T) {
	r := newRig(t)
	// the state a kill -9 mid-effect leaves: accepted and started are committed, the effect began
	// (one line in .runs), nothing else happened
	raw := opts{n: 1, gen: 3, args: map[string]any{"name": "m1", "sleep_ms": int64(60000)}}.envelope()
	env, err := ParseEnvelope(raw)
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := r.j.Accept(journal.New{TaskID: env.TaskID, Type: env.Type, Resource: env.Resource, ArgsSHA256: env.ArgsSHA256,
		Generation: env.Generation, Mutation: true, ExpiresAt: env.ExpiresAt, Envelope: raw}); err != nil {
		t.Fatal(err)
	}
	if res, err := r.j.Start(env.TaskID, epoch); err != nil || res.Refused != "" {
		t.Fatal(res, err)
	}
	unfinished := r.e.Unfinished()
	if len(unfinished) != 1 || unfinished[0].State != "started" {
		t.Fatalf("the heartbeat reports the started task: %+v", unfinished)
	}

	r.build() // the new process
	if err := r.e.Recover(); err != nil {
		t.Fatal(err)
	}
	r.e.Wait(2 * time.Second)
	want(t, r.states(1), "accepted", "started", "failed/interrupted")
	if r.runs("m1") != 0 || r.marker("m1") != "" {
		t.Fatal("a started mutation must not run again")
	}
	unfinished = r.e.Unfinished()
	if len(unfinished) != 1 || unfinished[0].State != "failed" || unfinished[0].TaskID != uid(1) {
		t.Fatalf("interrupted is unfinished until the platform acknowledges it: %+v", unfinished)
	}
	// the platform offering it again changes nothing
	r.handle(opts{n: 1, gen: 3, args: map[string]any{"name": "m1", "sleep_ms": int64(60000)}})
	r.e.Wait(time.Second)
	if r.runs("m1") != 0 {
		t.Fatal("re-offered task ran")
	}
}

func TestRestartResumesAnAcceptedTaskOnceAndRejectsAnExpiredOne(t *testing.T) {
	r := newRig(t)
	for _, o := range []opts{{n: 1, gen: 3}, {n: 2, gen: 3, ttl: time.Minute}} {
		raw := o.envelope()
		env, _ := ParseEnvelope(raw)
		if _, _, err := r.j.Accept(journal.New{TaskID: env.TaskID, Type: env.Type, Resource: env.Resource, ArgsSHA256: env.ArgsSHA256,
			Generation: env.Generation, Mutation: true, ExpiresAt: env.ExpiresAt, Envelope: raw}); err != nil {
			t.Fatal(err)
		}
	}
	r.build()
	r.now = epoch.Add(5 * time.Minute) // task 2 has expired while the agent was down
	if err := r.e.Recover(); err != nil {
		t.Fatal(err)
	}
	r.settled(1)
	r.settled(2)
	want(t, r.states(1), "accepted", "started", "succeeded")
	want(t, r.states(2), "accepted", "rejected/expired")
	if r.runs("m1") != 1 || r.runs("m2") != 0 {
		t.Fatalf("runs: %d %d", r.runs("m1"), r.runs("m2"))
	}
}

func TestUnfinishedListsEverythingTheMainLoopHasNotYetSeenAcknowledged(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, gen: 3, args: map[string]any{"name": "slow", "sleep_ms": int64(400)}})
	r.waitState(1, journal.Started)
	list := r.e.Unfinished()
	if len(list) != 1 || list[0].State != "started" || list[0].JournalSeq != 2 {
		t.Fatalf("while running: %+v", list)
	}
	r.settled(1)
	list = r.e.Unfinished()
	if len(list) != 1 || list[0].State != "succeeded" || list[0].JournalSeq != 3 {
		t.Fatalf("finished but not acknowledged: %+v", list)
	}
	for _, seq := range []uint64{1, 2, 3} {
		r.j.Ack(uid(1), seq, false)
	}
	if list = r.e.Unfinished(); len(list) != 0 {
		t.Fatalf("acknowledged: %+v", list)
	}
}

func TestHostFactsIsAnObservationWithIntegerOnlyOutput(t *testing.T) {
	r := newRig(t)
	r.handle(opts{n: 1, typ: "host.facts", args: map[string]any{}, gen: 0})
	e := r.settled(1)
	want(t, r.states(1), "accepted", "started", "succeeded")
	out := e.Transitions[2].Output
	if _, err := canonicaljson.Parse(out); err != nil {
		t.Fatalf("the output must pass the protocol's own parser (no floats): %v\n%s", err, out)
	}
	if len(out) > maxOutputBytes {
		t.Fatalf("output is %d bytes", len(out))
	}
	doc, _ := canonicaljson.Parse(out)
	facts := doc.(map[string]any)
	for _, key := range []string{"agent_version", "os", "kernel", "cpu", "memory", "disks", "uptime_seconds"} {
		if _, ok := facts[key]; !ok {
			t.Errorf("facts lack %q: %s", key, out)
		}
	}
	if facts["agent_version"] != "0.1.0" {
		t.Errorf("agent_version %v", facts["agent_version"])
	}
	if cpu := facts["cpu"].(map[string]any); cpu["count"].(int64) < 1 {
		t.Errorf("cpu %v", cpu)
	}
}

func TestPanickingEffectBecomesFailed(t *testing.T) {
	r := newRig(t, func(c *Config) {
		c.Types = map[string]Type{"noop.marker": {Name: "noop.marker", Version: 1, Mutation: true, Timeout: time.Second,
			ValidateArgs: func(map[string]any) error { return nil },
			Run:          func(_ context.Context, _ RunContext) (map[string]any, error) { panic("boom") }}}
	})
	r.handle(opts{n: 1, gen: 3})
	r.settled(1)
	want(t, r.states(1), "accepted", "started", "failed/execution_error")
}
