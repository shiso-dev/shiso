package recipes

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

const factsUnit = "shiso-job-facts-e41.service"

// factsHost is a server whose facts job answers what stands in the request, and leaves the request where it is.
type factsHost struct {
	*jobHost
	asked []string
	mode  os.FileMode
	late  bool // the journal shows the lines of a run one question late
	hide  bool
}

func (h *factsHost) JournalRead(ctx context.Context, unit, cursor string, since, until int64, limit int) ([]byte, bool, error) {
	if h.hide {
		h.hide = false
		return nil, false, nil
	}
	return h.jobHost.JournalRead(ctx, unit, cursor, since, until, limit)
}

func (h *factsHost) ServiceAction(_ context.Context, verb, unit string) error {
	if verb != "start" || unit != factsUnit {
		return fmt.Errorf("%s %s", verb, unit)
	}
	if h.refuse != nil {
		return h.refuse
	}
	h.starts++
	h.hide = h.late
	path := filepath.Join(h.folder, "request.json")
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	info, _ := os.Stat(path)
	h.asked, h.mode = append(h.asked, string(raw)), info.Mode().Perm()
	var r struct{ ID string }
	json.Unmarshal(raw, &r)
	for _, l := range h.lines(r.ID) {
		b, _ := json.Marshal(map[string]string{"__CURSOR": fmt.Sprintf("c%d", len(h.journal)+1), "MESSAGE": l, "_SYSTEMD_UNIT": factsUnit,
			"_SYSTEMD_INVOCATION_ID": fmt.Sprint("run", h.starts), "_TRANSPORT": "stdout"})
		h.journal = append(h.journal, string(b))
	}
	return nil
}

func answer(pairs ...string) func(string) []string {
	return func(id string) []string {
		lines := []string{`{"v":1,"event":"started","id":"` + id + `"}`}
		for i := 0; i < len(pairs); i += 2 {
			lines = append(lines, fmt.Sprintf(`{"v":1,"event":"part","n":%d,"key":%q,"value":%q}`, i/2+1, pairs[i], pairs[i+1]))
		}
		return append(lines, fmt.Sprintf(`{"v":1,"event":"done","parts":%d}`, len(pairs)/2))
	}
}

func newFactsHost(t *testing.T) *factsHost {
	h := &factsHost{jobHost: newJobHost(t)}
	h.lines = answer("result", "facts", "environment", "41", "version", "20.0", "next", "prod/web", "folders", "/a", "folders", "/b",
		"modules", "prod/sale,installed,20.0,0")
	return h
}

func facts(h *factsHost, question, from string) (map[string]any, error) {
	return ReadFacts(context.Background(), h, factsUnit, h.folder, question, from, 300*time.Millisecond, time.Millisecond)
}

func TestFactsAreAskedAsADeployCheckIs(t *testing.T) {
	h := newFactsHost(t)
	out, err := facts(h, "modules", "prod/sale")
	want := map[string]any{"result": "facts", "environment": "41", "version": "20.0", "next": "prod/web",
		"folders": []any{"/a", "/b"}, "modules": []any{"prod/sale,installed,20.0,0"}}
	if err != nil || !reflect.DeepEqual(out, want) {
		t.Fatalf("%v %v", out, err)
	}
	if h.starts != 1 || h.mode != 0o644 || !strings.Contains(h.asked[0], `"request":"modules","from":"prod/sale","version":1}`) {
		t.Errorf("%d starts, mode %o: %s", h.starts, h.mode, h.asked)
	}
	h.empty(t) // the agent takes its request away: the job cannot
}

func TestARefusedQuestionSaysWhy(t *testing.T) {
	h := newFactsHost(t)
	h.lines = answer("result", "refused", "reason", "module 2 of database prod cannot be used", "environment", "41")
	out, err := facts(h, "modules", "")
	if err != nil || out["result"] != "refused" || out["modules"] != nil || out["reason"] == nil {
		t.Errorf("%v %v", out, err)
	}
}

func TestAnAnswerThatIsNotOfThisJobIsNone(t *testing.T) {
	for what, lines := range map[string]func(string) []string{
		"another environment": answer("result", "facts", "environment", "42", "version", "20.0"),
		"a check":             answer("result", "checked", "environment", "41"),
		"a key of a check":    answer("result", "facts", "environment", "41", "shared", "service:x"),
		"the job failed": func(id string) []string {
			return []string{`{"v":1,"event":"started","id":"` + id + `"}`, `{"v":1,"event":"failed","error":"time_limit"}`}
		},
	} {
		h := newFactsHost(t)
		h.lines = lines
		if out, err := facts(h, "modules", ""); err == nil || out != nil {
			t.Errorf("%s: %v", what, out)
		}
		h.empty(t)
	}
}

// A person reads which job ended: the facts job, not the deploy job.
func TestAFactsJobThatFailsSaysItsOwnName(t *testing.T) {
	for what, lines := range map[string][]string{
		"the facts job ended: python_failed":       {`{"v":1,"event":"failed","error":"python_failed"}`},
		"the answer of the facts job is not whole": {`{"v":1,"event":"part","n":7,"key":"version","value":"x"}`},
	} {
		h := newFactsHost(t)
		h.lines = func(id string) []string {
			return append([]string{`{"v":1,"event":"started","id":"` + id + `"}`}, lines...)
		}
		if _, err := facts(h, "modules", ""); err == nil || !strings.Contains(err.Error(), what) || strings.Contains(err.Error(), "deploy job") {
			t.Errorf("%v, want %q", err, what)
		}
	}
}

// The request stays where it is while the job runs: a run that answers it is not started twice.
func TestAFactsJobThatStoppedHalfwayIsNotStartedAgain(t *testing.T) {
	h := newFactsHost(t)
	h.lines = func(id string) []string { return []string{`{"v":1,"event":"started","id":"` + id + `"}`} }
	if _, err := facts(h, "modules", ""); err == nil || h.starts != 1 {
		t.Errorf("%d starts: %v", h.starts, err)
	}
}

// Until the setup makes the unit, the helper refuses it.
func TestAServerWithoutTheFactsUnitIsNotSetUp(t *testing.T) {
	h := newFactsHost(t)
	h.refuse = &helper.Error{Code: helper.CodeRefused, Message: helper.UnitNotAllowed}
	out, err := facts(h, "modules", "")
	if out["error"] != notAllowed || err == nil || !strings.Contains(err.Error(), "not set up for it") {
		t.Errorf("%v %v", out, err)
	}
	h.empty(t)
}

func TestALateJournalDoesNotStartTheFactsJobAgain(t *testing.T) {
	h := newFactsHost(t)
	h.late = true
	if out, err := facts(h, "modules", ""); err != nil || out["result"] != "facts" || h.starts != 1 {
		t.Errorf("%d starts: %v %v", h.starts, out, err)
	}
}
