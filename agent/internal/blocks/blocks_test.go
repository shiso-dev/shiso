package blocks

import (
	"context"
	"errors"
	"strings"
	"testing"
)

type fakeHost struct {
	calls []string
	show  string
	list  string // GET /containers/json
	body  string
	err   error
}

func (f *fakeHost) ServiceAction(_ context.Context, verb, unit string) error {
	f.calls = append(f.calls, "unit "+verb+" "+unit)
	return f.err
}
func (f *fakeHost) ContainerAction(_ context.Context, verb, id string) (string, error) {
	f.calls = append(f.calls, "container "+verb+" "+id)
	return "0123456789ab", f.err
}
func (f *fakeHost) SystemdShow(context.Context, string, ...string) (string, error) {
	return f.show, f.err
}
func (f *fakeHost) DockerGet(_ context.Context, path string) (int, []byte, error) {
	f.calls = append(f.calls, "docker "+path)
	if strings.HasPrefix(path, "/containers/json") {
		return 200, []byte(f.list), f.err
	}
	return 200, []byte(f.body), f.err
}

func TestDangerClassesAreFixedInTheAgent(t *testing.T) {
	want := map[string]Danger{
		"systemd.restart": ChangesState, "systemd.start": ChangesState, "systemd.stop": ChangesState,
		"docker.restart": ChangesState, "docker.start": ChangesState, "docker.stop": ChangesState,
		"systemd.show": Safe, "docker.inspect": Safe,
		"file.read": ReadsSecrets, "docker.env": ReadsSecrets, "env.read": ReadsSecrets,
		"file.write": RunsCode, "command.run": RunsCode, "odoo.backup": RunsCode, "odoo.restore": RunsCode,
		"odoo.module_update": RunsCode, "package.install": RunsCode,
	}
	for name, d := range want {
		if b, ok := Lookup(name); !ok || b.Danger != d {
			t.Errorf("%s: %+v", name, b)
		}
	}
	if len(registry) != len(want) {
		t.Errorf("the registry holds %d blocks, the test knows %d", len(registry), len(want))
	}
}

func TestPlatformRecipeWithADangerousBlockIsRefusedWhateverItClaims(t *testing.T) {
	for name, b := range registry {
		if b.Danger != ReadsSecrets && b.Danger != RunsCode {
			continue
		}
		_, err := VetPlatformRecipe("addon.thing", []Step{{Block: "systemd.show", Args: map[string]any{"unit": "odoo.service"}}, {Block: name, Args: map[string]any{"unit": "odoo.service"}}})
		if err == nil || !strings.Contains(err.Error(), "core recipe") {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestPlatformRecipeRules(t *testing.T) {
	ok := []Step{{Block: "systemd.restart", Args: map[string]any{"unit": "odoo.service"}}}
	if cs, err := VetPlatformRecipe("addon.restart", ok); err != nil || !cs {
		t.Fatalf("%v %v", cs, err)
	}
	if cs, err := VetPlatformRecipe("addon.look", []Step{{Block: "systemd.show", Args: map[string]any{"unit": "odoo.service"}}}); err != nil || cs {
		t.Fatalf("a read is not a state change: %v %v", cs, err)
	}
	if _, err := VetPlatformRecipe("core.service.restart", ok); err == nil {
		t.Error("a forged core name must be refused")
	}
	for _, steps := range [][]Step{nil, {{Block: "nope"}}, {{Block: "systemd.restart", Args: map[string]any{"unit": "odoo.service", "x": "y"}}}} {
		if _, err := VetPlatformRecipe("addon.x", steps); err == nil {
			t.Errorf("%+v should be refused", steps)
		}
	}
	long := make([]Step, MaxPlatformSteps+1)
	for i := range long {
		long[i] = ok[0]
	}
	if _, err := VetPlatformRecipe("addon.x", long); err == nil {
		t.Error("too many steps")
	}
}

func TestArgumentsOutsideTheirTypeAreRefused(t *testing.T) {
	for _, u := range []string{"odoo*.service", "-x.service", "../x.service", "odoo@1.service", "a%i.service", "odoo", "odoo.service;id", "", "a..b.service"} {
		if CheckUnit(u) == nil {
			t.Errorf("unit %q", u)
		}
	}
	for _, c := range []string{"", "a", "acme odoo", "-acme-odoo-1", "/acme-odoo-1", "a/b", "a%2fb", strings.Repeat("a", 129), "../../x"} {
		if CheckContainer(c) == nil {
			t.Errorf("container %q", c)
		}
	}
	h := &fakeHost{}
	for _, args := range []map[string]any{{"unit": "-x.service"}, {"unit": 5}, {}, {"unit": "a.service", "container": "acme-odoo-1"}} {
		if _, err := Call(context.Background(), h, "systemd.restart", args); err == nil {
			t.Errorf("%v", args)
		}
	}
	if _, err := Call(context.Background(), h, "docker.stop", map[string]any{"unit": "a.service"}); err == nil {
		t.Error("a unit is not a container")
	}
	if _, err := Call(context.Background(), h, "command.run", map[string]any{}); err == nil {
		t.Error("a declared block has no implementation")
	}
	if len(h.calls) != 0 {
		t.Fatalf("a refused call reached the host: %v", h.calls)
	}
}

func TestStateReadsKeepOnlyTheState(t *testing.T) {
	h := &fakeHost{show: "ActiveState=active\nSubState=running\nActiveEnterTimestamp=Thu 2026-12-17 07:00:00 UTC\n",
		list: `[{"Id":"ffffffffffff","Names":["/other-odoo-1"]},{"Id":"0123456789ab","Names":["/web/db","/acme-odoo-1"]}]`,
		body: `{"Config":{"Env":["PASSWORD=hunter2"]},"State":{"Status":"running","StartedAt":"2026-12-17T07:00:00Z"}}`}
	got, err := Call(context.Background(), h, "docker.inspect", map[string]any{"container": "acme-odoo-1"})
	if err != nil || got["state"] != "running" || got["active"] != true || strings.Contains(strings.Join([]string{got["state"].(string), got["since"].(string)}, ""), "hunter2") {
		t.Fatalf("%v %v", got, err)
	}
	if last := h.calls[len(h.calls)-1]; !strings.HasSuffix(last, "/containers/0123456789ab/json") {
		t.Fatalf("the state is read by the ID the name has now: %q", h.calls)
	}
	for _, name := range []string{"acme-odoo", "0123456789ab", "db"} { // no other container answers for a name
		if _, err := Call(context.Background(), h, "docker.inspect", map[string]any{"container": name}); err == nil {
			t.Errorf("%q has a state", name)
		}
	}
	got, err = Call(context.Background(), h, "systemd.show", map[string]any{"unit": "odoo.service"})
	if err != nil || got["state"] != "active/running" || got["settled"] != true {
		t.Fatalf("%v %v", got, err)
	}
	h.err = errors.New("boom")
	if _, err := Call(context.Background(), h, "systemd.show", map[string]any{"unit": "odoo.service"}); err == nil {
		t.Error("an error from the host is an error")
	}
}

func TestRedactionOfADSNAndATokenInAResult(t *testing.T) {
	// built at run time so the secret scan does not read literal keys
	tok, jwt := "abc123"+"def456", "eyJhbG"+"ciOi"
	in := map[string]any{
		"message": "connect postgresql://odoo:s3cr3tpw@db:5432/acme failed; token=" + tok + " Authorization: Bearer " + jwt + ".payload.sig",
		"nested":  []any{map[string]any{"x": `{"password": "hunter2", "ok": "fine"}`}},
		"n":       3,
	}
	out := RedactValues(in).(map[string]any)
	all := out["message"].(string) + out["nested"].([]any)[0].(map[string]any)["x"].(string)
	for _, secret := range []string{"s3cr3tpw", tok, jwt, "hunter2"} {
		if strings.Contains(all, secret) {
			t.Errorf("%q leaked: %s", secret, all)
		}
	}
	if !strings.Contains(all, "postgresql://odoo:[redacted]@db:5432/acme") || !strings.Contains(all, "fine") || out["n"] != 3 {
		t.Errorf("redaction removed too much: %s", all)
	}
}

// A job unit starts only from its own core recipe: no block for services takes it, so neither a
// platform recipe nor "Restart service" can. Its state may be read.
func TestAJobUnitIsNotAService(t *testing.T) {
	job := map[string]any{"unit": "shiso-job-backup-acme-prod.service"}
	h := &fakeHost{show: "ActiveState=active\nSubState=running\n"}
	for _, verb := range []string{"systemd.start", "systemd.stop", "systemd.restart"} {
		if _, err := Call(context.Background(), h, verb, job); err == nil {
			t.Errorf("%s took a job", verb)
		}
		if _, err := VetPlatformRecipe("mine", []Step{{verb, job}}); err == nil {
			t.Errorf("a platform recipe with %s of a job was accepted", verb)
		}
	}
	if len(h.calls) != 0 {
		t.Errorf("the helper was asked: %v", h.calls)
	}
	if _, err := Call(context.Background(), h, "systemd.show", job); err != nil {
		t.Errorf("reading a job's state: %v", err)
	}
}
