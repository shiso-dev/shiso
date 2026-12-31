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
	return askJob(ctx, h, unit, folder, question{text: deploy.NewCheck, mode: 0o600, read: asOutput}, wait, poll)
}

// question is what one of the jobs that only answer is asked: the text of the request for an ID, who besides the agent
// may read its file, and what the answer has to be.
type question struct {
	text func(id string) string
	mode os.FileMode
	read jobAnswer
	// stays: the job cannot delete the request, so a request that is still there says nothing until the journal had time.
	stays bool
	// patience is how long the helper may stay away: a setup restarts it.
	patience time.Duration
}

// askJob leaves a request, starts the unit, waits, and gathers the lines that answer this request.
func askJob(ctx context.Context, h JobHost, unit, folder string, q question, wait, poll time.Duration) (map[string]any, error) {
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
	request := filepath.Join(folder, deploy.RequestFile)
	defer os.Remove(request) // the deploy job has taken it already, the facts job cannot
	if err := leave(request, q.text(id), q.mode); err != nil {
		return nil, err
	}
	if err := h.ServiceAction(ctx, "start", unit); err != nil {
		return nil, err
	}
	deadline := time.Now().Add(wait)
	again, at := true, 0 // one more start, after this many looks at a unit that has ended
	if q.stays {
		at = polls - 1
	}
	for ended, away := 0, (time.Time{}); ; {
		p, err := properties(ctx, h, unit) // before the journal: the last line is written before the unit ends
		var answer map[string]any
		var why error
		started := false
		if err == nil {
			answer, started, why, err = answerTo(ctx, h, unit, cursor, id, q.read)
		}
		if answer != nil {
			return answer, err
		}
		if err != nil {
			if away.IsZero() {
				away = time.Now()
			}
			if time.Since(away) >= q.patience {
				return nil, err
			}
		} else if away = (time.Time{}); !running(p) {
			if _, err := os.Lstat(request); err == nil && again && ended == at && !started { // it was running already when it was started, without our request
				if err := h.ServiceAction(ctx, "start", unit); err != nil {
					return nil, err
				}
				again = false
				if q.stays {
					ended = -1 // the run that has our request gets its time too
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

// answerTo looks for the run that answers this request. Without a whole answer yet it gives nil, and why. started says
// that a run has taken it.
func answerTo(ctx context.Context, h JobHost, unit, cursor, id string, as jobAnswer) (answer map[string]any, started bool, why, err error) {
	var runs []string
	lines := map[string][]string{}
	if _, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
		if !slices.Contains(runs, o.run) {
			runs = append(runs, o.run)
		}
		lines[o.run] = append(lines[o.run], o.text)
		return true
	}); err != nil {
		return nil, false, nil, err
	}
	for _, run := range runs {
		g := deploy.Gather{ID: id}
		for i, text := range lines[run] {
			ended, err := g.Add(text)
			if err != nil {
				if why = err; i > 0 {
					return nil, true, nil, err // our run, and what it said is no answer
				}
				break
			}
			started = true
			if ended {
				answer, why, err = as(g.Result)
				return answer, true, why, err
			}
		}
	}
	return nil, started, why, nil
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
