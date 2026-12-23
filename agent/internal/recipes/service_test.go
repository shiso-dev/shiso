package recipes

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/blocks"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// svc is a systemd unit that changes state when told, optionally failing to start.
type svc struct {
	active, failStart bool
	since             int
	calls             []string
	showErr           error
	actionErr         error // returned by ContainerAction after it did the work
}

func (s *svc) ServiceAction(_ context.Context, verb, unit string) error {
	s.calls = append(s.calls, verb+" "+unit)
	switch verb {
	case "stop":
		s.active = false
	case "start", "restart":
		s.active = !s.failStart
		if s.active {
			s.since++
		}
	}
	return nil
}
func (s *svc) ContainerAction(_ context.Context, verb, id string) error {
	n := len(s.calls)
	err := s.ServiceAction(context.Background(), verb, id)
	s.calls[n] = "container " + s.calls[n]
	if err == nil {
		err = s.actionErr
	}
	return err
}
func (s *svc) SystemdShow(context.Context, string, ...string) (string, error) {
	if s.showErr != nil {
		return "", s.showErr
	}
	a, sub := "inactive", "dead"
	if s.active {
		a, sub = "active", "running"
	} else if s.failStart {
		a, sub = "failed", "failed"
	}
	return fmt.Sprintf("ActiveState=%s\nSubState=%s\nActiveEnterTimestamp=t%d\n", a, sub, s.since), nil
}
func (s *svc) DockerGet(_ context.Context, path string) (int, []byte, error) {
	if path == "/containers/json?all=true" {
		return 200, []byte(`[{"Id":"ffffffffffff","Names":["/other-odoo-1"]},{"Id":"0123456789ab","Names":["/acme-odoo-1"]}]`), nil
	}
	if path != "/containers/0123456789ab/json" {
		return 404, nil, nil
	}
	st := "exited"
	if s.active {
		st = "running"
	}
	return 200, []byte(fmt.Sprintf(`{"Config":{"Env":["A=secret"]},"State":{"Status":%q,"StartedAt":"t%d"}}`, st, s.since)), nil
}

var unit = map[string]any{"unit": "odoo.service"}

func run(s *svc, action string, target map[string]any) (map[string]any, error) {
	return Service(context.Background(), s, action, target, 2*time.Second, time.Millisecond)
}

func TestRestartReportsBeforeAndAfter(t *testing.T) {
	s := &svc{active: true, since: 1}
	out, err := run(s, "restart", unit)
	if err != nil || out["result"] != "restarted" || out["before"].(map[string]any)["since"] != "t1" || out["after"].(map[string]any)["since"] != "t2" {
		t.Fatalf("%v %v", out, err)
	}
	if strings.Join(s.calls, ",") != "restart odoo.service" {
		t.Errorf("%v", s.calls)
	}
}

func TestRestartOfAStoppedServiceIsAStart(t *testing.T) {
	s := &svc{}
	out, err := run(s, "restart", unit)
	if err != nil || !strings.HasPrefix(out["result"].(string), "started") || strings.Join(s.calls, ",") != "start odoo.service" {
		t.Fatalf("%v %v %v", out, err, s.calls)
	}
}

func TestStopOfAStoppedServiceIsANoOpThatSaysSo(t *testing.T) {
	s := &svc{}
	out, err := run(s, "stop", unit)
	if err != nil || !strings.Contains(out["result"].(string), "already stopped") || len(s.calls) != 0 {
		t.Fatalf("%v %v %v", out, err, s.calls)
	}
	s = &svc{active: true}
	if out, err = run(s, "stop", unit); err != nil || out["result"] != "stopped" || out["after"].(map[string]any)["active"] != false {
		t.Fatalf("%v %v", out, err)
	}
	if out, err = run(s, "start", unit); err != nil || out["result"] != "started" {
		t.Fatalf("%v %v", out, err)
	}
	if out, _ = run(s, "start", unit); !strings.Contains(out["result"].(string), "already running") {
		t.Fatalf("%v", out)
	}
}

// A restart that fails after the stop ends failed, with the real state, never as a success.
func TestRestartThatFailsAfterTheStopIsAFailureWithTheRealState(t *testing.T) {
	s := &svc{active: true, since: 1, failStart: true}
	out, err := run(s, "restart", unit)
	if err == nil || !strings.Contains(err.Error(), "failed/failed") || out["result"] != nil {
		t.Fatalf("%v %v", out, err)
	}
	if out["after"].(map[string]any)["active"] != false || out["after"].(map[string]any)["state"] != "failed/failed" {
		t.Fatalf("the real state must be reported: %v", out)
	}
}

func TestAContainerHasTheSameSteps(t *testing.T) {
	s := &svc{active: true, since: 1}
	out, err := run(s, "restart", map[string]any{"container": "acme-odoo-1"})
	if err != nil || out["kind"] != "docker" || strings.Join(s.calls, ",") != "container restart acme-odoo-1" {
		t.Fatalf("%v %v %v", out, err, s.calls)
	}
	if b, _ := out["before"].(map[string]any); strings.Contains(fmt.Sprint(out), "secret") || b["state"] != "running" {
		t.Fatalf("the container's environment must not appear: %v", out)
	}
}

func TestAnArgumentOutsideItsTypeNeverReachesTheHost(t *testing.T) {
	for _, target := range []map[string]any{{"unit": "-x.service"}, {"unit": "a@1.service"}, {"container": "-xyz"}, {"unit": "../x.service"}, {}} {
		s := &svc{active: true}
		if _, err := run(s, "restart", target); err == nil || len(s.calls) != 0 {
			t.Errorf("%v: %v %v", target, err, s.calls)
		}
	}
}

func TestATimeoutAndAReadErrorAreFailures(t *testing.T) {
	s := &svc{showErr: errors.New("systemd is down")}
	if _, err := run(s, "restart", unit); err == nil || len(s.calls) != 0 {
		t.Fatalf("%v %v", err, s.calls)
	}
}

func TestCoreRecipesUseOnlySafeAndChangesStateBlocks(t *testing.T) {
	for _, n := range []string{"systemd.show", "docker.inspect", "systemd.restart", "systemd.start", "systemd.stop", "docker.restart", "docker.start", "docker.stop"} {
		if b, ok := blocks.Lookup(n); !ok || (b.Danger != blocks.Safe && b.Danger != blocks.ChangesState) {
			t.Errorf("%s: %+v", n, b)
		}
	}
}

// Review F5: when the helper gives up on a slow Docker stop or restart, the work may still be
// running. The recipe keeps waiting for the real state (so the lease stays) instead of failing.
func TestAContainerActionThatTimesOutIsJudgedByTheRealState(t *testing.T) {
	id := "acme-odoo-1"
	s := &svc{active: true, since: 1, actionErr: &helper.Error{Code: helper.CodeUnavailable, Message: "cannot reach the Docker Engine"}}
	out, err := run(s, "restart", map[string]any{"container": id})
	if err != nil || out["result"] != "restarted" || out["after"].(map[string]any)["since"] != "t2" {
		t.Fatalf("%v %v", out, err)
	}
	// still not in the wanted state at the deadline: a failure that carries the real state
	stuck := &svc{active: true, since: 1, failStart: true, actionErr: &helper.Error{Code: helper.CodeUnavailable, Message: "x"}}
	if out, err = run(stuck, "restart", map[string]any{"container": id}); err == nil || out["after"].(map[string]any)["active"] != false {
		t.Fatalf("%v %v", out, err)
	}
	// a refusal is final at once: nothing is running, so there is nothing to wait for
	refused := &svc{active: true, since: 1, actionErr: &helper.Error{Code: helper.CodeRefused, Message: "container not allowed"}}
	start := time.Now()
	if _, err = run(refused, "stop", map[string]any{"container": id}); err == nil || time.Since(start) > time.Second {
		t.Fatalf("%v after %s", err, time.Since(start))
	}
}
