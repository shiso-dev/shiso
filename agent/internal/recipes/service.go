// Package recipes holds the core recipes embedded in the signed agent. A core recipe runs only
// from its own `core.` task type; the platform cannot add to it or change a step.
package recipes

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/blocks"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// Service restarts, starts or stops one adopted systemd unit or one adopted container, with the
// same steps for each core.service.* recipe: read the state, act, wait until the state is the one
// asked for (polling, with a deadline: no sleeps by guess), read it again, report.
//
// target is {"unit": name} or {"container": name}. action is "restart", "start" or "stop".
func Service(ctx context.Context, h blocks.Host, action string, target map[string]any, wait, poll time.Duration) (map[string]any, error) {
	kind, name := "systemd", ""
	if u, ok := target["unit"].(string); ok {
		name = u
	} else if c, ok := target["container"].(string); ok {
		kind, name = "docker", c
	}
	key := map[string]string{"systemd": "unit", "docker": "container"}[kind]
	read := "systemd.show"
	if kind == "docker" {
		read = "docker.inspect"
	}
	args := map[string]any{key: name}
	out := map[string]any{"action": action, "target": name, "kind": kind}
	state := func() (blocks.State, error) {
		m, err := blocks.Call(ctx, h, read, args)
		if err != nil {
			return blocks.State{}, err
		}
		return blocks.State{Active: m["active"].(bool), Settled: m["settled"].(bool), Raw: m["state"].(string), Since: m["since"].(string)}, nil
	}

	before, err := state()
	if err != nil {
		return nil, fmt.Errorf("cannot read the state before: %w", err)
	}
	out["before"] = before.Map()

	verb, result := action, action+"ed"
	switch {
	case action == "restart" && !before.Active:
		verb, result = "start", "started (it was not running, so a restart is a start)"
	case action == "start" && before.Active:
		out["result"], out["after"] = "already running; nothing was done", before.Map()
		return out, nil
	case action == "stop" && !before.Active && before.Settled:
		out["result"], out["after"] = "already stopped; nothing was done", before.Map()
		return out, nil
	case action == "stop":
		result = "stopped"
	case action == "start":
		result = "started"
	}
	if _, err := blocks.Call(ctx, h, kind+"."+verb, args); err != nil {
		// The helper gives up on a slow Docker stop or restart after its own limit, but Docker may
		// still be doing it: for a container, judge by the real state, and keep the lease until read.
		var he *helper.Error
		if kind != "docker" || !errors.As(err, &he) || he.Code != helper.CodeUnavailable {
			after, _ := state()
			out["after"] = after.Map()
			return out, fmt.Errorf("%s was refused or failed: %w", verb, err)
		}
		out["action_error"] = err.Error()
	}

	wantActive := verb != "stop"
	after, err := waitFor(ctx, state, wantActive, verb == "restart", before.Since, wait, poll)
	out["after"] = after.Map()
	if err != nil {
		return out, err
	}
	out["result"] = result
	return out, nil
}

// settledFailures is how many polls in a row must read a settled, stopped state before a start or
// restart is called failed: right after the request the unit can still read as stopped.
const settledFailures = 3

// waitFor polls until the service is settled in the wanted state. After a restart the state must
// also have a new Since: right after the request the old, running state can still be read.
func waitFor(ctx context.Context, state func() (blocks.State, error), wantActive, newStart bool, oldSince string, wait, poll time.Duration) (blocks.State, error) {
	deadline := time.NewTimer(wait)
	defer deadline.Stop()
	tick := time.NewTicker(poll)
	defer tick.Stop()
	var last blocks.State
	stopped := 0 // consecutive polls that read a settled, stopped state while it should run
	for {
		if s, err := state(); err == nil {
			last = s
			if s.Settled && s.Active == wantActive && (!newStart || s.Since != oldSince) {
				return s, nil
			}
			if stopped++; !wantActive || !s.Settled || s.Active {
				stopped = 0
			}
			if stopped >= settledFailures {
				return s, fmt.Errorf("it did not start; its state is %s", s.Raw)
			}
		}
		select {
		case <-tick.C:
		case <-deadline.C:
			return last, fmt.Errorf("it did not reach the wanted state in %s; its state is %s", wait, last.Raw)
		case <-ctx.Done():
			return last, ctx.Err()
		}
	}
}
