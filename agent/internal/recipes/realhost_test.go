//go:build realhost

package recipes

// The core.service recipes through the INSTALLED helper of a real systemd host: what this proves and
// realdocker_test.go cannot is that the helper's own unit (its capabilities, ProtectSystem,
// PrivateNetwork and so on) still lets it run systemctl and post to the Docker Engine.
//
// scripts/acceptance/service_control_host.sh builds this test, prepares the units and containers it
// names, and runs it on the fixture hosts as the agent's user. Never run it anywhere else.

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

func onHost(action, kind, name string) (map[string]any, error) {
	return Service(context.Background(), helper.Client{}, action, map[string]any{kind: name}, 60*time.Second, time.Second, nil)
}

func TestHostRestartStopStart(t *testing.T) {
	for kind, name := range map[string]string{"unit": "svc-fixture-web.service", "container": "svc-fixture-web"} {
		t.Run(kind, func(t *testing.T) {
			stopped := map[string]string{"unit": "inactive", "container": "exited"}[kind]
			out, err := onHost("restart", kind, name)
			if err != nil || out["result"] != "restarted" || side(out, "before")["since"] == side(out, "after")["since"] {
				t.Fatalf("restart: %v %v", out, err)
			}
			t.Logf("restart: %v", out)
			if out, err = onHost("stop", kind, name); err != nil || out["result"] != "stopped" || !strings.HasPrefix(side(out, "after")["state"].(string), stopped) {
				t.Fatalf("stop: %v %v", out, err)
			}
			t.Logf("stop: %v", out)
			if out, err = onHost("stop", kind, name); err != nil || out["result"] != "already stopped; nothing was done" {
				t.Fatalf("stop again: %v %v", out, err)
			}
			if out, err = onHost("start", kind, name); err != nil || out["result"] != "started" {
				t.Fatalf("start: %v %v", out, err)
			}
			t.Logf("start: %v", out)
		})
	}
}

// A service that needs 12 s to end: the answer waits for the real end.
func TestHostSlowStopIsReportedWhenItIsOver(t *testing.T) {
	for kind, name := range map[string]string{"unit": "svc-fixture-slow.service", "container": "svc-fixture-slow"} {
		t.Run(kind, func(t *testing.T) {
			begin := time.Now()
			out, err := onHost("stop", kind, name)
			if err != nil || out["result"] != "stopped" || side(out, "after")["active"] != false {
				t.Fatalf("%v %v", out, err)
			}
			if took := time.Since(begin); took < 9*time.Second {
				t.Fatalf("said stopped after %s, before the service was", took)
			}
			t.Logf("after %s: %v", time.Since(begin).Round(time.Second), out)
		})
	}
}

// A service still stopping when the wait ends is a failure, not "stopped".
func TestHostStopThatOutlastsTheWaitIsNotDone(t *testing.T) {
	out, err := Service(context.Background(), helper.Client{}, "stop", map[string]any{"unit": "svc-fixture-stuck.service"}, 4*time.Second, time.Second, nil)
	if err == nil || out["result"] != nil {
		t.Fatalf("%v %v", out, err)
	}
	t.Logf("%v: %v", err, out)
}

func TestHostAServiceThatDiesAtOnceWasNotStarted(t *testing.T) {
	for kind, name := range map[string]string{"unit": "svc-fixture-dies.service", "container": "svc-fixture-dies"} {
		if out, err := onHost("start", kind, name); err == nil || out["result"] != nil {
			t.Errorf("%s: %v %v", kind, out, err)
		} else {
			t.Logf("%s: %v", kind, err)
		}
	}
}

func TestHostNamesThatAreNotListedAreRefused(t *testing.T) {
	c := helper.Client{}
	for _, err := range []error{
		c.ServiceAction(context.Background(), "stop", "svc-fixture-other.service"),
		second(c.ContainerAction(context.Background(), "stop", "svc-fixture-other")),
		second(c.ContainerAction(context.Background(), "stop", "svc-fixture-own")), // listed, but SHISO's own by its label
	} {
		var he *helper.Error
		if !errors.As(err, &he) || he.Code != helper.CodeRefused {
			t.Errorf("got %v", err)
		}
	}
}

func second(_ string, err error) error { return err }

func side(out map[string]any, key string) map[string]any {
	m, _ := out[key].(map[string]any)
	return m
}
