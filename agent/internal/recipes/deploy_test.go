package recipes

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const deployUnit = "shiso-job-deploy-acme.service"

// jobHost is a server whose deploy job answers a request when it is started.
type jobHost struct {
	folder  string
	state   string
	journal []string // entries as journald gives them
	starts  int
	lines   func(id string) []string
	refuse  error
}

func (h *jobHost) say(run string, lines ...string) {
	for _, l := range lines {
		b, _ := json.Marshal(map[string]string{"__CURSOR": fmt.Sprintf("c%d", len(h.journal)+1), "MESSAGE": l, "_SYSTEMD_UNIT": deployUnit, "_SYSTEMD_INVOCATION_ID": run, "_TRANSPORT": "stdout"})
		h.journal = append(h.journal, string(b))
	}
}

func (h *jobHost) ServiceAction(_ context.Context, verb, unit string) error {
	if verb != "start" || unit != deployUnit {
		return fmt.Errorf("%s %s", verb, unit)
	}
	if h.refuse != nil {
		return h.refuse
	}
	h.starts++
	raw, err := os.ReadFile(filepath.Join(h.folder, "request.json"))
	os.Remove(filepath.Join(h.folder, "request.json"))
	var r struct{ ID string }
	json.Unmarshal(raw, &r)
	if err != nil {
		h.say(fmt.Sprint("run", h.starts), `{"v":1,"event":"done"}`)
		return nil
	}
	h.say(fmt.Sprint("run", h.starts), h.lines(r.ID)...)
	return nil
}

func (h *jobHost) SystemdShow(context.Context, string, ...string) (string, error) {
	return "ActiveState=" + h.state + "\nDescription=SHISO deploy to odoo-17.service: environment 41\n", nil
}

func (h *jobHost) JournalRead(_ context.Context, _, cursor string, _, _ int64, limit int) ([]byte, bool, error) {
	from := 0
	if cursor == "" {
		from = max(0, len(h.journal)-limit)
	} else {
		fmt.Sscanf(cursor, "c%d", &from)
	}
	to := min(len(h.journal), from+limit)
	return []byte(strings.Join(h.journal[from:to], "\n") + "\n"), to < len(h.journal), nil
}

func newJobHost(t *testing.T) *jobHost {
	return &jobHost{folder: t.TempDir(), state: "inactive", lines: func(id string) []string {
		return []string{`{"v":1,"event":"started","id":"` + id + `"}`, `{"v":1,"event":"part","n":1,"key":"result","value":"checked"}`,
			`{"v":1,"event":"part","n":2,"key":"shared","value":"service:a.service"}`, `{"v":1,"event":"done","parts":2}`}
	}}
}

func check(h *jobHost) (map[string]any, error) {
	return CheckDeploy(context.Background(), h, deployUnit, h.folder, 300*time.Millisecond, time.Millisecond)
}

func (h *jobHost) empty(t *testing.T) {
	t.Helper()
	if left, _ := os.ReadDir(h.folder); len(left) > 0 {
		t.Errorf("left in the request folder: %v", left)
	}
}

func TestACheckIsAskedAndAnswered(t *testing.T) {
	h := newJobHost(t)
	h.say("run0", `{"v":1,"event":"started","id":"old"}`, `{"v":1,"event":"done"}`)
	for range 2 {
		got, err := check(h)
		if err != nil || got["result"] != "checked" || fmt.Sprint(got["shared"]) != "[service:a.service]" || fmt.Sprint(got["changed"]) != "[]" {
			t.Fatalf("%v %v", got, err)
		}
	}
	h.empty(t)
}

func TestARefusalSaysNothingAboutWhoShares(t *testing.T) {
	h := newJobHost(t)
	h.lines = func(id string) []string {
		return []string{`{"v":1,"event":"started","id":"` + id + `"}`, `{"v":1,"event":"part","n":1,"key":"result","value":"refused"}`,
			`{"v":1,"event":"part","n":2,"key":"reason","value":"it runs as root"}`, `{"v":1,"event":"done","parts":2}`}
	}
	if got, err := check(h); err != nil || fmt.Sprint(got) != "map[reason:it runs as root result:refused]" {
		t.Errorf("%v %v", got, err)
	}
}

func TestACheckWhileTheJobIsBusy(t *testing.T) {
	h := newJobHost(t)
	h.state = "active"
	if got, err := check(h); err != nil || got["result"] != "busy" || h.starts != 0 {
		t.Errorf("%v %v, %d starts", got, err, h.starts)
	}
	h.state = "inactive"
	checking.Store(deployUnit, true)
	if got, err := check(h); err != nil || got["result"] != "busy" || h.starts != 0 {
		t.Errorf("another check of the same unit: %v %v", got, err)
	}
	checking.Delete(deployUnit)
	checking.Store("shiso-job-deploy-other.service", true)
	if got, err := check(h); err != nil || got["result"] != "checked" {
		t.Errorf("a check of another unit: %v %v", got, err)
	}
	checking.Delete("shiso-job-deploy-other.service")
	h.empty(t)
}

func TestACheckWithoutAWholeAnswer(t *testing.T) {
	for what, lines := range map[string][]string{
		"nothing":          {},
		"another's":        {`{"v":1,"event":"started","id":"ffffffffffffffffffffffffffffffff"}`, `{"v":1,"event":"done"}`},
		"no end":           {"START", `{"v":1,"event":"part","n":1,"key":"result","value":"checked"}`},
		"a gap":            {"START", `{"v":1,"event":"part","n":2,"key":"result","value":"checked"}`, `{"v":1,"event":"done","parts":2}`},
		"it refused":       {"START", `{"v":1,"event":"failed","error":"bad_state"}`},
		"no result in it":  {"START", `{"v":1,"event":"part","n":1,"key":"release","value":"x"}`, `{"v":1,"event":"done","parts":1}`},
		"an unknown word":  {"START", `{"v":1,"event":"part","n":1,"key":"result","value":"fine"}`, `{"v":1,"event":"done","parts":1}`},
		"it did not begin": {`{"v":1,"event":"failed","error":"bad_list"}`},
	} {
		h := newJobHost(t)
		h.lines = func(id string) []string {
			var all []string
			for _, l := range lines {
				all = append(all, strings.Replace(l, "START", `{"v":1,"event":"started","id":"`+id+`"}`, 1))
			}
			return all
		}
		if got, err := check(h); err == nil {
			t.Errorf("%s: %v", what, got)
		} else if strings.HasPrefix(what, "it ") && !strings.Contains(err.Error(), "bad_") {
			t.Errorf("%s: %v does not say why", what, err)
		}
		h.empty(t)
	}
	h := newJobHost(t)
	h.refuse = errors.New("refused")
	if _, err := check(h); err == nil {
		t.Error("the helper did not start it")
	}
	h.empty(t)
}
