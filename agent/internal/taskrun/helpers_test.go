package taskrun

import (
	"bufio"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/journal"
)

const (
	agentA  = "00000000-0000-4000-8000-00000000000a"
	agentB  = "00000000-0000-4000-8000-00000000000b"
	machine = "0123456789abcdef0123456789abcdef"
)

var epoch = time.Date(2026, 10, 21, 12, 0, 0, 0, time.UTC)

func uid(n int) string { return fmt.Sprintf("00000000-0000-4000-8000-%012x", n) }

// rig is an engine over a real journal in a temporary state directory.
type rig struct {
	t       *testing.T
	dir     string
	j       *journal.Journal
	e       *Engine
	mu      sync.Mutex
	machine string
	refused [][2]string
	fatal   []error
	wakes   int
	now     time.Time
}

func newRig(t *testing.T, mods ...func(*Config)) *rig {
	t.Helper()
	r := &rig{t: t, dir: t.TempDir(), machine: machine, now: epoch}
	j, err := journal.Open(filepath.Join(r.dir, "journal.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { j.Close() })
	r.j = j
	r.build(mods...)
	return r
}

// build (re)creates the engine over the same journal and state directory: a "restart".
func (r *rig) build(mods ...func(*Config)) {
	locks, err := NewLocks(filepath.Join(r.dir, "locks"))
	if err != nil {
		r.t.Fatal(err)
	}
	cfg := Config{
		AgentID: agentA, EnrolledMachineID: machine, StateDir: r.dir, AgentVersion: "0.1.0",
		ProtocolMin: 1, ProtocolMax: 1,
		MachineID: func() (string, error) { r.mu.Lock(); defer r.mu.Unlock(); return r.machine, nil },
		Now:       func() time.Time { r.mu.Lock(); defer r.mu.Unlock(); return r.now },
		Log:       slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelWarn})),
		Journal:   r.j, Locks: locks, LockTimeout: 5 * time.Second,
		Wake:    func() { r.mu.Lock(); r.wakes++; r.mu.Unlock() },
		Refused: func(id, code string) { r.mu.Lock(); r.refused = append(r.refused, [2]string{id, code}); r.mu.Unlock() },
		OnFatal: func(err error) { r.mu.Lock(); r.fatal = append(r.fatal, err); r.mu.Unlock() },
	}
	for _, m := range mods {
		m(&cfg)
	}
	r.e = NewEngine(cfg)
}

func (r *rig) setMachine(id string) { r.mu.Lock(); r.machine = id; r.mu.Unlock() }

// opts describes an envelope; the zero value is a valid noop.marker task for agent A.
type opts struct {
	n          int // task number, used for the task id
	agent      string
	typ        string
	args       map[string]any
	resource   string
	gen        int64
	ttl        time.Duration
	mutate     func(doc map[string]any)
	rawReplace [2]string // text substitution on the serialised document
}

func (o opts) envelope() []byte {
	if o.agent == "" {
		o.agent = agentA
	}
	if o.typ == "" {
		o.typ = "noop.marker"
	}
	if o.args == nil {
		o.args = map[string]any{"name": fmt.Sprintf("m%d", o.n)}
	}
	if o.resource == "" {
		o.resource = "host:1"
	}
	if o.ttl == 0 {
		o.ttl = 15 * time.Minute
	}
	sum, err := canonicaljson.ArgsSHA256(o.args)
	if err != nil {
		panic(err)
	}
	doc := map[string]any{
		"task_id": uid(o.n), "agent_id": o.agent, "protocol": int64(1), "type": o.typ, "type_version": int64(1),
		"operation_id": uid(900), "step_id": fmt.Sprintf("step-%d", o.n), "args": o.args, "args_sha256": sum,
		"resource": o.resource, "fencing_generation": o.gen, "authority_ref": "approval:42",
		"issued_at":  epoch.Format("2006-01-02T15:04:05Z"),
		"expires_at": epoch.Add(o.ttl).Format("2006-01-02T15:04:05Z"),
	}
	if o.mutate != nil {
		o.mutate(doc)
	}
	b, err := canonicaljson.Marshal(doc)
	if err != nil {
		panic(err)
	}
	if o.rawReplace[0] != "" {
		b = []byte(strings.Replace(string(b), o.rawReplace[0], o.rawReplace[1], 1))
	}
	return b
}

func (r *rig) handle(o opts) {
	r.t.Helper()
	if err := r.e.Handle(r.t.Context(), o.envelope()); err != nil {
		r.t.Fatalf("Handle: %v", err)
	}
}

// settled waits until the task has a terminal journal state.
func (r *rig) settled(n int) journal.Entry {
	r.t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for {
		if e, err := r.j.Get(uid(n)); err == nil && e.Latest().State.Terminal() {
			return e
		}
		if time.Now().After(deadline) {
			e, _ := r.j.Get(uid(n))
			r.t.Fatalf("task %d did not reach a terminal state: %+v", n, e.Transitions)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func (r *rig) waitState(n int, want journal.State) journal.Entry {
	r.t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for {
		if e, err := r.j.Get(uid(n)); err == nil && e.Latest().State == want {
			return e
		}
		if time.Now().After(deadline) {
			e, _ := r.j.Get(uid(n))
			r.t.Fatalf("task %d never reached %s: %+v", n, want, e.Transitions)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// runs is the number of lines in markers/<name>.runs: how many times the effect began.
func (r *rig) runs(name string) int {
	f, err := os.Open(filepath.Join(r.dir, "markers", name+".runs"))
	if err != nil {
		return 0
	}
	defer f.Close()
	n, s := 0, bufio.NewScanner(f)
	for s.Scan() {
		n++
	}
	return n
}

func (r *rig) marker(name string) string {
	b, _ := os.ReadFile(filepath.Join(r.dir, "markers", name))
	return strings.TrimSpace(string(b))
}

func (r *rig) states(n int) []string {
	e, err := r.j.Get(uid(n))
	if err != nil {
		return nil
	}
	var out []string
	for _, t := range e.Transitions {
		s := string(t.State)
		if t.ErrorCode != "" {
			s += "/" + t.ErrorCode
		}
		out = append(out, s)
	}
	return out
}

func want(t *testing.T, got []string, expected ...string) {
	t.Helper()
	if strings.Join(got, ",") != strings.Join(expected, ",") {
		t.Fatalf("states %v, want %v", got, expected)
	}
}
