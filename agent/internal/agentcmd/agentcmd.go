// Package agentcmd implements the agent's commands: enroll, run and rotate-key. main wires flags
// to these functions; tests call them against a stub platform.
//
// A command that cannot succeed by being restarted returns an *ExitError with a distinct code,
// so that the systemd unit (RestartPreventExitStatus=3 4) does not restart-loop on it.
package agentcmd

import (
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/config"
	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/journal"
	"github.com/shiso-dev/shiso/agent/internal/logs"
	"github.com/shiso-dev/shiso/agent/internal/sample"
	"github.com/shiso-dev/shiso/agent/internal/state"
	"github.com/shiso-dev/shiso/agent/internal/taskrun"
)

// Exit codes. The unit file written by install.sh names ExitRevoked and ExitWrongHost.
const (
	ExitFailure   = 1
	ExitUsage     = 2
	ExitRevoked   = 3 // the platform revoked this agent (agent_revoked): never restart
	ExitWrongHost = 4 // the machine ID is not the enrolled one (section 8): never restart
)

// ExitError is an error that carries the process exit code.
type ExitError struct {
	Code int
	Err  error
}

func (e *ExitError) Error() string { return e.Err.Error() }
func (e *ExitError) Unwrap() error { return e.Err }

// Code is the exit code for err: 0 for nil, the ExitError's own, else ExitFailure.
func Code(err error) int {
	var ee *ExitError
	switch {
	case err == nil:
		return 0
	case errors.As(err, &ee):
		return ee.Code
	}
	return ExitFailure
}

// JournalFile is the journal's name inside the state directory.
const JournalFile = "journal.db"

// Env is what the commands need from the process around them.
type Env struct {
	Version        string
	Protocol       client.Range
	Log            *slog.Logger
	HTTP           *http.Client             // nil: the client's default
	Clock          client.Clock             // nil: real time
	MachineIDPath  string                   // "": /etc/machine-id
	LockTimeout    time.Duration            // 0: taskrun.DefaultLockTimeout
	ReleaseKey     ed25519.PublicKey        // nil: this build has no valid release key and never checks for updates
	NextReleaseKey ed25519.PublicKey        // the offline spare key, or nil
	Hook           func(point string) error // nil except in -tags a7test builds, which break on purpose (fault_a7test.go)
}

func (e Env) machineID(cfg config.Config) (string, error) {
	path := e.MachineIDPath
	if path == "" {
		path = state.SystemMachineID
	}
	return state.MachineIDAt(path, cfg.StateDir)
}

func (e Env) client(cfg config.Config, agentID, machineID string, key ed25519.PrivateKey) *client.Client {
	return client.New(client.Options{
		BaseURL: cfg.PlatformURL, AgentID: agentID, Key: key, MachineID: machineID,
		AgentVersion: e.Version, Protocol: e.Protocol, HTTP: e.HTTP, Clock: e.Clock, Log: e.Log,
	})
}

// identity is what run and rotate-key start from: the enrolment, the key and the machine ID,
// with the wrong-host rule (section 8) applied.
func (e Env) identity(cfg config.Config) (state.Enrolment, ed25519.PrivateKey, string, error) {
	enrolment, err := state.LoadEnrolment(cfg.StateDir)
	if err != nil {
		return state.Enrolment{}, nil, "", err
	}
	key, err := state.LoadKey(cfg.KeyPath)
	if err != nil {
		return state.Enrolment{}, nil, "", err
	}
	machineID, err := e.machineID(cfg)
	if err != nil {
		return state.Enrolment{}, nil, "", err
	}
	if machineID != enrolment.MachineID {
		e.Log.Error("wrong_host: the machine ID is not the one this agent enrolled with; "+
			"the state directory was copied from another host or the host was cloned. Refusing to run. "+
			"Enrol this host again with a new token.",
			"enrolled_machine_id", enrolment.MachineID, "machine_id", machineID)
		return state.Enrolment{}, nil, "", &ExitError{ExitWrongHost,
			fmt.Errorf("wrong_host: machine ID %s differs from the enrolled %s", machineID, enrolment.MachineID)}
	}
	return enrolment, key, machineID, nil
}

// Enroll generates the key pair (kept if it already exists), reads the machine ID, exchanges the
// token for an agent ID and stores it (section 6.1). The key is on disk before the first attempt,
// so repeating the command after a lost response is answered with the same agent ID.
func Enroll(ctx context.Context, env Env, cfg config.Config, token string) error {
	if !client.ValidToken(token) {
		return &ExitError{ExitUsage, errors.New("the enrolment token is malformed (43 URL-safe Base64 characters)")}
	}
	if err := os.MkdirAll(cfg.StateDir, 0o700); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(cfg.KeyPath), 0o700); err != nil {
		return err
	}
	key, created, err := state.LoadOrCreateKey(cfg.KeyPath)
	if err != nil {
		return err
	}
	if created {
		env.Log.Info("generated the agent key", "path", cfg.KeyPath)
	}
	machineID, err := env.machineID(cfg)
	if err != nil {
		return err
	}
	agentID, err := env.client(cfg, "enroll", machineID, key).Enroll(ctx, token)
	if err != nil {
		var ae *client.APIError
		if errors.As(err, &ae) && ae.Code == "invalid_enrollment_token" {
			return fmt.Errorf("the platform refused the enrolment token (wrong, used or expired); ask for a new one: %w", err)
		}
		return err
	}
	if err := state.SaveEnrolment(cfg.StateDir, state.Enrolment{AgentID: agentID, MachineID: machineID}); err != nil {
		return err
	}
	env.Log.Info("enrolled", "agent_id", agentID, "machine_id", machineID, "platform", cfg.PlatformURL)
	return nil
}

// shutdownGrace is how long a stopping agent lets running effects finish and reports what it has:
// the longest task type (OPS-16). The unit file's TimeoutStopSec (install.sh) must stay above it.
var shutdownGrace = taskrun.LongestTimeout(taskrun.Registry())

// graceFor is the grace this agent uses: shutdownGrace, or the shorter shutdown_grace_seconds of agent.toml.
func graceFor(cfg config.Config) (time.Duration, error) {
	if cfg.ShutdownGraceSeconds == 0 {
		return shutdownGrace, nil
	}
	if g := time.Duration(cfg.ShutdownGraceSeconds) * time.Second; g <= shutdownGrace {
		return g, nil
	}
	return 0, fmt.Errorf("shutdown_grace_seconds %d is above the longest task timeout (%v)", cfg.ShutdownGraceSeconds, shutdownGrace)
}

// Housekeeping defaults (OPS-7, OPS-9, decision 0183). The heartbeat reply carries no caps yet, so
// these are the values until the protocol does; settings move them there.
const (
	keyMaxAge         = 180 * 24 * time.Hour
	journalMaxAge     = 7 * 24 * time.Hour
	housekeepingEvery = 24 * time.Hour

	// What a stop may take in the worst case; install.sh's TimeoutStopSec must stay above stopBudget.
	rotateTimeout = 30 * time.Second
	flushTimeout  = 5 * time.Second
)

// Run is the agent process. It refuses to start on another host's state (ExitWrongHost) and ends
// with ExitRevoked or ExitWrongHost when the platform says so, keeping the state directory intact.
// It owns the journal: tasks are validated and journalled in the polling loop, run in the
// background, and reported by a separate goroutine (docs/protocol/agent-v1.md section 10).
func Run(ctx context.Context, env Env, cfg config.Config) error {
	grace, err := graceFor(cfg)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(cfg.StateDir, 0o700); err != nil {
		return err
	}
	enrolment, key, machineID, err := env.identity(cfg)
	if err != nil {
		return err
	}
	if err := env.hook("start"); err != nil {
		return err
	}
	j, err := journal.Open(filepath.Join(cfg.StateDir, JournalFile))
	if err != nil {
		return err
	}
	defer j.Close()
	if err := env.hook("journal-opened"); err != nil {
		return err
	}
	locks, err := taskrun.NewLocks(filepath.Join(cfg.StateDir, "locks"))
	if err != nil {
		return err
	}
	env.Log.Info("agent starting", "version", env.Version, "agent_id", enrolment.AgentID, "platform", cfg.PlatformURL)
	ctx, stop := context.WithCancelCause(ctx)
	defer stop(nil)
	c := env.client(cfg, enrolment.AgentID, machineID, key)
	c.ReloadKey = func() ed25519.PrivateKey {
		k, err := state.LoadKey(cfg.KeyPath)
		if err != nil {
			return nil
		}
		return k
	}
	reporter := taskrun.NewReporter(j, c.PostResult, env.Log)
	engine := taskrun.NewEngine(taskrun.Config{
		AgentID: enrolment.AgentID, EnrolledMachineID: enrolment.MachineID,
		StateDir: cfg.StateDir, AgentVersion: env.Version, ProbeTargets: cfg.ProbeTargets,
		ProtocolMin: env.Protocol.Min, ProtocolMax: env.Protocol.Max,
		MachineID: func() (string, error) { return env.machineID(cfg) },
		Now:       c.Now, Log: env.Log, Journal: j, Locks: locks, LockTimeout: env.LockTimeout,
		Wake: reporter.Wake, OnFatal: stop,
		Refused: func(taskID, code string) { // best effort, once; the platform answers 404 for a task that is not ours
			rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
			defer cancel()
			c.PostResult(rctx, taskID, taskrun.RejectionBody(taskID, code))
		},
	})
	c.OnTask, c.Unfinished = engine.Handle, engine.Unfinished
	sampler := sample.New(cfg.ProbeTargets, helper.Client{}, env.Log)
	c.Samples = sampler
	samplerDone := make(chan struct{})
	go func() { sampler.Run(ctx); close(samplerDone) }()
	// Log reads (E.7) long-poll on a client of their own, so they never hold up the heartbeat.
	logsDone := make(chan struct{})
	go func() {
		logs.Reader{Backend: logs.HelperBackend{}, Limits: logs.DefaultLimits()}.Serve(ctx, env.client(cfg, enrolment.AgentID, machineID, key))
		close(logsDone)
	}()
	// A freshly updated agent is in probation (decision 0033): it heartbeats and answers the
	// updater, but takes no work, and that includes re-running tasks it finds in the journal. The
	// recovery that restarts accepted tasks waits until the updater lets go.
	up := env.updates(cfg)
	recovered, recoverErr := false, error(nil)
	if up.inProbation() {
		env.Log.Info("probation: heartbeating only, no tasks, until the updater confirms this version", "version", env.Version)
	} else {
		if err := engine.Recover(); err != nil {
			return err
		}
		recovered = true
	}
	c.OnHeartbeat = up.onHeartbeat
	c.Hold = func() bool {
		if up.inProbation() {
			return true
		}
		if !recovered {
			recovered = true
			env.Log.Info("probation is over: the updater confirmed this version; taking tasks", "version", env.Version)
			if recoverErr = engine.Recover(); recoverErr != nil {
				stop(recoverErr)
				return true
			}
		}
		return false
	}
	reportCtx, stopReporting := context.WithCancel(context.WithoutCancel(ctx))
	reported := make(chan struct{})
	go func() { reporter.Run(reportCtx); close(reported) }()
	housed := make(chan struct{})
	go func() { housekeeping(ctx, env, cfg, j); close(housed) }()
	checked := make(chan struct{})
	if s := up.stager(cfg, j); s != nil {
		go func() { s.Loop(ctx); close(checked) }()
	} else {
		close(checked)
	}

	err = c.Run(ctx)
	stop(nil) // also ends the release checks when the loop ended by itself
	<-checked
	<-samplerDone
	<-logsDone
	if err == nil {
		err = recoverErr
	}

	engine.Wait(grace)
	flush, cancelFlush := context.WithTimeout(context.WithoutCancel(ctx), flushTimeout)
	reporter.Drain(flush) // what the effects finished while stopping; the rest goes out at the next start
	cancelFlush()
	<-housed // a rotation under way finishes alongside the grace, within its own timeout
	stopReporting()
	<-reported

	if cause := context.Cause(ctx); err == nil && errors.Is(cause, taskrun.ErrWrongHost) {
		err = cause
	}
	if errors.Is(err, taskrun.ErrWrongHost) {
		env.Log.Error("wrong_host: the machine ID is not the one this agent enrolled with. Stopping; the journal is untouched.")
		return &ExitError{ExitWrongHost, err}
	}
	var ae *client.APIError
	if errors.As(err, &ae) {
		switch ae.Code {
		case "agent_revoked":
			env.Log.Error("agent_revoked: the platform revoked this agent. Stopping; no further requests, "+
				"state and journal left untouched. Enrol the host again with a new token to use it.",
				"agent_id", enrolment.AgentID)
			return &ExitError{ExitRevoked, err}
		case "wrong_host":
			env.Log.Error("wrong_host: the platform says this agent's machine ID is not the enrolled one. Stopping.")
			return &ExitError{ExitWrongHost, err}
		}
	}
	return err
}

// pendingPath is where a new key waits between the rotation request and its confirmation.
func pendingPath(cfg config.Config) string { return cfg.KeyPath + ".pending" }

// RotateKey replaces the agent's key (section 6.5). The new key is written next to the old one as
// `.pending` before the request is sent; it replaces the old file (one atomic rename) only after
// a signed request with it succeeded. A pending key left by an interrupted run is first sorted
// out: if the current key still works the rotation never happened, if only the pending key works
// it did, and it is promoted.
func RotateKey(ctx context.Context, env Env, cfg config.Config) error {
	enrolment, current, machineID, err := env.identity(cfg)
	if err != nil {
		return err
	}
	pending := pendingPath(cfg)
	check := func(key ed25519.PrivateKey) error {
		return env.client(cfg, enrolment.AgentID, machineID, key).Heartbeat(ctx)
	}
	if _, statErr := os.Stat(pending); statErr == nil {
		recovered, err := recoverPending(env, cfg, current, check)
		if err != nil || recovered {
			return err
		}
	}
	newKey, err := state.CreateKey(pending)
	if err != nil {
		return err
	}
	if err := env.client(cfg, enrolment.AgentID, machineID, current).RotateKey(ctx, state.PublicKey(newKey)); err != nil {
		var ae *client.APIError
		if errors.As(err, &ae) && ae.Status < 500 && ae.Status != http.StatusTooManyRequests {
			os.Remove(pending) // refused: the current key is still the only one
			return fmt.Errorf("the platform refused the key rotation: %w", err)
		}
		return fmt.Errorf("the rotation may or may not have happened (%w); run rotate-key again to settle it", err)
	}
	if err := check(newKey); err != nil {
		return fmt.Errorf("the platform rotated the key but the new key was not confirmed (%w); run rotate-key again to settle it", err)
	}
	if err := os.Rename(pending, cfg.KeyPath); err != nil {
		return err
	}
	env.Log.Info("key rotated; the old key is gone", "agent_id", enrolment.AgentID, "public_key", state.PublicKey(newKey))
	return nil
}

// recoverPending settles a leftover pending key. It returns true when that finished the job (the
// pending key was promoted) and false when a fresh rotation should go on.
func recoverPending(env Env, cfg config.Config, current ed25519.PrivateKey, check func(ed25519.PrivateKey) error) (bool, error) {
	pending := pendingPath(cfg)
	pendingKey, err := state.LoadKey(pending)
	if err != nil {
		return false, fmt.Errorf("a pending key from an earlier rotation is unreadable: %w", err)
	}
	err = check(current)
	if err == nil { // the earlier request never took effect
		os.Remove(pending)
		return false, nil
	}
	var ae *client.APIError
	if !errors.As(err, &ae) || ae.Code != "invalid_signature" {
		return false, fmt.Errorf("could not settle the pending key: %w", err)
	}
	if err := check(pendingKey); err != nil {
		return false, fmt.Errorf("neither the current nor the pending key is accepted; enrol this host again with a new token: %w", err)
	}
	if err := os.Rename(pending, cfg.KeyPath); err != nil {
		return false, err
	}
	env.Log.Info("an earlier rotation had reached the platform; its key is now the agent key")
	return true, nil
}

// housekeeping runs at start and then daily: it rotates a key older than keyMaxAge (OPS-9) and
// prunes settled journal entries older than journalMaxAge (OPS-7). Failures are logged and retried
// at the next round.
func housekeeping(ctx context.Context, env Env, cfg config.Config, j *journal.Journal) {
	for {
		if fi, err := os.Stat(cfg.KeyPath); err == nil && time.Since(fi.ModTime()) > keyMaxAge {
			env.Log.Info("the agent key is older than its age limit; rotating it", "limit", keyMaxAge.String())
			// Not cut short by a stop: a rotation stopped half-way leaves a pending key for the next start.
			rctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), rotateTimeout)
			err := RotateKey(rctx, env, cfg)
			cancel()
			if err != nil {
				env.Log.Warn("key rotation failed; trying again at the next round", "error", err.Error())
			}
		}
		if n, err := j.Prune(time.Now().Add(-journalMaxAge)); err != nil {
			env.Log.Warn("journal prune failed", "error", err.Error())
		} else if n > 0 {
			env.Log.Info("pruned the journal", "entries", n)
		}
		// Real time, not the client's clock: a test clock that jumps a day per sleep would skew signed requests.
		select {
		case <-ctx.Done():
			return
		case <-time.After(housekeepingEvery):
		}
	}
}

// stopBudget is the longest a stop can take: a rotation, the task grace and the final report,
// counted one after the other to leave room.
func stopBudget() time.Duration { return rotateTimeout + shutdownGrace + flushTimeout }
