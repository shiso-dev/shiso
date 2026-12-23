package taskrun

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/blocks"
	"github.com/shiso-dev/shiso/agent/internal/journal"
)

type stoppedHost struct {
	calls  []string
	active bool
	since  string
	err    error
}

func (h *stoppedHost) ServiceAction(_ context.Context, v, u string) error {
	h.calls = append(h.calls, v+" "+u)
	if h.err == nil {
		h.active, h.since = v != "stop", time.Now().String()
	}
	return h.err
}
func (h *stoppedHost) ContainerAction(_ context.Context, v, id string) (string, error) {
	return "0123456789ab", h.ServiceAction(context.Background(), v, id)
}
func (h *stoppedHost) SystemdShow(context.Context, string, ...string) (string, error) {
	if h.active {
		return "ActiveState=active\nSubState=running\nActiveEnterTimestamp=" + h.since + "\n", nil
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
	good := []map[string]any{{"unit": "odoo.service"}, {"container": "acme-odoo-1"}, {"unit": "odoo.service", "wait_seconds": int64(30)}, {"unit": "odoo.service", "probe": "e12"}}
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
		{"unit": "odoo.service", "probe": ""}, {"unit": "odoo.service", "probe": 7}, {"unit": "odoo.service", "probe": "../e1"},
		{"unit": "odoo.service", "probe": "http://169.254.169.254/"}, {"unit": "odoo.service", "probe": "10.0.0.1:80"},
		{"unit": "odoo.service", "probe": strings.Repeat("e", 41)},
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

// The platform names a probe by id only; what is asked, and where, comes from the host's own file.
func TestTheProbeComesFromTheHostsOwnFile(t *testing.T) {
	status := http.StatusSeeOther // Odoo's own redirect to the login page counts as an answer
	web := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(status) }))
	defer web.Close()
	targets := filepath.Join(t.TempDir(), "probe-targets")
	lines := "e1 http " + web.URL + "/web/login\ne2 tcp " + strings.TrimPrefix(web.URL, "http://") + "\ne3 unit odoo.service\ne4 tcp 127.0.0.1:1\n"
	if err := os.WriteFile(targets, []byte(lines), 0o644); err != nil {
		t.Fatal(err)
	}
	restart := func(probe, file string) (map[string]any, error) {
		withHost(t, &stoppedHost{active: true})
		return Registry()["core.service.restart"].Run(context.Background(), RunContext{
			Args:     map[string]any{"unit": "odoo.service", "wait_seconds": int64(1), "probe": probe},
			Resource: "service:1.odoo.service", ProbeTargets: file})
	}
	for probe, want := range map[string]string{
		"e1": "Odoo answers", "e2": "Odoo answers",
		"e3": "running; not checked that Odoo answers", // the state of the unit is not an answer
		"e9": "running; not checked that Odoo answers", // the host does not know the id
	} {
		if out, err := restart(probe, targets); err != nil || out["check"] != want {
			t.Errorf("%s: %v %v", probe, out, err)
		}
	}
	if _, err := restart("e4", targets); err == nil || !strings.Contains(err.Error(), "did not answer in 1 s") {
		t.Errorf("nothing listens: %v", err)
	}
	status = http.StatusInternalServerError
	if _, err := restart("e1", targets); err == nil || !strings.Contains(err.Error(), "did not answer in 1 s") {
		t.Errorf("a 500 is no answer: %v", err)
	}
	if out, err := restart("e1", targets+"-missing"); err != nil || out["check"] != "running; not checked that Odoo answers" {
		t.Errorf("no file: %v %v", out, err)
	}
}

// unreadableHost answers no state at all.
type unreadableHost struct{ stoppedHost }

func (*unreadableHost) SystemdShow(context.Context, string, ...string) (string, error) {
	return "", errors.New("systemctl did not answer")
}

// The platform shows the state read last: after a failed step it must not go on showing the old one.
func TestAFailedServiceTaskReportsTheStateItReadLast(t *testing.T) {
	e := &Engine{Config: Config{Log: slog.New(slog.DiscardHandler)}}
	fail := func(h blocks.Host) map[string]any {
		withHost(t, h)
		state, output, code := e.effect(Registry()["core.service.start"], journal.Entry{Resource: "service:1.odoo.service"},
			&Envelope{Args: map[string]any{"unit": "odoo.service"}})
		var out map[string]any
		if state != journal.Failed || code != "execution_error" || json.Unmarshal(output, &out) != nil || out["message"] == "" {
			t.Fatalf("%s %s %s", state, code, output)
		}
		return out
	}
	out := fail(&stoppedHost{err: errors.New("helper: refused")})
	if after, _ := out["after"].(map[string]any); len(out) != 2 || after["state"] != "inactive/dead" || after["active"] != false {
		t.Errorf("the message and the state: %v", out)
	}
	if out := fail(&unreadableHost{}); len(out) != 1 {
		t.Errorf("no state was read, so none is reported: %v", out)
	}
}
