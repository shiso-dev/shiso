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
	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
	"github.com/shiso-dev/shiso/agent/internal/jobs/transfer"
)

// transferUser is the user of an environment's transfer job; the tests have no such user.
var transferUser = transfer.User

// SendBackup starts a transfer that sends a finished backup. The backup is marked in marks, the request folder of its
// backup job, so that no backup run removes it meanwhile. The mark goes only when the start certainly failed; the
// next backup clears it once the transfer job is at rest (ClearSendingMarks).
func SendBackup(ctx context.Context, h JobHost, unit, folder, marks string, r transfer.Request, values func(context.Context) (map[string]string, error), wait, poll time.Duration) (map[string]any, error) {
	unmark, err := markSending(marks, r.Send.Backup)
	if err != nil {
		return nil, err
	}
	out, err := StartTransfer(ctx, h, unit, folder, r, values, wait, poll)
	if err != nil && out["may_run"] != true {
		err = errors.Join(err, unmark())
	}
	return out, err
}

// CancelTransfer asks one run to stop: an empty file in its request folder, as CancelBackup leaves one.
func CancelTransfer(ctx context.Context, h JobHost, unit, run, folder string) (map[string]any, error) {
	environment, _ := transfer.EnvironmentOf(unit)
	if err := isTransferJob(ctx, h, unit, environment); err != nil {
		return nil, err
	}
	if err := request(folder, "cancel-", run); err != nil {
		return nil, err
	}
	return map[string]any{"result": "asked"}, nil
}

// isTransferJob: only the job that was made for this environment is asked anything.
func isTransferJob(ctx context.Context, h JobHost, unit string, environment int64) error {
	text, err := h.SystemdShow(ctx, unit, "User")
	if err != nil {
		return err
	}
	if !slices.Contains(strings.Split(text, "\n"), "User="+transferUser(environment)) {
		return &refusal{notAllowed, errors.New("the job is not allowed on this server")}
	}
	return nil
}

// StartTransfer leaves the request for the transfer job, starts it, hands it the storage's login when it is S3, and
// answers which run it is and where in the journal its output begins. values asks SHISO for them.
func StartTransfer(ctx context.Context, h JobHost, unit, folder string, r transfer.Request, values func(context.Context) (map[string]string, error), wait, poll time.Duration) (map[string]any, error) {
	if err := isTransferJob(ctx, h, unit, r.Environment); err != nil {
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
	var login map[string]string
	if names := r.SecretNames(); names != nil {
		if login, err = values(ctx); err != nil {
			return nil, err
		}
		if !slices.Equal(slices.Sorted(maps.Keys(login)), names) {
			return nil, errors.New("SHISO gave other values than the job takes")
		}
	}
	path := filepath.Join(folder, transfer.RequestFile)
	// The job is another user: the folder lets in only the agent and the job's group.
	if err := errors.Join(os.WriteFile(path+".new", []byte(r.Text()), 0o644), os.Chmod(path+".new", 0o644), os.Rename(path+".new", path)); err != nil {
		return nil, err
	}

	ctx, cancel := context.WithCancel(ctx)
	started, given := make(chan error, 2), make(chan struct{})
	defer func() { // the socket is gone before the answer, also when the job wanted nothing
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
		if login == nil {
			begin(ctx)
		} else if err := secrets.Give(ctx, folder, transferUser(r.Environment), login, begin); err != nil {
			started <- err // read only when there was no start; without its values the job says so itself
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
		if _, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
			l, ok := transfer.ParseLine(o.text)
			if ok && l.Event == "started" && l.ID == r.ID {
				first = o
			}
			return first.run == ""
		}); err != nil {
			return failed(err)
		}
		if !running(p) {
			ended++
			if first.run != "" {
				cancel() // it will not ask for its values any more
			}
		}
		if first.run != "" {
			select {
			case <-given:
			case <-ctx.Done():
			default:
				first.run = ""
			}
			if first.run != "" {
				return map[string]any{"result": "started", "invocation_id": first.run, "cursor": first.cursor}, nil
			}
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

// TransferStatus says how one run is doing, from its output after the cursor. Only the job's own last line is a result.
func TransferStatus(ctx context.Context, h JobHost, unit, run, cursor string, poll time.Duration) (map[string]any, error) {
	for ended := 0; ; {
		p, err := properties(ctx, h, unit) // before the journal: the end line is written before the unit ends
		if err != nil {
			return nil, err
		}
		var end transfer.Line
		later := false
		if _, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
			if o.run != run {
				later = true
				return false
			}
			if l, ok := transfer.ParseLine(o.text); ok && l.Event != "started" {
				end = l
				return false
			}
			cursor = o.cursor
			return true
		}); err != nil {
			return nil, err
		}
		if !running(p) {
			ended++
		}
		out := map[string]any{"invocation_id": run, "cursor": cursor, "state": "running"}
		switch {
		case end.Event == "tested":
			out["state"] = "done"
			if end.Until != "" {
				out["until"] = end.Until
			}
		case end.Event == "stored":
			out["state"], out["snapshot"] = "done", end.Snapshot
		case end.Event == "failed":
			out["state"], out["error"] = "failed", end.Error
			if end.Code != "" {
				out["code"] = end.Code
			}
		case later || ended >= polls:
			out["state"], out["error"] = "failed", "ended_without_result"
			if limit := limits[p["Result"]]; limit != "" && !later {
				out["error"] = limit
			}
		case ended > 0: // the journal can be a moment behind the unit
			select {
			case <-time.After(poll):
				continue
			case <-ctx.Done():
				return nil, ctx.Err()
			}
		}
		return out, nil
	}
}
