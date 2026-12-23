package helper

import (
	"context"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// While an Odoo is closed, nobody starts it through the helper, also not by its exact name. Everything else is
// as before: it can be stopped, and others can be started.
func TestAClosedOdooIsNotStarted(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	docker := startEngine(t, map[string]string{"acme-odoo-1": idA, "acme-odoo-2": idB}, func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusNoContent) })
	ctl := svcCtl(t, "touch "+marker, []string{"odoo.service", "odoo-2.service"}, []string{"acme-odoo-1", "acme-odoo-2"}, docker.socket)
	ctl.closed = t.TempDir()
	ask := func(typ, name string) Response {
		if strings.HasPrefix(typ, "docker.") {
			return ctl.run(context.Background(), Request{Type: typ, Container: name})
		}
		return ctl.run(context.Background(), Request{Type: typ, Unit: name})
	}
	for _, c := range []struct{ prefix, closed, open, mark string }{
		{"odoo_service.", "odoo.service", "odoo-2.service", "systemd:odoo.service"},
		{"docker.", "acme-odoo-1", "acme-odoo-2", "docker:acme-odoo-1"},
	} {
		for _, make := range []func(string){
			func(p string) { os.WriteFile(p, nil, 0o644) },
			func(p string) { os.Symlink("/nowhere", p) },
			func(p string) { os.Mkdir(p, 0o755) },
		} {
			mark := filepath.Join(ctl.closed, c.mark)
			make(mark)
			os.Remove(marker)
			for _, verb := range []string{"start", "restart"} {
				if r := ask(c.prefix+verb, c.closed); r.OK || r.Error != CodeRefused || !strings.Contains(r.Message, "closed") {
					t.Errorf("%s %s: %+v", verb, c.closed, r)
				}
				if _, err := os.Stat(marker); err == nil {
					t.Error("systemctl ran")
				}
			}
			for _, r := range []Response{ask(c.prefix+"stop", c.closed), ask(c.prefix+"start", c.open)} {
				if !r.OK {
					t.Errorf("%s: %+v", c.prefix, r)
				}
			}
			os.Remove(mark)
			if r := ask(c.prefix+"start", c.closed); !r.OK {
				t.Errorf("open again: %+v", r)
			}
		}
	}
	// A folder that cannot be looked at is no proof that nothing is closed.
	ctl.closed = filepath.Join(marker, "x")
	os.WriteFile(marker, nil, 0o644)
	if r := ask("odoo_service.start", "odoo.service"); r.OK {
		t.Error("started, though nobody knows whether it is closed")
	}
}

// Case 10: a job of any kind is started and nothing else, also when allow_units names it.
func TestEveryKindOfJobIsOnlyStarted(t *testing.T) {
	for _, kind := range []string{"deploy", "fetch", "place"} {
		unit := "shiso-job-" + kind + "-acme.service"
		ctl := svcCtl(t, "exit 0", []string{unit}, nil, "")
		for typ, want := range map[string]bool{TypeServiceStart: true, TypeServiceStop: false, TypeServiceRestart: false} {
			if r := ctl.run(context.Background(), Request{Type: typ, Unit: unit}); r.OK != want {
				t.Errorf("%s %s: %+v", typ, unit, r)
			}
		}
	}
}

func TestAddingAReadablePath(t *testing.T) {
	const p = "/opt/shiso/envs/41/releases/*/code/*"
	for _, before := range []string{"", "# mine\ndocker_socket = \"/x\"\n", "allow_paths = [\"/etc/a\"] # mine\n", "allow_paths = []\n"} {
		after, err := AllowPath(before, p)
		if err != nil {
			t.Fatal(err)
		}
		was, _ := ParseConfig(before)
		now, _ := ParseConfig(after)
		if strings.Join(now.AllowPaths, " ") != strings.TrimSpace(strings.Join(was.AllowPaths, " ")+" "+p) {
			t.Errorf("%q: %v", before, now.AllowPaths)
		}
		if twice, err := AllowPath(after, p); err != nil || twice != after {
			t.Errorf("twice: %q", twice)
		}
	}
	if _, err := AllowPath("", "relative/*"); err == nil {
		t.Error("a relative pattern")
	}
}
