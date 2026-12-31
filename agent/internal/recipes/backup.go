package recipes

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
	"github.com/shiso-dev/shiso/agent/internal/jobs/transfer"
)

// A backup runs for hours in a unit of its own, so no task waits for it. One starts it and says which
// run that is, others ask how that run is doing. Nothing is kept in the agent: the journal has the
// job's output, so a restart of the agent loses nothing.

// JobHost is what the backup recipes call. helper.Client is one.
type JobHost interface {
	ServiceAction(ctx context.Context, verb, unit string) error
	SystemdShow(ctx context.Context, unit string, properties ...string) (string, error)
	JournalRead(ctx context.Context, unit, cursor string, since, until int64, limit int) (data []byte, more bool, err error)
}

// MemoryHost can also say how much memory the next run of a job may have.
type MemoryHost interface {
	JobHost
	JobMemory(ctx context.Context, unit string, mb int) (set, limit int, err error)
}

// output is one line that a run of the job wrote. The run is journald's word, not the job's.
type output struct {
	cursor, run, text string
}

// read calls each with every line the job's runs wrote after the cursor, or with the last ones when
// there is none, until each answers false. It returns the cursor of the last entry it saw.
func read(ctx context.Context, h JobHost, unit, cursor string, limit int, each func(output) bool) (string, error) {
	for {
		data, more, err := h.JournalRead(ctx, unit, cursor, 0, 0, limit)
		if err != nil {
			return cursor, err
		}
		before := cursor
		for _, l := range strings.Split(string(data), "\n") {
			var e struct {
				Cursor    string `json:"__CURSOR"`
				Message   any    `json:"MESSAGE"` // no string when it is not text
				Unit      string `json:"_SYSTEMD_UNIT"`
				Run       string `json:"_SYSTEMD_INVOCATION_ID"`
				Transport string `json:"_TRANSPORT"`
			}
			if json.Unmarshal([]byte(l), &e) != nil || e.Cursor == "" {
				continue
			}
			cursor = e.Cursor
			// systemd's own messages about the unit are in the same journal.
			if text, ok := e.Message.(string); ok && e.Unit == unit && e.Run != "" && e.Transport == "stdout" && !each(output{e.Cursor, e.Run, text}) {
				return cursor, nil
			}
		}
		if !more {
			return cursor, nil
		}
		if cursor == before {
			return cursor, errors.New("the journal has an entry that is too long")
		}
	}
}

func properties(ctx context.Context, h JobHost, unit string) (map[string]string, error) {
	text, err := h.SystemdShow(ctx, unit, "Description", "ActiveState", "Result", "ExecMainStatus")
	if err != nil {
		return nil, err
	}
	m := map[string]string{}
	for _, line := range strings.Split(text, "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			m[k] = v
		}
	}
	return m, nil
}

func running(p map[string]string) bool {
	return p["ActiveState"] != "inactive" && p["ActiveState"] != "failed"
}

// refusal is a start that did nothing, with SHISO's word for why.
type refusal struct {
	word string
	err  error
}

func (r *refusal) Error() string { return r.err.Error() }
func (r *refusal) Unwrap() error { return r.err }

// notAllowed is the word for a job that the server's administrator has not allowed for this service.
const notAllowed = "job_not_allowed"

// refused is what a failed start answers beside its message: the word, when there is one.
func refused(err error) map[string]any {
	var r *refusal
	var h *helper.Error
	switch {
	case errors.As(err, &r):
		return map[string]any{"error": r.word}
	case errors.As(err, &h) && h.Code == helper.CodeRefused && strings.HasPrefix(h.Message, helper.UnitNotAllowed):
		return map[string]any{"error": notAllowed}
	}
	return nil
}

// owned: SHISO holds the lease of this service, so only a job made for it may be touched.
func owned(ctx context.Context, h JobHost, unit, service string) (map[string]string, error) {
	p, err := properties(ctx, h, unit)
	if err == nil && !strings.HasPrefix(p["Description"], jobs.Owner(service)) {
		err = &refusal{notAllowed, errors.New("the job is not allowed on this server, or belongs to another service than the task's resource")}
	}
	return p, err
}

// limits are the ends that systemd made, by its word for them.
var limits = map[string]string{"timeout": "time_limit", "oom-kill": "memory_limit"}

// stoppedAs are the errors of a run whose time was up: systemd ends all its processes at once, and the job can see one
// of the others end before it gets the signal itself.
var stoppedAs = []string{"stopped", "dump_failed", "database_error", "fence_lost"}

const polls = 3 // how often a unit that has ended may still have nothing in the journal

// StartBackup starts the job and answers which run it is and where in the journal its output begins.
// While a run is on, a start changes nothing and answers with that one. remove is a finished backup that
// the run shall delete before it looks at the space, "" for none; the order goes into folder, as in
// CancelBackup, and counts for this run only: a start that failed takes it back. When a start fails and the job can be running all the same,
// the answer has may_run: then nobody may take the service for free. When it was refused, the answer has the word for it in error.
// memory is how many MB the run may use, nil when SHISO does not say; the answer has what was set and the unit's own limit. A helper
// from before that leaves the unit as it is, and the answer says so: that is never more than the unit allows.
func StartBackup(ctx context.Context, h MemoryHost, unit, service, folder, remove string, memory *int, wait, poll time.Duration) (map[string]any, error) {
	if remove != "" && !backup.IsFinished(remove) {
		return nil, fmt.Errorf("remove is not the name of a backup")
	}
	p, err := owned(ctx, h, unit, service)
	if err != nil {
		return refused(err), err
	}
	if running(p) {
		var last output
		_, err := read(ctx, h, unit, "", helper.MaxLogLines, func(o output) bool {
			if l, ok := backup.ParseLine(o.text); ok && l.Event == "started" && l.InvocationID == o.run {
				last = o
			}
			return true
		})
		if err != nil || last.run == "" {
			return nil, errors.Join(errors.New("a backup is running and its output cannot be read"), err)
		}
		return map[string]any{"result": "already_running", "invocation_id": last.run, "cursor": last.cursor}, nil
	}
	cursor, err := read(ctx, h, unit, "", 1, func(output) bool { return true })
	if err != nil {
		return nil, err
	}
	given := map[string]any{}
	if memory != nil {
		var old *helper.Error
		set, limit, err := h.JobMemory(ctx, unit, *memory)
		switch {
		case errors.As(err, &old) && old.Code == helper.CodeRefused && old.Message == helper.UnknownType:
			given["memory_error"] = "helper_too_old"
		case err != nil:
			return refused(err), err
		default:
			given["memory_mb"], given["memory_limit_mb"] = set, limit
		}
	}
<<<<<<< refs/heads/bk2c
	// A transfer that was cut off left its mark, which would keep that backup for ever.
	if m := environmentOfBackup.FindStringSubmatch(unit); m != nil {
		n, _ := strconv.ParseInt(m[1], 10, 64)
		if err := ClearSendingMarks(ctx, h, transfer.Unit(n), folder); err != nil {
			return refused(err), err
		}
	}
=======
>>>>>>> refs/remotes/public/development
	if err := request(folder, "remove-", remove); err != nil {
		return nil, err
	}
	// The order must not wait for a later run, which may be one by hand.
	notStarted := func(err error) (map[string]any, error) {
		return refused(err), errors.Join(err, request(folder, "remove-", ""))
	}
	failed := func(err error) (map[string]any, error) {
		if p, unknown := properties(ctx, h, unit); unknown != nil || running(p) {
			return map[string]any{"may_run": true}, err
		}
		return notStarted(err)
	}
	if err := h.ServiceAction(ctx, "start", unit); err != nil {
		return failed(err)
	}
	deadline := time.Now().Add(wait)
	for ended := 0; ; {
		var first output
		var line backup.Line
		if _, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
			l, ok := backup.ParseLine(o.text)
			if ok && (l.Event == "failed" || l.Event == "started" && l.InvocationID == o.run) {
				first, line = o, l
			}
			return first.run == ""
		}); err != nil {
			return failed(err)
		}
		if line.Event == "started" {
			given["result"], given["invocation_id"], given["cursor"] = "started", first.run, first.cursor
			return given, nil
		}
		if line.Event == "failed" { // it did not even begin
			return notStarted(&refusal{line.Error, fmt.Errorf("the job refused to start: %s", line.Error)})
		}
		if p, err = properties(ctx, h, unit); err == nil && !running(p) {
			ended++
		}
		if ended >= polls && time.Now().After(deadline) || time.Now().After(deadline.Add(wait)) {
			return failed(fmt.Errorf("the job did not start (%s, exit status %s)", p["Result"], p["ExecMainStatus"]))
		}
		select {
		case <-time.After(poll):
		case <-ctx.Done():
			return map[string]any{"may_run": true}, ctx.Err()
		}
	}
}

// BackupStatus says how one run is doing, from its output after the cursor. Only the job's own last line
// is a result: systemd forgets a unit that ended well, and then reads the same as for one that never ran.
// Result and the exit status only explain a failure. When the unit has run again since, the answer names
// that run as well, and where its output begins.
func BackupStatus(ctx context.Context, h JobHost, unit, run, cursor string, poll time.Duration) (map[string]any, error) {
	last := backup.Line{}
	for ended := 0; ; {
		p, err := properties(ctx, h, unit) // before the journal: the end line is written before the unit ends
		if err != nil {
			return nil, err
		}
		end, later := false, output{}
		seen, err := read(ctx, h, unit, cursor, helper.MaxLogLines, func(o output) bool {
			if o.run != run {
				later = o
				return false
			}
			cursor = o.cursor
			if l, ok := backup.ParseLine(o.text); !end && ok && l.Event != "started" {
				last, end = l, l.Event != "progress"
			}
			return true
		})
		if err != nil {
			return nil, err
		}
		if !end && later.run == "" { // over the entries that are not the job's
			cursor = seen
		}
		if !running(p) {
			ended++
		}
		out := map[string]any{"invocation_id": run, "cursor": cursor}
		if later.run != "" {
			out["other_run"], out["other_cursor"] = later.run, later.cursor
		}
		switch {
		case end:
			out["state"] = last.Event
			for n := 0; last.Event == "failed" && running(p) && n < polls; n++ { // systemd says why when the unit has ended
				select {
				case <-time.After(poll):
				case <-ctx.Done():
					return nil, ctx.Err()
				}
				if p, err = properties(ctx, h, unit); err != nil {
					return nil, err
				}
			}
			// At the memory limit the kernel ends any of the job's processes, so any error can come of it.
			if limit := limits[p["Result"]]; limit != "" && last.Event == "failed" &&
				(limit == "memory_limit" || slices.Contains(stoppedAs, last.Error)) {
				last.Error = limit
			}
		case later.run != "" || ended >= polls:
			out["state"], last.Error = "failed", "ended_without_result"
			if limit := limits[p["Result"]]; limit != "" && later.run == "" {
				last.Error = limit
			}
		case ended == 0:
			out["state"] = "running"
		default: // the journal can be a moment behind the unit
			select {
			case <-time.After(poll):
				continue
			case <-ctx.Done():
				return nil, ctx.Err()
			}
		}
		describe(out, last)
		return out, nil
	}
}

// describe adds what a line says. Every value was checked when the line was read.
func describe(out map[string]any, l backup.Line) {
	for k, v := range map[string]string{"phase": l.Phase, "backup": l.Backup, "manifest_sha256": l.ManifestSHA256, "error": l.Error} {
		if v != "" {
			out[k] = v
		}
	}
	for k, v := range map[string]int64{"attempt": int64(l.Attempt), "files": int64(l.Files), "files_total": int64(l.FilesTotal), "bytes": l.Bytes,
		"bytes_total": l.BytesTotal, "missing": int64(l.Missing), "damaged": int64(l.Damaged), "left_out": int64(l.LeftOut), "postgres_major": int64(l.PostgresMajor), "removed": int64(l.Removed)} {
		if v != 0 {
			out[k] = v
		}
	}
	if l.Complete != nil {
		out["complete"] = *l.Complete
	}
	if s := l.Subscription; s != nil {
		out["enterprise"] = *s.Enterprise
		for k, v := range map[string]string{"enterprise_until": s.Until, "enterprise_reason": s.Reason, "odoo_checked_at": s.CheckedAt, "odoo_id_sha256": s.OdooID} {
			if v != "" {
				out[k] = v
			}
		}
	}
}

// CancelBackup asks one run to stop at its next safe point: an empty file in the folder that the job
// reads and the agent owns. The run is in the name, so a late request cannot hit the next run.
func CancelBackup(ctx context.Context, h JobHost, unit, service, run, folder string) (map[string]any, error) {
	if _, err := owned(ctx, h, unit, service); err != nil {
		return nil, err
	}
	if err := request(folder, "cancel-", run); err != nil {
		return nil, err
	}
	return map[string]any{"result": "asked"}, nil
}

// request leaves the empty file kind+name for the job, instead of every older one of that kind. Without a
// name it only takes the older ones away.
func request(folder, kind, name string) error {
	old, _ := filepath.Glob(filepath.Join(folder, kind+"*"))
	for _, f := range old {
		if err := os.Remove(f); err != nil {
			return err
		}
	}
	if name == "" {
		return nil
	}
	return os.WriteFile(filepath.Join(folder, kind+name), nil, 0o640)
}
