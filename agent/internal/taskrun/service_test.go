package taskrun

import (
	"context"
	"errors"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/blocks"
)

type stoppedHost struct {
	calls  []string
	active bool
	err    error
}

func (h *stoppedHost) ServiceAction(_ context.Context, v, u string) error {
	h.calls = append(h.calls, v+" "+u)
	if h.err == nil {
		h.active = v != "stop"
	}
	return h.err
}
func (h *stoppedHost) ContainerAction(_ context.Context, v, id string) error {
	return h.ServiceAction(context.Background(), v, id)
}
func (h *stoppedHost) SystemdShow(context.Context, string, ...string) (string, error) {
	if h.active {
		return "ActiveState=active\nSubState=running\nActiveEnterTimestamp=" + time.Now().String() + "\n", nil
	}
	return "ActiveState=inactive\nSubState=dead\nActiveEnterTimestamp=x\n", nil
}
func (h *stoppedHost) DockerGet(_ context.Context, path string) (int, []byte, error) {
	if path == "/containers/json?all=true" {
		return 200, []byte(`[{"Id":"0123456789ab","Names":["/acme-odoo-1"]}]`), nil
	}
	return 200, []byte(`{"State":{"Status":"exited","StartedAt":"x"}}`), nil
}

func withHost(t *testing.T, h blocks.Host) {
	old, oldPoll := serviceHost, servicePoll
	serviceHost, servicePoll = func() blocks.Host { return h }, time.Millisecond
	t.Cleanup(func() { serviceHost, servicePoll = old, oldPoll })
}

func TestServiceTypesAreMutationsInTheCompiledRegistry(t *testing.T) {
	for _, n := range []string{"core.service.restart", "core.service.start", "core.service.stop"} {
		if ty, ok := Registry()[n]; !ok || !ty.Mutation || ty.Version != 1 {
			t.Errorf("%s: %+v", n, ty)
		}
	}
}

func TestServiceArgumentsOutsideTheirTypeAreRefused(t *testing.T) {
	good := []map[string]any{{"unit": "odoo.service"}, {"container": "acme-odoo-1"}, {"unit": "odoo.service", "wait_seconds": int64(30)}}
	for _, a := range good {
		if err := serviceArgs(a); err != nil {
			t.Errorf("%v: %v", a, err)
		}
	}
	bad := []map[string]any{
		{}, {"unit": "odoo.service", "container": "acme-odoo-1"}, {"unit": "odoo*.service"}, {"unit": "-x.service"}, {"unit": "a@1.service"},
		{"unit": "../x.service"}, {"unit": "odoo.service; id"}, {"container": "a"}, {"container": "a b"}, {"container": "../acme"}, {"container": "-acme-odoo-1"},
		{"unit": "odoo.service", "wait_seconds": int64(0)}, {"unit": "odoo.service", "wait_seconds": int64(121)}, {"unit": "odoo.service", "wait_seconds": 5.5},
		{"unit": "odoo.service", "x": "y"}, {"unit": 7}, {"unit": "shiso-job-backup-acme.service"},
	}
	for _, a := range bad {
		if serviceArgs(a) == nil {
			t.Errorf("%v should be refused", a)
		}
	}
}

// Every state-changing step is bound by the envelope's resource.
func TestAServiceStepIsBoundByTheEnvelopeResource(t *testing.T) {
	h := &stoppedHost{active: true}
	withHost(t, h)
	run := Registry()["core.service.restart"].Run
	for _, resource := range []string{"service:1.other.service", "service:1.", "service:odoo.service", "host:1", "", "service:1.odoo.service:x", "service:h1.odoo.service", "host:h1:service:odoo.service"} {
		_, err := run(context.Background(), RunContext{Args: map[string]any{"unit": "odoo.service"}, Resource: resource})
		if err == nil || len(h.calls) != 0 {
			t.Errorf("%q: %v %v", resource, err, h.calls)
		}
	}
	if _, err := run(context.Background(), RunContext{Args: map[string]any{"unit": "odoo.service", "wait_seconds": int64(1)}, Resource: "service:1.odoo.service"}); err != nil || len(h.calls) != 1 {
		t.Errorf("%v %v", err, h.calls)
	}
}

func TestAFailedServiceTaskCarriesTheRealStateAndNoSecret(t *testing.T) {
	planted := "abcdef" + "123456" // built at run time so the secret scan does not read a literal key
	h := &stoppedHost{active: false, err: errors.New("helper: unavailable: postgresql://odoo:topsecret@db/x token=" + planted)}
	withHost(t, h)
	_, err := Registry()["core.service.start"].Run(context.Background(), RunContext{Args: map[string]any{"unit": "odoo.service"}, Resource: "service:1.odoo.service"})
	if err == nil || strings.Contains(err.Error(), "topsecret") || strings.Contains(err.Error(), planted) || !strings.Contains(err.Error(), "state after: inactive/dead") {
		t.Fatalf("%v", err)
	}
}
