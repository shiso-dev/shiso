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

// errReplaced: the name belongs to another container than the one the helper acted on.
var errReplaced = errors.New("the container was replaced; ask again")

// Service restarts, starts or stops one adopted systemd unit or one adopted container, with the
// same steps for each core.service.* recipe: read the state, act, wait until the state is the one
// asked for (polling, with a deadline: no sleeps by guess), read it again, report.
//
// target is {"unit": name} or {"container": name}. action is "restart", "start" or "stop". answers
// says whether Odoo answers now; nil when the host has no probe for it, and the output then says so.
func Service(ctx context.Context, h blocks.Host, action string, target map[string]any, wait, poll time.Duration, answers func(context.Context) bool) (map[string]any, error) {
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
	acted := "" // the container the helper acted on; the state of another one says nothing
	state := func() (blocks.State, error) {
		m, err := blocks.Call(ctx, h, read, args)
		if err != nil {
			return blocks.State{}, err
		}
		id, _ := m["id"].(string)
		if acted != "" && id != acted {
			return blocks.State{}, errReplaced
		}
		return blocks.State{Active: m["active"].(bool), Settled: m["settled"].(bool), Raw: m["state"].(string), Since: m["since"].(string), ID: id}, nil
	}

	before, err := state()
	if err != nil {
		return nil, fmt.Errorf("cannot read the state before: %w", err)
	}
	out["before"] = before.Map()

	if kind == "docker" && before.Raw == "paused" {
		out["after"] = before.Map()
		return out, errors.New("the container is paused outside SHISO; nothing was done")
	}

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
	done, err := blocks.Call(ctx, h, kind+"."+verb, args)
	if err != nil {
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
	if acted, _ = done["id"].(string); acted == "" {
		acted = before.ID
	}

	wantActive := verb != "stop"
	after, err := waitFor(ctx, state, wantActive, verb == "restart", before.Since, answers, wait, poll)
	out["after"] = after.Map()
	if err != nil {
		return out, err
	}
	out["result"] = result
	if wantActive && answers != nil {
		out["check"] = "Odoo answers"
	} else if wantActive {
		out["check"] = "running; not checked that Odoo answers"
	}
	return out, nil
}

// settledPolls is how many polls in a row must agree before the state counts: running with the same
// start time (an Odoo that starts and dies at once was not started), or settled and stopped (right
// after the request the unit can still read as stopped).
const settledPolls = 3

// waitFor polls until the service is settled in the wanted state and, when answers is given, until
// Odoo answers too, all within one limit. After a restart the state must also have a new Since:
// right after the request the old, running state can still be read.
func waitFor(ctx context.Context, state func() (blocks.State, error), wantActive, newStart bool, oldSince string, answers func(context.Context) bool, wait, poll time.Duration) (blocks.State, error) {
	limit, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	tick := time.NewTicker(poll)
	defer tick.Stop()
	var last blocks.State
	running, stopped := 0, 0 // polls in a row
	for {
		s, err := state()
		switch {
		case errors.Is(err, errReplaced):
			return blocks.State{}, err // the state of the container that has the name now is not known
		case err != nil:
			running, stopped = 0, 0
		case s.Settled && !s.Active:
			running, stopped = 0, stopped+1
		case s.Settled && s.Active && running > 0 && s.Since == last.Since:
			running, stopped = running+1, 0
		case s.Settled && s.Active && (!newStart || s.Since != oldSince):
			running, stopped = 1, 0
		default:
			running, stopped = 0, 0
		}
		if err == nil {
			last = s
		}
		switch {
		case !wantActive && stopped > 0:
			return last, nil
		case wantActive && stopped >= settledPolls:
			return last, fmt.Errorf("it did not start; its state is %s", last.Raw)
		case wantActive && running >= settledPolls && answers == nil:
			return last, nil
		case wantActive && running >= settledPolls && answers(limit):
			// the answer counts only for the start that was seen
			if s, err := state(); err == nil && s.Settled && s.Active && s.Since == last.Since {
				return s, nil
			}
		}
		select {
		case <-tick.C:
		case <-limit.Done():
			if ctx.Err() != nil {
				return last, ctx.Err()
			}
			if answers != nil && running >= settledPolls {
				return last, fmt.Errorf("it runs, but Odoo did not answer in %d s", int(wait.Seconds()))
			}
			return last, fmt.Errorf("it did not reach the wanted state in %s; its state is %s", wait, last.Raw)
		}
	}
}
