package jobs

// The command run a second time: for another service, while a run is unfinished, and after a run of the command
// itself was cut off.

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

const (
	odooDev   = "odoo-dev.service"
	dropInDev = "/etc/systemd/system/odoo-dev.service.d/shiso.conf"
)

func twoOdoos(t *testing.T) *world {
	w := newWorld(t)
	w.users["dev"] = "4043 dev"
	w.write("/etc/odoo/dev.conf", "[options]\ndb_name = prod\n")
	w.service(odooDev, "dev", "/usr/bin/odoo -c /etc/odoo/dev.conf")
	return w
}

// Only one Odoo loads the packages of an environment: the drop-in of the service that was named before is still there.
func TestDeployAnotherServiceBefore(t *testing.T) {
	w := twoOdoos(t)
	w.mustAllow(argsOf("--kind", "staging"))
	w.deployed() // so what Odoo needs stays after a remove
	dev := argsOf("--kind", "staging", "--unit", odooDev)
	w.refuses("a corrected --unit", dropIn17, dev)
	if _, err := w.remove("yes"); err != nil {
		t.Fatal(err)
	}
	w.refuses("removed, then allowed with another unit", dropIn17, dev)
	w.refuses("the way out", "restart "+odoo, dev)

	// The file is gone, but that Odoo was not restarted and still loads them.
	os.Remove(w.s.at(dropIn17))
	w.write("/proc/100/environ", "PYTHONPATH="+ourPath+"\x00")
	w.refuses("not restarted", odoo+" still loads", append(dev, "--accept-rules"))
	w.write("/proc/100/environ", "")
	if out := w.mustAllow(append(dev, "--accept-rules")); strings.Contains(out, "SHARED") || !strings.Contains(w.read(dropInDev), ourPath) {
		t.Error(out)
	}
	// The service before is back while the question waits.
	os.RemoveAll(w.s.at("/etc/shiso-agent/jobs"))
	before := w.read(dropInDev)
	err := w.s.allowDeploy(context.Background(), dev, "shiso-agent", &during{func() { w.write(dropIn17, dropIn(odoo, ourPath, true)) }, strings.NewReader("yes\n")}, &bytes.Buffer{})
	if err == nil || !strings.Contains(err.Error(), dropIn17) || w.read(dropInDev) != before || w.read(list41) != "" {
		t.Errorf("while the question waits: %v", err)
	}
	// Environment 4 is not environment 41, and the other way round.
	w = twoOdoos(t)
	w.write(dropIn17, dropIn(odoo, "/opt/shiso/envs/4/current/python", true))
	w.mustAllow(dev)
	w.write(dropIn17, dropIn(odoo, "/opt/shiso/envs/411/current/python", true))
	w.mustAllow(dev)
}

// An unfinished run, or one that began while the question waited, is not disturbed by either command.
func TestDeployClosedOrRunning(t *testing.T) {
	mark := helper.ClosedMark("systemd:" + odoo)
	const unit = "shiso-job-deploy-acme-prod.service"
	runs := func(w *world, state string) {
		w.units[unit] = map[string]string{"Id": unit, "LoadState": "loaded", "ActiveState": state, "MainPID": "0"}
	}
	w := newWorld(t)
	w.write(mark, "")
	w.refuses("closed", mark, argsOf())
	os.Remove(w.s.at(mark))
	w.mustAllow(argsOf())
	runs(w, "active")
	w.refuses("running", "running", argsOf("--submodule", "git@git.example.com:a/b"))

	for name, change := range map[string]func(*world){"running": func(w *world) { runs(w, "active") }, mark: func(w *world) { w.write(mark, "") }} {
		for verb, command := range map[string]func(*world, *during) error{
			"allow": func(w *world, answer *during) error {
				return w.s.allowDeploy(context.Background(), argsOf("--submodule", "git@git.example.com:a/b"), "shiso-agent", answer, &bytes.Buffer{})
			},
			"remove": func(w *world, answer *during) error {
				return w.s.removeDeploy(context.Background(), []string{"--name", "acme-prod"}, answer, &bytes.Buffer{})
			},
		} {
			w := newWorld(t)
			w.mustAllow(argsOf())
			runs(w, "inactive")
			var before string
			err := command(w, &during{func() { change(w); before = w.tree() }, strings.NewReader("yes\n")})
			if err == nil || !strings.Contains(err.Error(), name) || w.tree() != before {
				t.Errorf("%s, and it is %s when the answer comes: %v", verb, name, err)
			}
		}
	}
	// The service that was named before has an unfinished run, and the command would name another.
	w = twoOdoos(t)
	w.mustAllow(argsOf())
	w.write(mark, "")
	w.refuses("the one before is closed", mark, argsOf("--unit", odooDev))
}

// A change that was cut off is put back by the job, which needs its list and its unit as they are. Neither command
// comes between, also when it began while the question waited.
func TestDeployAnUnfinishedChange(t *testing.T) {
	unfinished := `{"change":{"new":` + recordOf("r2") + `,"phase":"link"},"current":null,"last_number":7,"version":1}` + "\n"
	more := argsOf("--submodule", "git@git.example.com:a/b")
	for verb, command := range map[string]func(*world, *during, *bytes.Buffer) error{
		"allow": func(w *world, answer *during, out *bytes.Buffer) error {
			return w.s.allowDeploy(context.Background(), more, "shiso-agent", answer, out)
		},
		"remove": func(w *world, answer *during, out *bytes.Buffer) error {
			return w.s.removeDeploy(context.Background(), []string{"--name", "acme-prod"}, answer, out)
		},
	} {
		for what, state := range map[string]string{"not finished": unfinished, state41: "x"} {
			w := newWorld(t)
			w.mustAllow(argsOf())
			var before string
			begins := func() { os.WriteFile(w.s.at(state41), []byte(state), 0o600); before = w.tree() }
			err := command(w, &during{begins, strings.NewReader("yes\n")}, &bytes.Buffer{})
			if err == nil || !strings.Contains(err.Error(), what) || w.tree() != before {
				t.Errorf("%s, %s: %v", verb, what, err)
			}
			if state != unfinished {
				continue
			}
			if !strings.Contains(fmt.Sprint(err), "Start shiso-job-deploy-acme-prod.service") {
				t.Errorf("%s does not say what to do: %v", verb, err)
			}
			if code, lines := w.start(); code != 0 { // the way out that it names
				t.Fatal(code, lines)
			}
			if err := command(w, &during{nil, strings.NewReader("yes\n")}, &bytes.Buffer{}); err != nil {
				t.Errorf("%s after the repair: %v", verb, err)
			}
		}
	}
	// Somebody took the list away by hand, and without it the job repairs nothing: the command writes a new one.
	w := newWorld(t)
	w.mustAllow(argsOf())
	os.WriteFile(w.s.at(state41), []byte(unfinished), 0o600)
	os.Remove(w.s.at(list41))
	w.mustAllow(argsOf())
	if !strings.Contains(w.read(state41), `"phase"`) {
		t.Error("the command forgot the change")
	}
	if code, lines := w.start(); code != 0 || strings.Contains(w.read(state41), `"phase"`) {
		t.Errorf("%d %q", code, lines)
	}
}

// A run that wrote its files and ended before systemd read them is finished by the next one.
func TestDeployCutOffBeforeSystemdReadIt(t *testing.T) {
	for _, unit := range []string{"shiso-job-deploy-acme-prod.service", odoo, agentUnit} {
		w := newWorld(t)
		w.mustAllow(argsOf())
		w.units[odoo]["DropInPaths"] = dropIn17
		if w.units[unit] == nil {
			w.units[unit] = map[string]string{"Id": unit, "LoadState": "loaded", "ActiveState": "inactive", "MainPID": "0"}
		}
		w.units[unit]["NeedDaemonReload"] = "yes"
		w.calls = nil
		out, err := w.allow("yes", argsOf())
		if err != nil || strings.Contains(out, "nothing changes") || !slices.Contains(w.calls, "systemctl daemon-reload") || !slices.Contains(w.calls, "systemctl restart "+helperUnit) {
			t.Errorf("%s: %v %v\n%s", unit, err, w.calls, out)
		}
		if unit == agentUnit && !slices.Contains(w.calls, "systemctl try-restart "+agentUnit) {
			t.Errorf("the agent does not know its new setting: %v", w.calls)
		}
	}
}

// What the agent may read of a client's code is the manifests; the folders can be listed, to count the modules.
func TestDeployWhatTheAgentReads(t *testing.T) {
	w := newWorld(t)
	w.mustAllow(argsOf())
	conf, err := helper.ParseConfig(w.read("/etc/shiso-agent/helper.toml"))
	if err != nil {
		t.Fatal(err)
	}
	var ours []string
	for _, p := range conf.AllowPaths {
		if strings.HasPrefix(p, "/opt/shiso/") {
			ours = append(ours, p)
		}
	}
	const code = "/opt/shiso/envs/41/releases/*/code"
	if want := []string{code + "/__manifest__.py", code + "/*/__manifest__.py", code + "/*/*/__manifest__.py", code + "/*/*/*/__manifest__.py"}; !slices.Equal(ours, want) {
		t.Errorf("%q", ours)
	}
	const release = "/opt/shiso/envs/41/releases/r2/code/"
	for path, want := range map[string]bool{
		"sale_acme/__manifest__.py":                    true,
		"OCA/server-tools/base_x/__manifest__.py":      true, // a module of a submodule
		"OCA/server-tools/base_x/models.py":            false,
		"OCA/server-tools/base_x/data/__manifest__.py": false,
		".git/config": false,
	} {
		if got := slices.ContainsFunc(ours, func(p string) bool { ok, _ := filepath.Match(p, release+path); return ok }); got != want {
			t.Errorf("%s can be read: %v", path, got)
		}
	}
}

// A hand-changed backup unit may use any folder, so a new one is not chosen beside it; a deploy unit has none.
func TestBackupFolderBesideAChangedUnit(t *testing.T) {
	was := here
	defer func() { here = was }()
	w := newWorld(t)
	here = w.s
	u := good()
	u.Name, u.Folder = "new", "/var/backups/new"
	w.write("/etc/systemd/system/shiso-job-backup-old.service", "[Unit]\nDescription=SHISO backup of x\n")
	if err := here.checkFolder(u, "1", "1"); err == nil || !strings.Contains(err.Error(), "shiso-job-backup-old") {
		t.Errorf("%v", err)
	}
}

// The setup job and a restore test name no folder either, and neither ever has one: they are in nobody's way.
func TestBackupFolderBesideJobsWithoutAFolder(t *testing.T) {
	was := here
	defer func() { here = was }()
	w := newWorld(t)
	here = w.s
	u := good()
	u.Folder = "/var/backups/new"
	for _, unit := range []string{setupName, "shiso-job-restoretest-acme"} {
		w.write("/etc/systemd/system/"+unit+".service", "[Unit]\nDescription=SHISO\n")
	}
	if err := here.checkFolder(u, "1", "1"); err != nil {
		t.Error(err)
	}
}

// Every folder that the agent puts on a server is SHISO's own, also one that root alone can write in.
func TestNoBackupFolderInAFolderOfSHISOs(t *testing.T) {
	was := here
	defer func() { here = was }()
	w := newWorld(t)
	here = w.s
	for _, folder := range []string{restoreDir, setupDir, stateDir, requestDir, listDir, helper.ClosedDir, "/var/lib/shiso-agent", "/etc/shiso-agent", "/opt/shiso", "/opt/shiso/other"} {
		for _, at := range []string{folder, folder + "/x"} {
			u := good()
			u.Folder = at
			if err := here.checkFolder(u, "1", "1"); err == nil || !strings.Contains(err.Error(), "SHISO's own") {
				t.Errorf("%s: %v", at, err)
			}
			if err := outsideOurs("--backup-folder", at); err == nil {
				t.Errorf("%s as the folder of all backups", at)
			}
		}
	}
	if err := outsideOurs("--folder", "/var/lib/shiso-backups"); err != nil {
		t.Error(err)
	}
}

// A group that is there already is taken only when this job's folder has it, or that of another job allowed here.
func TestBackupGroupThatIsThereAlready(t *testing.T) {
	was := here
	defer func() { here = was }()
	w := newWorld(t)
	here = w.s
	mine := fmt.Sprint(os.Getgid())
	u := good()
	u.Folder = "/var/backups/mine"
	os.MkdirAll(w.s.at(u.Folder), 0o755)
	if !here.groupInUse(u, mine) || here.groupInUse(u, mine+"1") {
		t.Error("the folder of this job does not count, or a group that it does not have does")
	}
	u.Folder += "/new"
	if here.groupInUse(u, mine) {
		t.Error("nothing here has that group")
	}
	os.MkdirAll(w.s.at("/var/backups/theirs"), 0o755)
	w.write("/etc/systemd/system/shiso-job-backup-other.service", "[Service]\nBindPaths=/var/backups/theirs:/run/shiso-job/folder\n")
	if !here.groupInUse(u, mine) {
		t.Error("the folder of another job does not count")
	}
}
