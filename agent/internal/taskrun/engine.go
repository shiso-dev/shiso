package taskrun

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/journal"
)

// ErrWrongHost: the machine ID is not the one this agent enrolled with (section 8). The agent
// stops and leaves the journal untouched.
var ErrWrongHost = errors.New("wrong_host: the machine ID differs from the enrolled one")

const (
	maxOutputBytes = 64 << 10
	maxUnfinished  = 1000
	// DefaultLockTimeout is how long a task waits for its resource before it is rejected.
	DefaultLockTimeout = 30 * time.Second
)

// Config wires an Engine to its surroundings. Zero Now, Log, Types and LockTimeout get defaults.
type Config struct {
	AgentID, EnrolledMachineID string
	StateDir, AgentVersion     string
	ProbeTargets               string // the host's own list of probe targets
	ProtocolMin, ProtocolMax   int
	MachineID                  func() (string, error) // the host's machine ID now
	Now                        func() time.Time       // the corrected clock (section 12)
	LockTimeout                time.Duration
	Log                        *slog.Logger
	Journal                    *journal.Journal
	Locks                      *Locks
	Types                      map[string]Type
	Wake                       func()                    // new journal state to report
	Refused                    func(taskID, code string) // best-effort report of a refusal that was not journalled
	OnFatal                    func(error)               // the agent must stop (ErrWrongHost)
	// Secrets asks the platform for what a task's job needs to know (section 6.6).
	Secrets func(ctx context.Context, taskID string) (map[string]string, error)
}

type Engine struct {
	Config
	ctx    context.Context
	cancel context.CancelFunc
	wg     sync.WaitGroup
}

func NewEngine(c Config) *Engine {
	if c.Now == nil {
		c.Now = time.Now
	}
	if c.Log == nil {
		c.Log = slog.Default()
	}
	if c.Types == nil {
		c.Types = Registry()
	}
	if c.LockTimeout == 0 {
		c.LockTimeout = DefaultLockTimeout
	}
	if c.Wake == nil {
		c.Wake = func() {}
	}
	if c.Refused == nil {
		c.Refused = func(string, string) {}
	}
	if c.OnFatal == nil {
		c.OnFatal = func(error) {}
	}
	if c.Secrets == nil {
		c.Secrets = func(context.Context, string) (map[string]string, error) {
			return nil, errors.New("this agent has no way to ask for secrets")
		}
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &Engine{Config: c, ctx: ctx, cancel: cancel}
}

// Wait waits for running effects to finish, up to d; then it stops waiting for locks.
func (e *Engine) Wait(d time.Duration) {
	done := make(chan struct{})
	go func() { e.wg.Wait(); close(done) }()
	select {
	case <-done:
	case <-time.After(d):
	}
	e.cancel()
}

func (e *Engine) checkMachine() error {
	id, err := e.MachineID()
	if err != nil {
		return fmt.Errorf("cannot read the machine ID: %w", err)
	}
	if id != e.EnrolledMachineID {
		return ErrWrongHost
	}
	return nil
}

// refuseUnjournalled is for a task the agent must not write to its journal (wrong_agent,
// wrong_host): log it and report the refusal once, best effort.
func (e *Engine) refuseUnjournalled(taskID, code string) {
	e.Log.Error("task refused and not journalled", "task_id", taskID, "error_code", code)
	if taskID != "" {
		e.Refused(taskID, code)
	}
}

// Handle is OnTask: it takes a task envelope through section 10.2 as far as `accepted` and starts
// the effect in the background, so heartbeats and polling go on while it runs. It returns an
// error only when the agent must stop (ErrWrongHost).
func (e *Engine) Handle(ctx context.Context, raw []byte) error {
	taskID, agentID := peekIDs(raw)
	if agentID != "" && agentID != e.AgentID {
		e.refuseUnjournalled(taskID, "wrong_agent")
		return nil
	}
	if err := e.checkMachine(); err != nil {
		if errors.Is(err, ErrWrongHost) {
			e.refuseUnjournalled(taskID, "wrong_host")
			return err
		}
		e.Log.Error("task ignored; it will be offered again", "task_id", taskID, "error", err)
		return nil
	}
	env, err := ParseEnvelope(raw)
	if err != nil {
		e.Log.Warn("task envelope is invalid", "task_id", taskID, "error", err)
		if taskID != "" {
			e.journalRefusal(journal.New{TaskID: taskID}, "schema_invalid")
		}
		return nil
	}
	t, known := e.Types[env.Type]
	n := journal.New{
		TaskID: env.TaskID, Type: env.Type, Resource: env.Resource, ArgsSHA256: env.ArgsSHA256,
		AuthorityRef: env.AuthorityRef, Generation: env.Generation, Mutation: !known || t.Mutation,
		ExpiresAt: env.ExpiresAt, Envelope: raw,
	}
	if code := e.vet(env); code != "" {
		e.journalRefusal(n, code)
		return nil
	}
	outcome, entry, err := e.Journal.Accept(n)
	if err != nil {
		e.Log.Error("cannot write the journal; the task is not accepted", "task_id", env.TaskID, "error", err)
		return nil
	}
	e.afterJournal(outcome, entry, env)
	return nil
}

func (e *Engine) afterJournal(outcome journal.Outcome, entry journal.Entry, env *Envelope) {
	switch outcome {
	case journal.Created:
		e.Wake()
		e.start(entry, env)
	case journal.Replay:
		e.Log.Info("task already journalled; nothing runs again", "task_id", entry.TaskID, "state", entry.Latest().State)
		e.Wake() // re-send what the platform may not have
	case journal.Conflict:
		e.Log.Error("task_id_conflict: this task_id is journalled with different arguments; the entry is untouched",
			"task_id", entry.TaskID)
	case journal.StaleFence:
		e.Log.Warn("stale_fence: rejected", "task_id", entry.TaskID, "resource", entry.Resource, "generation", entry.Generation)
		e.Wake()
	}
}

func (e *Engine) journalRefusal(n journal.New, code string) {
	outcome, entry, err := e.Journal.Reject(n, code)
	if err != nil {
		e.Log.Error("cannot write the journal", "task_id", n.TaskID, "error", err)
		return
	}
	if outcome == journal.Conflict {
		e.Log.Error("task_id_conflict: this task_id is journalled with different arguments; the entry is untouched",
			"task_id", entry.TaskID)
		return
	}
	e.Log.Warn("task rejected", "task_id", n.TaskID, "error_code", code)
	e.Wake()
}

// vet is steps 2 to 6 of section 10.2 plus the generation-0 rule; it returns the error code of
// the first that fails, or "".
func (e *Engine) vet(env *Envelope) string {
	if env.Protocol < e.ProtocolMin || env.Protocol > e.ProtocolMax {
		return "unsupported_protocol"
	}
	t, ok := e.Types[env.Type]
	switch {
	case !ok:
		return "unsupported_type"
	case t.Version != env.TypeVersion:
		return "unsupported_type_version"
	case t.ValidateArgs(env.Args) != nil:
		return "args_invalid"
	}
	if sum, err := canonicaljson.ArgsSHA256(env.Args); err != nil || sum != env.ArgsSHA256 {
		return "args_hash_mismatch"
	}
	switch {
	case !e.Now().Before(env.ExpiresAt):
		return "expired"
	case t.Mutation && env.Generation == 0:
		return "invalid_fence"
	}
	return ""
}

func (e *Engine) start(entry journal.Entry, env *Envelope) {
	e.wg.Add(1)
	go e.run(entry, env)
}

// run is steps 10 and 11: lock, start, effect, finish.
func (e *Engine) run(entry journal.Entry, env *Envelope) {
	defer e.wg.Done()
	t := e.Types[entry.Type]
	log := e.Log.With("task_id", entry.TaskID, "type", entry.Type, "resource", entry.Resource)
	unlock, err := e.Locks.Lock(e.ctx, entry.Resource, e.LockTimeout)
	switch {
	case errors.Is(err, ErrLockTimeout):
		log.Warn("lock_timeout: the resource is busy; task rejected")
		e.settle(e.Journal.Refuse(entry.TaskID, "lock_timeout"))
		return
	case err != nil:
		log.Warn("task not started; it stays accepted and resumes at the next start", "error", err)
		return
	}
	defer unlock()
	if err := e.checkMachine(); err != nil { // the journal stays as it is (section 8)
		if errors.Is(err, ErrWrongHost) {
			e.refuseUnjournalled(entry.TaskID, "wrong_host")
			e.OnFatal(err)
		}
		return
	}
	started, err := e.Journal.Start(entry.TaskID, e.Now())
	if err != nil {
		log.Error("cannot journal started; the effect does not run", "error", err)
		return
	}
	e.Wake()
	if started.Refused != "" {
		log.Warn("task rejected when it was about to start", "error_code", started.Refused)
		return
	}
	state, output, code := e.effect(t, entry, env)
	if _, err := e.Journal.Finish(entry.TaskID, state, output, code); err != nil {
		log.Error("cannot journal the result; the next start reports the task as interrupted", "error", err)
		return
	}
	log.Info("task finished", "state", state, "error_code", code)
	e.Wake()
}

func (e *Engine) settle(_ journal.Entry, err error) {
	if err != nil {
		e.Log.Error("cannot write the journal", "error", err)
		return
	}
	e.Wake()
}

// effect runs the type's code with its time limit and turns the outcome into a terminal state.
func (e *Engine) effect(t Type, entry journal.Entry, env *Envelope) (state journal.State, output []byte, code string) {
	defer func() {
		if r := recover(); r != nil {
			e.Log.Error("the effect panicked", "task_id", entry.TaskID, "panic", fmt.Sprint(r))
			state, output, code = journal.Failed, failure("the effect panicked", nil), "execution_error"
		}
	}()
	ctx, cancel := context.WithTimeout(context.Background(), t.Timeout)
	defer cancel()
	out, err := t.Run(ctx, RunContext{TaskID: entry.TaskID, Args: env.Args, StateDir: e.StateDir, AgentVersion: e.AgentVersion, Resource: entry.Resource, ProbeTargets: e.ProbeTargets, Secrets: func(ctx context.Context) (map[string]string, error) { return e.Secrets(ctx, entry.TaskID) }})
	switch {
	case errors.Is(err, context.DeadlineExceeded):
		return journal.Failed, failure("the effect exceeded its time limit", out), "timeout"
	case err != nil:
		return journal.Failed, failure(err.Error(), out), "execution_error"
	}
	b, err := canonicaljson.Marshal(out)
	if err != nil || len(b) > maxOutputBytes {
		return journal.Failed, failure("the output breaks the protocol's limits", nil), "execution_error"
	}
	return journal.Succeeded, b, ""
}

func failure(message string, known map[string]any) []byte {
	out := map[string]any{"message": trim(message, 500)}
	for k, v := range known {
		out[k] = v
	}
	b, _ := canonicaljson.Marshal(out)
	return b
}

// Recover is section 10.3, run once at start-up before the first poll. An accepted task that
// never started is checked again and run or rejected; a started one is never run again: it is
// journalled as failed / interrupted, which the platform treats as "outcome unknown".
func (e *Engine) Recover() error {
	entries, err := e.Journal.Unsettled()
	if err != nil {
		return err
	}
	for _, entry := range entries {
		switch entry.Latest().State {
		case journal.Started:
			e.Log.Warn("interrupted: the agent stopped while this task ran; it is not run again",
				"task_id", entry.TaskID, "type", entry.Type, "resource", entry.Resource)
			out, _ := canonicaljson.Marshal(map[string]any{"message": "the agent stopped during the effect; the outcome is unknown"})
			if _, err := e.Journal.Finish(entry.TaskID, journal.Failed, out, "interrupted"); err != nil {
				return err
			}
		case journal.Accepted:
			env, perr := ParseEnvelope(entry.Envelope)
			code := "schema_invalid"
			if _, agentID := peekIDs(entry.Envelope); agentID != "" && agentID != e.AgentID {
				code = "wrong_agent" // accepted by the agent this one replaced
			} else if perr == nil {
				code = e.vet(env)
			}
			if code != "" {
				e.Log.Warn("accepted task rejected on resume", "task_id", entry.TaskID, "error_code", code)
				if _, err := e.Journal.Refuse(entry.TaskID, code); err != nil {
					return err
				}
				continue
			}
			e.start(entry, env)
		}
	}
	e.Wake()
	return nil
}

// Unfinished is the heartbeat's `unfinished` list: tasks that are not terminal, or whose latest
// states the platform has not acknowledged.
func (e *Engine) Unfinished() []client.Unfinished {
	entries, err := e.Journal.Unsettled()
	if err != nil {
		e.Log.Error("cannot read the journal for the heartbeat", "error", err)
		return nil
	}
	list := make([]client.Unfinished, 0, len(entries))
	for _, entry := range entries {
		if len(list) == maxUnfinished {
			break
		}
		t := entry.Latest()
		list = append(list, client.Unfinished{TaskID: entry.TaskID, State: string(t.State), JournalSeq: t.Seq})
	}
	return list
}
