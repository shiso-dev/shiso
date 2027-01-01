package agentcmd

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"runtime"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/config"
	"github.com/shiso-dev/shiso/agent/internal/journal"
	"github.com/shiso-dev/shiso/agent/internal/update"
)

// updates is the agent's side of an update (decision 0033): checking and staging, and the
// probation a freshly swapped agent starts in.
type updates struct {
	env    Env
	layout update.Layout
}

func (e Env) updates(cfg config.Config) updates {
	return updates{env: e, layout: update.Layout{StateDir: cfg.StateDir}}
}

func (e Env) hook(point string) error {
	if e.Hook == nil {
		return nil
	}
	return e.Hook(point)
}

// inProbation: the updater started this build and has not confirmed it yet. The agent then
// heartbeats but takes no work.
func (u updates) inProbation() bool {
	_, ok := u.layout.ProbationFor(u.env.Version)
	return ok
}

// onHeartbeat answers the updater after a successful signed heartbeat that reported this version.
func (u updates) onHeartbeat() {
	p, ok := u.layout.ProbationFor(u.env.Version)
	if !ok || u.env.hook("health") != nil {
		return
	}
	if err := u.layout.WriteHealth(p); err != nil {
		u.env.Log.Error("cannot write the health file for the updater", "error", err)
	}
}

// stager is nil when this build has no valid release key. With auto_update = "off" it only brings the program that
// comes with this version.
func (u updates) stager(cfg config.Config, j *journal.Journal) *update.Stager {
	switch {
	case u.env.ReleaseKey == nil:
		u.env.Log.Warn("update checks are off: this build has no valid release public key")
		return nil
	}
	if !cfg.AutoUpdate {
		u.env.Log.Info("update checks are off (auto_update = \"off\")")
	}
	layout := update.DefaultLayout(u.layout.StateDir)
	s := &update.Stager{
		Layout: layout, BaseURL: cfg.PlatformURL, HTTP: u.env.HTTP, Key: u.env.ReleaseKey, NextKey: u.env.NextReleaseKey, Version: u.env.Version,
		GOOS: runtime.GOOS, GOARCH: runtime.GOARCH, Log: u.env.Log,
		Hold: u.inProbation, NoUpdates: !cfg.AutoUpdate,
		// A task that was accepted or started is not left to a restart if it can be avoided.
		Busy: func() bool {
			open, err := j.Unsettled()
			for _, e := range open {
				if !e.Latest().State.Terminal() {
					return true
				}
			}
			return err != nil
		},
	}
	if u.env.Clock != nil {
		s.Sleep = u.env.Clock.Sleep
	}
	return s
}

// pause lets the time between two tries pass.
func pause(ctx context.Context, d time.Duration) error {
	select {
	case <-time.After(d):
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// ApplyUpdate is `shiso-agent apply-update`, run by shiso-agent-update.service as root. It
// returns an error (exit status 1) when the new release was rolled back, so that the unit shows
// as failed; a refusal is a normal answer and exits 0.
func ApplyUpdate(ctx context.Context, env Env, cfg config.Config, healthTimeout time.Duration) error {
	if os.Geteuid() != 0 {
		return &ExitError{ExitUsage, errors.New("apply-update must run as root (it is started by shiso-agent-update.service)")}
	}
	a := &update.Applier{
		Layout: update.DefaultLayout(cfg.StateDir), Key: env.ReleaseKey, NextKey: env.NextReleaseKey, Version: env.Version,
		GOOS: runtime.GOOS, GOARCH: runtime.GOARCH, Sys: update.Systemctl{}, HealthTimeout: healthTimeout, Log: env.Log,
	}
	res, err := a.ApplyWhenFree(ctx, pause)
	if err != nil {
		return err
	}
	env.Log.Info("update run finished", "outcome", res.Outcome, "version", res.Version, "reason", res.Reason)
	if res.Outcome == update.OutcomeRolledBack {
		return fmt.Errorf("version %s was rolled back (%s): %s", res.Version, res.Reason, res.Detail)
	}
	return nil
}

// JournalDump prints a journal file read-only, one task per line: the task, its type and
// resource, and its transitions as state#seq (with * once the platform acknowledged it). Used to
// compare a journal before and after an update.
func JournalDump(path string, w io.Writer) error {
	entries, version, err := journal.ReadAll(path)
	if err != nil {
		return err
	}
	fmt.Fprintf(w, "journal schema %d, %d tasks\n", version, len(entries))
	for _, e := range entries {
		var steps []string
		for _, t := range e.Transitions {
			mark := ""
			if t.Acked {
				mark = "*"
			}
			steps = append(steps, fmt.Sprintf("%s#%d%s", t.State, t.Seq, mark))
		}
		fmt.Fprintf(w, "%s %s %s gen=%d %s\n", e.TaskID, e.Type, e.Resource, e.Generation, strings.Join(steps, ","))
	}
	return nil
}
