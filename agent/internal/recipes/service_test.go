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
	flaps             bool  // every state read finds a new start
	diesAfter         int   // the service dies after this many state reads (0: never)
	reads             int
	stopping          int // state reads for which a stopped service still runs (-1: it never stops)
}

func (s *svc) ServiceAction(_ context.Context, verb, unit string) error {
	s.calls = append(s.calls, verb+" "+unit)
	switch verb {
	case "stop":
		s.active = s.stopping != 0
	case "start", "restart":
		s.active = !s.failStart
		if s.active {
			s.since++
		}
	}
	return nil
}
func (s *svc) ContainerAction(_ context.Context, verb, id string) (string, error) {
	n := len(s.calls)
	err := s.ServiceAction(context.Background(), verb, id)
	s.calls[n] = "container " + s.calls[n]
	if err == nil {
		err = s.actionErr
	}
	return "0123456789ab", err
}

// stopTick is one read of a service that is still stopping.
func (s *svc) stopTick() {
	if s.active && s.stopping > 0 && len(s.calls) > 0 {
		s.stopping--
		s.active = s.stopping > 0
	}
}
func (s *svc) SystemdShow(context.Context, string, ...string) (string, error) {
	if s.showErr != nil {
		return "", s.showErr
	}
	s.stopTick()
	if s.active && len(s.calls) > 0 {
		if s.reads++; s.flaps {
			s.since++
		}
		s.active = s.diesAfter == 0 || s.reads <= s.diesAfter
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
	s.stopTick()
	st := "exited"
	if s.active {
		st = "running"
	}
	return 200, []byte(fmt.Sprintf(`{"Config":{"Env":["A=secret"]},"State":{"Status":%q,"StartedAt":"t%d"}}`, st, s.since)), nil
}

var unit = map[string]any{"unit": "odoo.service"}

func run(s *svc, action string, target map[string]any) (map[string]any, error) {
	return Service(context.Background(), s, action, target, 2*time.Second, time.Millisecond, nil)
}

// probed is run with a probe of the environment.
func probed(s *svc, action string, wait time.Duration, answers func(context.Context) bool) (map[string]any, error) {
	return Service(context.Background(), s, action, unit, wait, time.Millisecond, answers)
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

// A stop takes as long as it takes, whether or not the helper could wait for its answer: it is
// "stopped" only once the service is, and a failure without a result when the time is up first.
func TestASlowStopIsReportedWhenItIsOverAndNeverBefore(t *testing.T) {
	gaveUp := &helper.Error{Code: helper.CodeUnavailable, Message: "cannot reach the Docker Engine"}
	for name, target := range map[string]map[string]any{"unit": unit, "container": {"container": "acme-odoo-1"}} {
		slow := &svc{active: true, since: 1, stopping: 5, actionErr: gaveUp}
		out, err := run(slow, "stop", target)
		if err != nil || out["result"] != "stopped" || slow.active || slow.stopping != 0 {
			t.Errorf("%s: %v %v, %d reads early", name, out, err, slow.stopping)
		}
		never := &svc{active: true, since: 1, stopping: -1, actionErr: gaveUp}
		out, err = Service(context.Background(), never, "stop", target, 50*time.Millisecond, time.Millisecond, nil)
		if err == nil || out["result"] != nil || out["after"].(map[string]any)["active"] != true {
			t.Errorf("%s that never stops: %v %v", name, out, err)
		}
	}
}

// An Odoo that starts and dies at once was not started: three polls in a row must see the same start.
func TestAServiceThatStartsAndDiesIsAFailure(t *testing.T) {
	for _, action := range []string{"start", "restart"} {
		s := &svc{active: action == "restart", since: 1, diesAfter: 2}
		if out, err := run(s, action, unit); err == nil || !strings.Contains(err.Error(), "did not start") || out["result"] != nil {
			t.Errorf("%s: %v %v", action, out, err)
		}
	}
}

// systemd that restarts the unit again and again shows it active with a new start time each time.
func TestAServiceThatKeepsRestartingIsAFailure(t *testing.T) {
	s := &svc{flaps: true}
	if out, err := Service(context.Background(), s, "start", unit, 50*time.Millisecond, time.Millisecond, nil); err == nil || out["result"] != nil {
		t.Fatalf("%v %v", out, err)
	}
}

func TestAProbeDecidesWhetherOdooAnswers(t *testing.T) {
	calls := 0
	late := func(context.Context) bool { calls++; return calls > 5 }
	out, err := probed(&svc{active: true, since: 1}, "restart", 2*time.Second, late)
	if err != nil || out["result"] != "restarted" || out["check"] != "Odoo answers" || calls != 6 {
		t.Fatalf("late but in time: %v %v after %d", out, err, calls)
	}
	never := func(context.Context) bool { return false }
	out, err = probed(&svc{}, "start", 1100*time.Millisecond, never)
	if err == nil || err.Error() != "it runs, but Odoo did not answer in 1 s" || out["result"] != nil || out["after"].(map[string]any)["active"] != true {
		t.Fatalf("never: %v %v", out, err)
	}
	out, err = run(&svc{}, "start", unit)
	if err != nil || out["check"] != "running; not checked that Odoo answers" {
		t.Fatalf("no probe: %v %v", out, err)
	}
	asked := func(context.Context) bool { t.Error("a stop asks no probe"); return true }
	if out, err = probed(&svc{active: true}, "stop", time.Second, asked); err != nil || out["check"] != nil {
		t.Fatalf("stop: %v %v", out, err)
	}
}

// The answer must come from the start that was seen: one that died while it was probed is no success.
func TestAnAnswerFromAnotherStartIsNoSuccess(t *testing.T) {
	s := &svc{}
	out, err := probed(s, "start", 2*time.Second, func(context.Context) bool { s.active = false; return true })
	if err == nil || out["result"] != nil {
		t.Fatalf("%v %v", out, err)
	}
}
