package update

// While a deploy is not ended, or an Odoo is closed, the agent is neither updated nor put back: the job that opens
// Odoo again is this program.

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

const unfinishedRun = `{"version":1,"order":"a","operation":"b","phase":"closed","accepted_at":"2027-01-15T08:00:00Z","closed_at":"2027-01-15T08:00:01Z","opened_at":"","outcome":"","reason":"","was_running":true}` + "\n"

// deployFolders gives the updater folders of its own for the deploy records and the marks.
func (w *world) deployFolders(a *Applier) (deploys, closed string) {
	w.t.Helper()
	dir := w.t.TempDir()
	deploys, closed = filepath.Join(dir, "shiso-deploy"), filepath.Join(dir, "shiso-closed")
	for name, path := range map[string]string{"Deploys": deploys, "Closed": closed} {
		field := reflect.ValueOf(&a.Layout).Elem().FieldByName(name)
		if !field.IsValid() || field.Kind() != reflect.String {
			w.t.Fatalf("Layout has no field %s string", name)
		}
		field.SetString(path)
	}
	must(w.t, os.MkdirAll(filepath.Join(deploys, "41"), 0o700))
	must(w.t, os.MkdirAll(closed, 0o755))
	return deploys, closed
}

func TestTheAgentIsNotUpdatedWhileADeployIsNotEnded(t *testing.T) {
	for name, plant := range map[string]func(deploys, closed string) error{
		"a run that is not done": func(d, _ string) error {
			return os.WriteFile(filepath.Join(d, "41", "run.json"), []byte(unfinishedRun), 0o600)
		},
		"a record that cannot be read": func(d, _ string) error {
			return os.WriteFile(filepath.Join(d, "41", "run.json"), []byte("{"), 0o600)
		},
		"an Odoo that is closed": func(_, c string) error {
			return os.WriteFile(filepath.Join(c, "systemd:odoo.service"), nil, 0o644)
		},
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			w.stage(rel{})
			a := w.applier()
			must(t, plant(w.deployFolders(a)))
			res := w.run(a)
			if res.Outcome == OutcomeCommitted || res.Outcome == OutcomeRolledBack {
				t.Fatalf("%+v", res)
			}
			if w.read(w.l.AgentBin) != "old-agent" {
				t.Error("the agent was replaced")
			}
			w.sys.assertCalls(t)
			if _, err := os.Lstat(filepath.Join(w.l.StateDir, requestName)); err != nil {
				t.Error("the request is not left for later:", err)
			}
			if !strings.Contains(strings.ToLower(w.logs.String()+res.Detail), "deploy") {
				t.Errorf("nothing says why: %q %+v", w.logs, res)
			}
		})
	}
}

func TestTheAgentIsUpdatedWhenEveryDeployHasEnded(t *testing.T) {
	w := newWorld(t)
	w.stage(rel{})
	a := w.applier()
	deploys, _ := w.deployFolders(a)
	done := strings.Replace(unfinishedRun, `"phase":"closed"`, `"phase":"done"`, 1)
	must(t, os.WriteFile(filepath.Join(deploys, "41", "run.json"), []byte(done), 0o600))
	if res := w.run(a); res.Outcome != OutcomeCommitted {
		t.Fatalf("%+v\n%s", res, w.logs)
	}
}

func TestTheUpdaterLooksWhereTheDeploysAre(t *testing.T) {
	l := reflect.ValueOf(DefaultLayout("/var/lib/shiso-agent"))
	for name, want := range map[string]string{"Deploys": "/var/lib/shiso-deploy", "Closed": "/var/lib/shiso-closed"} {
		if f := l.FieldByName(name); !f.IsValid() || f.String() != want {
			t.Errorf("Layout.%s is not %s", name, want)
		}
	}
}
