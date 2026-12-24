package recipes

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

const (
	job    = "shiso-job-backup-acme.service"
	runA   = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	runB   = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
	doneAs = `{"v":1,"event":"done","attempt":1,"files":3,"bytes":36,"complete":true,"backup":"20261223T101634Z-cgkwdxpx","manifest_sha256":"08258c65f7e6c0605849022375352655db9ed310f354be0966fae572e0e30e7a"}`
)

func started(run string) string {
	return `{"v":1,"event":"started","invocation_id":"` + run + `"}`
}

// unitHost is a job's unit and its journal. A cursor is the number of the entry.
type unitHost struct {
	owner, state, result string
	entries              []map[string]any
	page                 int    // entries per reply, 0: all
	late                 int    // so many reads do not show the last entry yet
	ends                 string // the result it ends with after the next look at it
	onStart              func(*unitHost)
	verbs                []string
}

func (h *unitHost) say(unit, run string, lines ...string) {
	for _, l := range lines {
		h.entries = append(h.entries, map[string]any{"__CURSOR": strconv.Itoa(len(h.entries) + 1), "MESSAGE": l,
			"_SYSTEMD_UNIT": unit, "_SYSTEMD_INVOCATION_ID": run, "_TRANSPORT": "stdout"})
	}
}

func (h *unitHost) ServiceAction(_ context.Context, verb, unit string) error {
	h.verbs = append(h.verbs, verb+" "+unit)
	if h.onStart != nil {
		h.onStart(h)
	}
	return nil
}

func (h *unitHost) SystemdShow(context.Context, string, ...string) (string, error) {
	defer func() {
		if h.ends != "" {
			h.state, h.result = "failed", h.ends
		}
	}()
	return fmt.Sprintf("Description=SHISO backup of %s: database prod\nActiveState=%s\nResult=%s\nExecMainStatus=0\n", h.owner, h.state, h.result), nil
}

func (h *unitHost) JournalRead(_ context.Context, _, cursor string, _, _ int64, limit int) ([]byte, bool, error) {
	list, more := h.entries, false
	if h.late > 0 {
		h.late--
		list = list[:len(list)-1]
	}
	if cursor != "" {
		n, _ := strconv.Atoi(cursor)
		list = list[min(n, len(list)):]
		if h.page > 0 && len(list) > h.page {
			list, more = list[:h.page], true
		}
	} else if len(list) > limit {
		list = list[len(list)-limit:]
	}
	var b strings.Builder
	for _, e := range list {
		answered := map[string]any{} // only what the helper asks journalctl for
		for k, v := range e {
			if strings.HasPrefix(k, "__") || slices.Contains(strings.Split(helper.JournalFields, ","), k) {
				answered[k] = v
			}
		}
		j, _ := json.Marshal(answered)
		b.Write(append(j, '\n'))
	}
	return []byte(b.String()), more, nil
}

func newUnit() *unitHost {
	return &unitHost{owner: "odoo.service", state: "inactive", result: "success"}
}

func start(h *unitHost) (map[string]any, error) {
	return StartBackup(context.Background(), h, job, "odoo.service", 200*time.Millisecond, time.Millisecond)
}

func status(h *unitHost, run, cursor string) map[string]any {
	m, err := BackupStatus(context.Background(), h, job, run, cursor, time.Millisecond)
	if err != nil {
		return map[string]any{"state": "error: " + err.Error()}
	}
	return m
}

// Two runs in a row, the first over before anybody looks: each start names its own run.
func TestEachStartNamesItsOwnRun(t *testing.T) {
	h := newUnit() // the journal is empty before the first
	for _, run := range []string{runA, runB} {
		h.onStart = func(h *unitHost) {
			h.entries = append(h.entries, map[string]any{"__CURSOR": strconv.Itoa(len(h.entries) + 1), "MESSAGE": "Starting...", "_SYSTEMD_UNIT": "init.scope", "_TRANSPORT": "journal"})
			h.say(job, run, started(run), doneAs)
		}
		out, err := start(h)
		if err != nil || out["invocation_id"] != run || out["result"] != "started" {
			t.Fatalf("%v %v", out, err)
		}
		if s := status(h, run, out["cursor"].(string)); s["state"] != "done" || s["complete"] != true || s["files"] != int64(3) || s["manifest_sha256"] == nil {
			t.Errorf("%v", s)
		}
	}
}

func TestASecondStartChangesNothing(t *testing.T) {
	h := newUnit()
	h.say(job, runA, started(runA), doneAs)
	h.say(job, runB, started(runB), `{"v":1,"event":"progress","phase":"copy","files":1,"files_total":9}`)
	h.state = "active"
	out, err := start(h)
	if err != nil || out["result"] != "already_running" || out["invocation_id"] != runB || len(h.verbs) != 0 {
		t.Fatalf("%v %v, asked for %v", out, err, h.verbs)
	}
	if s := status(h, runB, out["cursor"].(string)); s["state"] != "running" || s["phase"] != "copy" || s["files_total"] != int64(9) {
		t.Errorf("%v", s)
	}
}

// The job can write its last line before systemd has said why the unit ends.
func TestTheReasonOfAUnitThatIsStillEnding(t *testing.T) {
	for word, want := range map[string]string{"oom-kill": "memory_limit", "exit-code": "fence_lost"} {
		h := newUnit()
		h.say(job, runA, started(runA), `{"v":1,"event":"failed","error":"fence_lost"}`)
		h.state, h.ends = "deactivating", word
		if s := status(h, runA, "1"); s["state"] != "failed" || s["error"] != want {
			t.Errorf("%s: %v", word, s)
		}
	}
	h := newUnit() // one that never ends does not hold up the answer
	h.say(job, runA, started(runA), `{"v":1,"event":"failed","error":"fence_lost"}`)
	h.state = "deactivating"
	if s := status(h, runA, "1"); s["state"] != "failed" || s["error"] != "fence_lost" {
		t.Errorf("%v", s)
	}
}

func TestAStartThatDoesNotWork(t *testing.T) {
	h := newUnit()
	h.onStart = func(h *unitHost) { h.say(job, runA, `{"v":1,"event":"failed","error":"template_outdated"}`) }
	if out, err := start(h); err == nil || !strings.Contains(err.Error(), "template_outdated") {
		t.Errorf("refused by the job: %v %v", out, err)
	}
	h = newUnit()
	h.onStart = func(h *unitHost) { h.state, h.result = "failed", "exit-code" }
	if out, err := start(h); err == nil || !strings.Contains(err.Error(), "exit-code") {
		t.Errorf("no output at all: %v %v", out, err)
	}
	h = newUnit()
	h.owner = "odoo-other.service" // SHISO holds the lease of another service
	if out, err := start(h); err == nil || len(h.verbs) != 0 {
		t.Errorf("the job of another service: %v %v %v", out, err, h.verbs)
	}
}

// Only the job's own last line, of this run, is a result.
func TestWhatIsNotAResult(t *testing.T) {
	notComplete := strings.NewReplacer(`"done"`, `"not_complete"`, "true", "false", `"files":3`, `"files":3,"missing":1`, "cgkwdxpx", "cgkwdxpx.not-complete").Replace(doneAs)
	for name, c := range map[string]struct {
		lines       []string
		unit, run   string
		state       string // of the unit
		result      string
		want, error string
	}{
		"done":                    {lines: []string{doneAs}, want: "done"},
		"not complete":            {lines: []string{notComplete}, want: "not_complete"},
		"failed":                  {lines: []string{`{"v":1,"event":"failed","error":"storage_full"}`}, want: "failed", error: "storage_full"},
		"forgotten unit":          {want: "failed", error: "ended_without_result"},
		"of an older run":         {lines: []string{doneAs}, run: runB, want: "failed", error: "ended_without_result"},
		"of another unit":         {lines: []string{doneAs}, unit: "odoo.service", want: "failed", error: "ended_without_result"},
		"done, no complete":       {lines: []string{strings.Replace(doneAs, `"complete":true,`, "", 1)}, want: "failed", error: "ended_without_result"},
		"done, not whole":         {lines: []string{strings.Replace(doneAs, "true", "false", 1)}, want: "failed", error: "ended_without_result"},
		"done, without a table":   {lines: []string{strings.Replace(doneAs, `"files":3`, `"files":3,"left_out":1`, 1)}, want: "failed", error: "ended_without_result"},
		"done, unknown field":     {lines: []string{strings.Replace(doneAs, `"v":1`, `"v":1,"x":1`, 1)}, want: "failed", error: "ended_without_result"},
		"done, bad name":          {lines: []string{strings.Replace(doneAs, "cgkwdxpx", "../../etc", 1)}, want: "failed", error: "ended_without_result"},
		"too long":                {lines: []string{doneAs + strings.Repeat(" ", 3000)}, want: "failed", error: "ended_without_result"},
		"text as error":           {lines: []string{`{"v":1,"event":"failed","error":"password=x"}`}, want: "failed", error: "ended_without_result"},
		"time limit, no line":     {state: "failed", result: "timeout", want: "failed", error: "time_limit"},
		"time limit, one line":    {lines: []string{`{"v":1,"event":"failed","error":"stopped"}`}, state: "failed", result: "timeout", want: "failed", error: "time_limit"},
		"memory limit, no line":   {state: "failed", result: "oom-kill", want: "failed", error: "memory_limit"},
		"memory limit, the dump":  {lines: []string{`{"v":1,"event":"failed","error":"dump_failed"}`}, state: "failed", result: "oom-kill", want: "failed", error: "memory_limit"},
		"memory limit, the lock":  {lines: []string{`{"v":1,"event":"failed","error":"fence_lost"}`}, state: "failed", result: "oom-kill", want: "failed", error: "memory_limit"},
		"time limit, a full disk": {lines: []string{`{"v":1,"event":"failed","error":"storage_full"}`}, state: "failed", result: "timeout", want: "failed", error: "storage_full"},
		"another failure":         {lines: []string{`{"v":1,"event":"failed","error":"dump_failed"}`}, state: "failed", result: "exit-code", want: "failed", error: "dump_failed"},
		"still running":           {state: "active", want: "running"},
		"a later run is on":       {lines: []string{started(runB)}, run: runB, state: "active", want: "failed", error: "ended_without_result"},
	} {
		h := newUnit()
		h.say(job, runA, started(runA))
		if c.unit == "" {
			c.unit = job
		}
		if c.run == "" {
			c.run = runA
		}
		if c.state != "" {
			h.state = c.state
		}
		h.result = c.result
		h.say(c.unit, c.run, c.lines...)
		s := status(h, runA, "1")
		if got, _ := s["error"].(string); s["state"] != c.want || got != c.error {
			t.Errorf("%s: %v", name, s)
		}
		if b, _ := json.Marshal(s); strings.Contains(string(b), "password") || strings.Contains(string(b), "etc") {
			t.Errorf("%s: shown as it was: %s", name, b)
		}
	}
}

// Six hours of progress are more than one reply holds, and the result is at their end; and the journal
// can be a moment behind the unit.
func TestTheResultIsFoundBehindALongJournal(t *testing.T) {
	h := newUnit()
	h.say(job, runA, started(runA))
	for i := range 50 {
		h.say(job, runA, fmt.Sprintf(`{"v":1,"event":"progress","phase":"copy","files":%d}`, i+1))
	}
	h.say(job, runA, doneAs)
	h.page, h.late = 7, 1
	if s := status(h, runA, "1"); s["state"] != "done" {
		t.Errorf("%v", s)
	}
}

func TestCancelIsForOneRun(t *testing.T) {
	dir := t.TempDir()
	h := newUnit()
	os.WriteFile(filepath.Join(dir, "cancel-"+runB), nil, 0o600)
	if _, err := CancelBackup(context.Background(), h, job, "odoo.service", runA, dir); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "cancel-"+runA)); err != nil {
		t.Error(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "cancel-"+runB)); err == nil {
		t.Error("the request for an earlier run is still there")
	}
	h.owner = "odoo-other.service"
	if _, err := CancelBackup(context.Background(), h, job, "odoo.service", runB, dir); err == nil {
		t.Error("the job of another service was cancelled")
	}
}
