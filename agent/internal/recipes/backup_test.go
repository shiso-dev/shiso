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
	answer               error // of the start
	verbs                []string
	memory               error // the answer to the memory of the next run
}

func (h *unitHost) JobMemory(_ context.Context, unit string, mb int) (int, int, error) {
	h.verbs = append(h.verbs, fmt.Sprintf("memory %d %s", mb, unit))
	return min(mb, 2048), 2048, h.memory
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
	return h.answer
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
	return startWith(h, "", "")
}

func startWith(h *unitHost, folder, remove string) (map[string]any, error) {
	return StartBackup(context.Background(), h, job, "odoo.service", folder, remove, nil, 200*time.Millisecond, time.Millisecond)
}

func startMemory(h *unitHost, folder, remove string, mb int) (map[string]any, error) {
	return StartBackup(context.Background(), h, job, "odoo.service", folder, remove, &mb, 200*time.Millisecond, time.Millisecond)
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

// The memory is asked for before every start, so neither the unit's own limit nor that of an earlier
// run counts, also after a restart of the server.
func TestTheMemoryIsSetBeforeEachStart(t *testing.T) {
	h := newUnit()
	h.onStart = func(h *unitHost) { h.say(job, runA, started(runA), doneAs) }
	for _, mb := range []int{1024, 4096} {
		h.verbs = nil
		out, err := startMemory(h, "", "", mb)
		if err != nil || out["memory_mb"] != min(mb, 2048) || out["memory_limit_mb"] != 2048 || out["memory_error"] != nil {
			t.Fatalf("%v %v", out, err)
		}
		if want := []string{fmt.Sprintf("memory %d %s", mb, job), "start " + job}; !slices.Equal(h.verbs, want) {
			t.Errorf("asked for %v, want %v", h.verbs, want)
		}
	}
	h.verbs = nil
	if out, err := start(h); err != nil || out["memory_mb"] != nil || !slices.Equal(h.verbs, []string{"start " + job}) { // a SHISO from before
		t.Errorf("%v %v, asked for %v", out, err, h.verbs)
	}
	h.verbs, h.state = nil, "active"
	if out, err := startMemory(h, "", "", 1024); err != nil || out["result"] != "already_running" || len(h.verbs) != 0 {
		t.Errorf("%v %v, a job that runs was changed: %v", out, err, h.verbs)
	}
}

func TestAnOlderHelperStartsWithTheUnitsOwnMemory(t *testing.T) {
	h := newUnit()
	h.memory = &helper.Error{Code: helper.CodeRefused, Message: helper.UnknownType}
	h.onStart = func(h *unitHost) { h.say(job, runA, started(runA)) }
	out, err := startMemory(h, "", "", 1024)
	if err != nil || out["result"] != "started" || out["memory_error"] != "helper_too_old" || out["memory_mb"] != nil {
		t.Errorf("%v %v", out, err)
	}
}

// Without the memory that SHISO asked for nothing starts, and no order is left for a later run.
func TestAMemoryThatIsRefusedStartsNothing(t *testing.T) {
	for word, answer := range map[any]error{ // 0 is a number like any other: the helper refuses it
		"job_not_allowed": &helper.Error{Code: helper.CodeRefused, Message: helper.UnitNotAllowed},
		nil:               &helper.Error{Code: helper.CodeUnavailable, Message: "cannot run systemctl"},
	} {
		h, dir := newUnit(), t.TempDir()
		h.memory = answer
		out, err := startMemory(h, dir, "20261223T101634Z-cgkwdxpx", 0)
		if err == nil || out["error"] != word || out["may_run"] != nil || slices.Contains(h.verbs, "start "+job) || len(orders(t, dir)) != 0 {
			t.Errorf("%v: %v %v, asked for %v", word, out, err, h.verbs)
		}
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

// SHISO shows the command that allows the job when it reads this word, so no sentence decides that.
func TestAStartThatWasRefusedSaysWhyInOneWord(t *testing.T) {
	for name, c := range map[string]struct {
		change func(*unitHost)
		want   any
	}{
		"no such job, or of another service": {func(h *unitHost) { h.owner = "odoo-other.service" }, "job_not_allowed"},
		"not allowed by the helper": {func(h *unitHost) {
			h.answer = &helper.Error{Code: helper.CodeRefused, Message: helper.UnitNotAllowed}
		}, "job_not_allowed"},
		"an alias": {func(h *unitHost) {
			h.answer = &helper.Error{Code: helper.CodeRefused, Message: helper.UnitNotAllowed + ": name the unit itself"}
		}, "job_not_allowed"},
		"closed by another job": {func(h *unitHost) {
			h.answer = &helper.Error{Code: helper.CodeRefused, Message: "closed: a job of SHISO's is changing this Odoo"}
		}, nil},
		"systemd does not answer": {func(h *unitHost) {
			h.answer = &helper.Error{Code: helper.CodeUnavailable, Message: "cannot run systemctl"}
		}, nil},
		"refused by the job": {func(h *unitHost) {
			h.onStart = func(h *unitHost) { h.say(job, runA, `{"v":1,"event":"failed","error":"template_outdated"}`) }
		}, "template_outdated"},
		"ended without a word": {func(h *unitHost) { h.onStart = func(h *unitHost) { h.state = "failed" } }, nil},
		"refused, but it runs": {func(h *unitHost) {
			h.answer = &helper.Error{Code: helper.CodeRefused, Message: helper.UnitNotAllowed}
			h.onStart = func(h *unitHost) { h.state = "active" }
		}, nil},
	} {
		h := newUnit()
		c.change(h)
		if out, err := start(h); err == nil || err.Error() == "" || out["error"] != c.want {
			t.Errorf("%s: %v %v", name, out, err)
		}
	}
}

// Whoever hears that a start failed may give the service back, so it says when the job can be running.
func TestAStartThatFailedSaysWhenTheJobMayRun(t *testing.T) {
	for name, c := range map[string]struct {
		state  string
		answer error
		want   any
	}{
		"runs without a word":       {state: "active", want: true},
		"the answer got lost":       {state: "activating", answer: errors.New("connection lost"), want: true},
		"ended without a word":      {state: "failed"},
		"refused and never running": {state: "inactive", answer: errors.New("refused")},
	} {
		h := newUnit()
		h.onStart = func(h *unitHost) { h.state = c.state }
		h.answer = c.answer
		if out, err := start(h); err == nil || out["may_run"] != c.want {
			t.Errorf("%s: %v %v", name, out, err)
		}
	}
}

const unknownBackup = "20261223T101634Z-cgkwdxpx"

func orders(t *testing.T, dir string) (names []string) {
	list, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range list {
		names = append(names, e.Name())
	}
	return names
}

// A run by hand would find the order of a start that failed, days later, and delete a backup that SHISO
// may know by then. It stays only when the run that it was for can be on.
func TestAStartThatFailedTakesItsOrderBack(t *testing.T) {
	for name, c := range map[string]struct {
		onStart func(*unitHost)
		answer  error
		want    int
	}{
		"refused by the server": {func(*unitHost) {}, errors.New("refused"), 0},
		"ended without a word":  {func(h *unitHost) { h.state = "failed" }, nil, 0},
		"refused by the job":    {func(h *unitHost) { h.say(job, runA, `{"v":1,"event":"failed","error":"template_outdated"}`) }, nil, 0},
		"runs without a word":   {func(h *unitHost) { h.state = "active" }, nil, 1},
	} {
		dir, h := t.TempDir(), newUnit()
		h.onStart, h.answer = c.onStart, c.answer
		if out, err := startWith(h, dir, unknownBackup); err == nil || len(orders(t, dir)) != c.want {
			t.Errorf("%s: %v %v, left: %v", name, out, err, orders(t, dir))
		}
	}
}

// An order to remove a backup is for the next run only.
func TestAStartLeavesOneOrderToRemove(t *testing.T) {
	dir := t.TempDir()
	os.WriteFile(filepath.Join(dir, "remove-20250101T000000Z-aaaaaaaa"), nil, 0o600)
	h := newUnit()
	h.onStart = func(h *unitHost) {
		if got := orders(t, dir); !slices.Equal(got, []string{"remove-" + unknownBackup}) {
			t.Errorf("the job finds %v", got)
		}
		h.say(job, runA, started(runA), doneAs)
	}
	if _, err := startWith(h, dir, unknownBackup); err != nil {
		t.Fatal(err)
	}
	h.onStart = func(h *unitHost) { h.say(job, runB, started(runB), doneAs) }
	if _, err := startWith(h, dir, ""); err != nil || len(orders(t, dir)) != 0 {
		t.Errorf("%v, left: %v", err, orders(t, dir))
	}
	h.state = "active" // a run that is on is somebody else's
	if out, err := startWith(h, dir, unknownBackup); err != nil || out["result"] != "already_running" || len(orders(t, dir)) != 0 {
		t.Errorf("%v %v, left: %v", out, err, orders(t, dir))
	}
	h.state, h.owner = "inactive", "odoo-other.service"
	if _, err := startWith(h, dir, unknownBackup); err == nil || len(orders(t, dir)) != 0 {
		t.Errorf("the job of another service: %v, left: %v", err, orders(t, dir))
	}
	h.owner = "odoo.service"
	for _, bad := range []string{"../x", "/etc", unknownBackup + "/..", ".partial-x", "being-sent"} {
		if _, err := startWith(h, dir, bad); err == nil || len(orders(t, dir)) != 0 {
			t.Errorf("%q: %v, left: %v", bad, err, orders(t, dir))
		}
	}
}

// Somebody started the job by hand after ours: the answer about ours names that run too.
func TestAnotherRunAfterOursIsNamed(t *testing.T) {
	h := newUnit()
	h.say(job, runA, started(runA), doneAs)
	h.say(job, runB, started(runB), `{"v":1,"event":"progress","phase":"copy"}`)
	h.state = "active"
	s := status(h, runA, "1")
	if s["state"] != "done" || s["other_run"] != runB || s["other_cursor"] != "3" || s["cursor"] != "2" {
		t.Errorf("%v", s)
	}
	if s = status(h, runB, "3"); s["state"] != "running" || s["other_run"] != nil {
		t.Errorf("%v", s)
	}
	h.page = 1
	if s = status(h, runA, "1"); s["state"] != "done" || s["other_run"] != runB {
		t.Errorf("one entry at a time: %v", s)
	}
}

func TestABackupThatWaitsIsNamed(t *testing.T) {
	h := newUnit()
	h.say(job, runA, started(runA), `{"v":1,"event":"failed","error":"unsent_backup_waiting","backup":"`+unknownBackup+`","removed":1}`)
	if s := status(h, runA, "1"); s["backup"] != unknownBackup || s["error"] != "unsent_backup_waiting" || s["removed"] != int64(1) {
		t.Errorf("%v", s)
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
		"time limit, the query":   {lines: []string{`{"v":1,"event":"failed","error":"database_error"}`}, state: "failed", result: "timeout", want: "failed", error: "time_limit"},
		"time limit, the lock":    {lines: []string{`{"v":1,"event":"failed","error":"fence_lost"}`}, state: "failed", result: "timeout", want: "failed", error: "time_limit"},
		"another failure, query":  {lines: []string{`{"v":1,"event":"failed","error":"database_error"}`}, state: "failed", result: "exit-code", want: "failed", error: "database_error"},
		"memory limit, no line":   {state: "failed", result: "oom-kill", want: "failed", error: "memory_limit"},
		"memory limit, the dump":  {lines: []string{`{"v":1,"event":"failed","error":"dump_failed"}`}, state: "failed", result: "oom-kill", want: "failed", error: "memory_limit"},
		"memory limit, the lock":  {lines: []string{`{"v":1,"event":"failed","error":"fence_lost"}`}, state: "failed", result: "oom-kill", want: "failed", error: "memory_limit"},
		"time limit, a full disk": {lines: []string{`{"v":1,"event":"failed","error":"storage_full"}`}, state: "failed", result: "timeout", want: "failed", error: "storage_full"},
		"another failure":         {lines: []string{`{"v":1,"event":"failed","error":"dump_failed"}`}, state: "failed", result: "exit-code", want: "failed", error: "dump_failed"},
		"still running":           {state: "active", want: "running"},
		"a later run is on":       {lines: []string{started(runB)}, run: runB, state: "active", want: "failed", error: "ended_without_result"},
		"text as a backup":        {lines: []string{`{"v":1,"event":"failed","error":"storage_full","backup":"password=x"}`}, want: "failed", error: "ended_without_result"},
		"text while it runs":      {lines: []string{`{"v":1,"event":"progress","manifest_sha256":"password=x"}`}, state: "active", want: "running"},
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

// What the last line says about Odoo's subscription goes on as it is; one of an older job has none.
func TestTheStatusSaysWhatOdooWroteAboutItsSubscription(t *testing.T) {
	const id = "08258c65f7e6c0605849022375352655db9ed310f354be0966fae572e0e30e7a"
	for more, want := range map[string]map[string]any{
		``:                     {},
		`,"enterprise":false}`: {"enterprise": false},
		`,"enterprise":true,"enterprise_until":"2027-03-12","enterprise_reason":"trial","odoo_checked_at":"2026-12-20T02:10:00Z","odoo_id_sha256":"` + id + `"}`: {
			"enterprise": true, "enterprise_until": "2027-03-12", "enterprise_reason": "trial", "odoo_checked_at": "2026-12-20T02:10:00Z", "odoo_id_sha256": id},
	} {
		h := newUnit()
		line := doneAs
		if more != "" {
			line = strings.TrimSuffix(doneAs, "}") + more
		}
		h.say(job, runA, started(runA), line)
		s := status(h, runA, "1")
		if s["state"] != "done" {
			t.Errorf("%s: %v", more, s)
		}
		for _, k := range []string{"enterprise", "enterprise_until", "enterprise_reason", "odoo_checked_at", "odoo_id_sha256"} {
			if s[k] != want[k] {
				t.Errorf("%s: %s is %v, want %v", more, k, s[k], want[k])
			}
		}
	}
}
