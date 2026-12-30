package recipes

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// checking holds the units that are asked now: each has one request file.
var checking sync.Map

// jobAnswer turns the lines of a run into the output of the task, or says why they are none.
type jobAnswer func(deploy.Result) (map[string]any, error, error)

// CheckDeploy leaves a request for the deploy job of one environment, starts it, and reads its answer from the
// journal to its end. The job changes nothing for it. While the job does something else, the answer is "busy".
func CheckDeploy(ctx context.Context, h JobHost, unit, folder string, wait, poll time.Duration) (map[string]any, error) {
	return askJob(ctx, h, unit, folder, wait, poll, 0, deploy.NewCheck, asOutput)
}

// askJob asks a job through its request file. patience is how long the helper may stay away: a setup restarts it.
func askJob(ctx context.Context, h JobHost, unit, folder string, wait, poll, patience time.Duration, request func(id string) string, out jobAnswer) (map[string]any, error) {
	busy := map[string]any{"result": "busy"}
	if _, asked := checking.LoadOrStore(unit, true); asked {
		return busy, nil
	}
	defer checking.Delete(unit)
	p, err := properties(ctx, h, unit)
	if err != nil {
		return nil, err
	}
	if running(p) {
		return busy, nil
	}
	cursor, err := read(ctx, h, unit, "", 1, func(output) bool { return true })
	if err != nil {
		return nil, err
	}
	random := make([]byte, 16)
	rand.Read(random) // never fails
	id := hex.EncodeToString(random)
	file := filepath.Join(folder, deploy.RequestFile)
	defer os.Remove(file) // the job has taken it, but for one that did not start
	if err := errors.Join(os.WriteFile(file+".new", []byte(request(id)), 0o600), os.Rename(file+".new", file)); err != nil {
		return nil, err
	}
	if err := h.ServiceAction(ctx, "start", unit); err != nil {
		return nil, err
	}
	deadline := time.Now().Add(wait)
	for ended, away := 0, (time.Time{}); ; {
		p, err := properties(ctx, h, unit) // before the journal: the last line is written before the unit ends
		var answer map[string]any
		var why error
		if err == nil {
			answer, why, err = answerTo(ctx, h, unit, cursor, id, out)
		}
		if answer != nil {
			return answer, err
		}
		if err != nil {
			if away.IsZero() {
				away = time.Now()
			}
			if time.Since(away) >= patience {
				return nil, err
			}
		} else if away = (time.Time{}); !running(p) {
			if _, err := os.Lstat(file); err == nil && ended == 0 { // it was running already when it was started, without our request
				if err := h.ServiceAction(ctx, "start", unit); err != nil {
					return nil, err
				}
			}
			ended++
		}
		if ended >= polls || time.Now().After(deadline) {
			return nil, errors.Join(fmt.Errorf("no answer from the job %s (%s, exit status %s)", unit, p["Result"], p["ExecMainStatus"]), why, err)
		}
		select {
		case <-time.After(poll):
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
}

// answerTo looks for the run that answers this request. Without a whole answer yet it gives nil, and why.
func answerTo(ctx context.Context, h JobHost, unit, cursor, id string, out jobAnswer) (answer map[string]any, why, err error) {
	var runs []string
	lines := map[string][]string{}
	if _, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
		if !slices.Contains(runs, o.run) {
			runs = append(runs, o.run)
		}
		lines[o.run] = append(lines[o.run], o.text)
		return true
	}); err != nil {
		return nil, nil, err
	}
	for _, run := range runs {
		g := deploy.Gather{ID: id}
		for i, text := range lines[run] {
			ended, err := g.Add(text)
			if err != nil {
				if why = err; i > 0 {
					return nil, nil, err // our run, and what it said is no answer
				}
				break
			}
			if ended {
				return out(g.Result)
			}
		}
	}
	return nil, why, nil
}

func asOutput(r deploy.Result) (map[string]any, error, error) {
	if result := r["result"]; len(result) != 1 || result[0] != "checked" && result[0] != "refused" || (result[0] == "refused") != (len(r["reason"]) == 1) {
		return nil, nil, errors.New("the answer of the deploy job has no result")
	}
	out := map[string]any{}
	for k, values := range r {
		if !slices.Contains(deploy.Lists, k) {
			out[k] = values[0]
		}
	}
	if out["result"] == "refused" {
		return out, nil, nil // an empty list would say that nothing is shared
	}
	for _, k := range deploy.Lists {
		list := []any{}
		for _, v := range r[k] {
			list = append(list, v)
		}
		out[k] = list
	}
	return out, nil, nil
}
