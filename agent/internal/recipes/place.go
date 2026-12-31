package recipes

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/place"
)

// StartPlace leaves the request for the place job of one environment, starts it, and answers which run it is and where
// in the journal its output begins. When a start fails and the job can be running all the same, the answer has may_run.
// When it was refused, it has the word for it in error.
func StartPlace(ctx context.Context, h JobHost, unit, folder string, r place.Request, wait, poll time.Duration) (map[string]any, error) {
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
	path := filepath.Join(folder, place.RequestFile)
	if err := errors.Join(os.WriteFile(path+".new", []byte(r.Text()), 0o644), os.Chmod(path+".new", 0o644), os.Rename(path+".new", path)); err != nil {
		return nil, err
	}
	failed := func(err error) (map[string]any, error) {
		if p, unknown := properties(ctx, h, unit); unknown != nil || running(p) {
			return map[string]any{"may_run": true}, err
		}
		return refused(err), err
	}
	if err := h.ServiceAction(ctx, "start", unit); err != nil {
		return failed(err)
	}
	deadline := time.Now().Add(wait)
	for ended := 0; ; {
		p, err := properties(ctx, h, unit) // before the journal: the lines are written before the unit ends
		if err != nil {
			return failed(err)
		}
		run, at, word, err := begun(ctx, h, unit, cursor, r.ID)
		if err != nil {
			return failed(err)
		}
		if run != "" {
			return map[string]any{"result": "started", "invocation_id": run, "cursor": at}, nil
		}
		if word != "" {
			return failed(&refusal{word, fmt.Errorf("the job refused to start: %s", word)})
		}
		if !running(p) {
			ended++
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

// begun looks for the run that answers this request, or for a run that could not even read one. at is the cursor of
// its first line: the one from before the start is empty when the journal has nothing of the unit yet.
func begun(ctx context.Context, h JobHost, unit, cursor, id string) (run, at, word string, err error) {
	_, err = read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
		g := deploy.Gather{ID: id}
		_, refused := g.Add(o.text)
		var failed deploy.Failed
		switch {
		case errors.As(refused, &failed):
			word = string(failed)
		case refused == nil && run == "":
			run, at = o.run, o.cursor
		}
		return true
	})
	return run, at, word, err
}

// PlaceStatus says how one run is doing. It reads the whole output of the run after its first line each time, so the
// cursor stays there.
func PlaceStatus(ctx context.Context, h JobHost, unit, run, cursor string, poll time.Duration) (map[string]any, error) {
	for ended := 0; ; {
		p, err := properties(ctx, h, unit) // before the journal: the end line is written before the unit ends
		if err != nil {
			return nil, err
		}
		var lines []string
		later := false
		if _, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
			if o.run != run {
				later = len(lines) > 0
				return !later
			}
			lines = append(lines, o.text)
			return true
		}); err != nil {
			return nil, err
		}
		out := map[string]any{"invocation_id": run, "cursor": cursor}
		if describePlace(out, run, lines) {
			return out, nil
		}
		if !running(p) {
			ended++
		}
		if later || ended >= polls {
			out["state"], out["error"] = "failed", "ended_without_result"
			if limit := limits[p["Result"]]; limit != "" && !later {
				out["error"] = limit
			}
			return out, nil
		}
		if ended == 0 {
			out["state"] = "running"
			return out, nil
		}
		select {
		case <-time.After(poll):
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
}

// describePlace adds what the whole answer of a run says; false while there is none. The first line, which only named
// the request, lies before the cursor: it is told to the reader again.
func describePlace(out map[string]any, run string, lines []string) bool {
	var started bytes.Buffer
	deploy.Output{W: &started}.Start(run)
	g := deploy.Gather{ID: run}
	for _, line := range append([]string{strings.TrimSuffix(started.String(), "\n")}, lines...) {
		ended, err := g.Add(line)
		if err != nil {
			return false // not a whole answer of this job's
		}
		if ended {
			return placed(out, g.Result)
		}
	}
	return false
}

func placed(out map[string]any, r deploy.Result) bool {
	one := func(key string) string {
		if len(r[key]) == 1 {
			return r[key][0]
		}
		return ""
	}
	switch result := one("result"); result {
	case place.Placed, place.AlreadyThere:
		out["state"], out["result"] = "done", result
	case place.Refused:
		out["state"], out["error"] = "failed", one("reason")
		if folder := one("folder"); folder != "" {
			out["folder"] = folder
		}
	default:
		return false
	}
	if names := r[deploy.Releases]; len(names) > 0 { // none: the job did not look, or there is none
		list := []any{}
		for _, name := range names {
			list = append(list, name)
		}
		out["releases"] = list
	}
	return true
}
