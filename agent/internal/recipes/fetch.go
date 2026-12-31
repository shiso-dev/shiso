package recipes

import (
	"context"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
)

// fetchUser is the user of an environment's fetch job; the tests have no such user.
var fetchUser = fetch.User

// StartFetch leaves the request for the fetch job of one environment, starts it, hands it the keys that it asks for,
// and answers which run it is and where in the journal its output begins. keys asks SHISO, and only when a repository of
// the request needs one. When a start fails and the job can be running all the same, the answer has may_run. When it
// was refused, it has the word for it in error.
func StartFetch(ctx context.Context, h JobHost, unit, folder string, r fetch.Request, keys func(context.Context) (map[string]string, error), wait, poll time.Duration) (map[string]any, error) {
	user := fetchUser(r.Environment)
	text, err := h.SystemdShow(ctx, unit, "User")
	if err != nil {
		return refused(err), err
	}
	// SHISO holds the lease of this environment, so only the job made for it may be started.
	if !slices.Contains(strings.Split(text, "\n"), "User="+user) {
		err := &refusal{notAllowed, errors.New("the job is not allowed on this server, or belongs to another environment than the task's resource")}
		return refused(err), err
	}
	p, err := properties(ctx, h, unit)
	if err != nil {
		return nil, err
	}
	if running(p) {
		err := &refusal{"busy", errors.New("the job does something else")}
		return refused(err), err
	}
	cursor, err := read(ctx, h, unit, "", 1, func(output) bool { return true })
	if err != nil {
		return nil, err
	}
	var values map[string]string
	if names := fetch.KeyNames(r.Repositories); len(names) > 0 {
		if values, err = keys(ctx); err != nil {
			return nil, err
		}
		if !slices.Equal(slices.Sorted(maps.Keys(values)), slices.Sorted(slices.Values(names))) {
			return nil, errors.New("SHISO gave other keys than the request needs")
		}
	}
	if err := leave(filepath.Join(folder, fetch.RequestFile), r.Text(), 0o644); err != nil {
		return nil, err
	}

	ctx, cancel := context.WithCancel(ctx)
	started, given := make(chan error, 2), make(chan struct{})
	defer func() { // the socket is gone before the answer, also when the job wanted no keys
		cancel()
		<-given
	}()
	go func() {
		defer close(given)
		begin := func(ctx context.Context) error {
			err := h.ServiceAction(ctx, "start", unit)
			started <- err
			return err
		}
		if len(values) == 0 {
			begin(ctx)
		} else if err := secrets.Give(ctx, folder, user, values, begin); err != nil {
			started <- err // read only when there was no start; without its keys the job says so itself
		}
	}()
	failed := func(err error) (map[string]any, error) {
		if p, unknown := properties(ctx, h, unit); unknown != nil || running(p) {
			return map[string]any{"may_run": true}, err
		}
		return refused(err), err
	}
	if err := <-started; err != nil {
		return failed(err)
	}
	deadline := time.Now().Add(wait)
	for ended := 0; ; {
		p, err := properties(ctx, h, unit) // before the journal: the last line is written before the unit ends
		if err != nil {
			return failed(err)
		}
		var first output
		word, over := "", false
		if _, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
			l, ok := fetch.ParseLine(o.text)
			switch {
			case !ok:
			case first.run == "" && l.Event == "started" && l.ID == r.ID:
				first = o
			case first.run == "" && l.Event == "failed":
				word = l.Error // it could not even read the request
			case o.run == first.run && l.Event != "started":
				over = true
			}
			return true
		}); err != nil {
			return failed(err)
		}
		if !running(p) {
			ended++
		}
		if first.run != "" {
			select {
			case <-given:
				over = true
			default:
			}
			if over || ended > 0 {
				return map[string]any{"result": "started", "invocation_id": first.run, "cursor": first.cursor}, nil
			}
		} else if word != "" {
			return failed(&refusal{word, fmt.Errorf("the job refused to start: %s", word)})
		}
		if ended >= polls || time.Now().After(deadline) {
			return failed(fmt.Errorf("the job did not start (%s, exit status %s)", p["Result"], p["ExecMainStatus"]))
		}
		select {
		case <-time.After(poll):
		case <-ctx.Done():
			return map[string]any{"may_run": true}, ctx.Err()
		}
	}
}

// leave writes a request whole, with this mode whatever the agent's mask is. A job that is another user than the agent
// reads it with 0644: its folder lets in only the agent and the job's group.
func leave(path, text string, mode os.FileMode) error {
	return errors.Join(os.WriteFile(path+".new", []byte(text), mode), os.Chmod(path+".new", mode), os.Rename(path+".new", path))
}

// FetchStatus says how one run is doing, from its output after the cursor. Only the job's own last line is a result, as
// for a backup.
func FetchStatus(ctx context.Context, h JobHost, unit, run, cursor string, poll time.Duration) (map[string]any, error) {
	for ended := 0; ; {
		p, err := properties(ctx, h, unit) // before the journal: the end line is written before the unit ends
		if err != nil {
			return nil, err
		}
		var last fetch.Line
		later := false
		if _, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
			if later = o.run != run; later {
				return false
			}
			if l, ok := fetch.ParseLine(o.text); ok && l.Event != "started" && last.Event == "" {
				last = l
			} else if last.Event == "" {
				cursor = o.cursor
			}
			return true
		}); err != nil {
			return nil, err
		}
		if !running(p) {
			ended++
		}
		out := map[string]any{"invocation_id": run, "cursor": cursor, "state": last.Event}
		limit := limits[p["Result"]]
		switch {
		case last.Event == "failed" && last.Error == "failed" && running(p) && ended == 0:
			ended = -polls // systemd says why when the unit has ended; not longer than it takes the journal
		case last.Event == "failed" && limit != "" && !later && (last.Error == "failed" || last.Error == "stopped"):
			last.Error = limit
			return describeFetch(out, last), nil
		case last.Event != "" && ended >= 0:
			return describeFetch(out, last), nil
		case later || ended >= polls:
			out["state"], last.Error = "failed", "ended_without_result"
			if limit != "" && !later {
				last.Error = limit
			}
			return describeFetch(out, last), nil
		case ended == 0 && last.Event == "":
			out["state"] = "running"
			return out, nil
		case ended < 0:
			ended++
		}
		select {
		case <-time.After(poll):
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
}

// describeFetch adds what a line says. Every value was checked when the line was read.
func describeFetch(out map[string]any, l fetch.Line) map[string]any {
	for k, v := range map[string]string{"result": l.Result, "error": l.Error, "folder": l.Folder, "inner": l.Inner, "inner_name": l.InnerName} {
		if v != "" {
			out[k] = v
		}
	}
	for k, v := range map[string]int64{"files": int64(l.Files), "bytes": l.Bytes, "repository": int64(l.Repository)} {
		if v != 0 {
			out[k] = v
		}
	}
	return out
}
