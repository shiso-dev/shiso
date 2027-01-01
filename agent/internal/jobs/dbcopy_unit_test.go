package jobs

// The unit that copies the databases of an environment, puts them back and drops the copies: what setting up
// deploys makes for it, and what else has to know it.

import (
	"os"
	"regexp"
	"strings"
	"testing"
	"time"
)

const (
	copyUnit41  = "shiso-job-try-copy-e41.service"
	copyFile41  = "/etc/systemd/system/" + copyUnit41
	copyOrder41 = "/var/lib/shiso-deploy/41/update.json"
)

// copyUnit is the text of the unit, which setting up must have written.
func (w *world) copyUnit() string {
	w.t.Helper()
	text := w.read(copyFile41)
	if text == "" {
		w.t.Fatalf("not built: setting up deploys wrote no %s", copyFile41)
	}
	return text
}

var runtimeMax = regexp.MustCompile(`(?m)^RuntimeMaxSec=(.+)$`)

// It runs as Odoo's user, gets the order as a credential that systemd reads as root, and reaches the database only.
func TestAllowDeployMakesTheCopyJob(t *testing.T) {
	w := allowedWorld(t)
	unit := w.copyUnit()
	lines(t, unit, true, "\nUser=odoo\n", "\nSupplementaryGroups=4041\n",
		"\nExecStart=/usr/local/bin/shiso-agent job run try-copy --environment 41 --name acme-prod --python /usr/bin/python3 --odoo /opt/odoo/odoo-bin\n",
		"\nLoadCredential=job:"+copyOrder41+"\n", "\nEnvironment=PYTHONPATH="+ourPath+"\n",
		"KillMode=control-group", "LimitCORE=0", "NoNewPrivileges=yes", "CapabilityBoundingSet=\n", "ProtectSystem=strict", "PrivateTmp=yes",
		"PrivateNetwork=yes", "RestrictAddressFamilies=AF_UNIX\n", "BindReadOnlyPaths=-/run/postgresql\n")
	lines(t, unit, false, "[Install]", "ReadWritePaths", "BindPaths", "planted-secret", "User=root", "DynamicUser", "IPAddressAllow")
	if n := strings.Count(w.read("/etc/shiso-agent/helper.toml"), copyUnit41); n != 0 {
		t.Errorf("the helper has it %d times: only root's job starts it", n)
	}
	// The order may allow a day for each database: systemd must not end the copy before that.
	m := runtimeMax.FindStringSubmatch(unit)
	if m == nil {
		t.Fatalf("no RuntimeMaxSec in\n%s", unit)
	}
	if d, err := time.ParseDuration(strings.NewReplacer("min", "m", " ", "").Replace(m[1])); err != nil || d < 24*time.Hour {
		t.Errorf("RuntimeMaxSec=%s ends a copy that an order allows: at least 24 h", m[1])
	}
	if out, err := w.allow("", argsOf()); err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("%v\n%s", err, out)
	}
}

func TestTheCopyUnitReachesALoopbackDatabaseOnly(t *testing.T) {
	w := readyWorld(t)
	w.write("/etc/odoo/odoo.conf", w.read("/etc/odoo/odoo.conf")+"db_host = 127.0.0.1\n")
	w.mustAllow(argsOf())
	unit := w.copyUnit()
	lines(t, unit, true, "IPAddressDeny=any", "IPAddressAllow=localhost", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\n")
	lines(t, unit, false, "PrivateNetwork")
}

func TestRemovingTheDeploysTakesTheCopyJobAway(t *testing.T) {
	w := allowedWorld(t)
	w.copyUnit()
	if out, err := w.remove("yes"); err != nil {
		t.Fatal(err, out)
	}
	if w.read(copyFile41) != "" {
		t.Errorf("%s is still there", copyFile41)
	}
}

// Taken away while the unit writes a database, the server would lose sight of the copy.
func TestNothingIsSetUpOrRemovedWhileTheCopyJobRuns(t *testing.T) {
	w := allowedWorld(t)
	w.copyUnit()
	w.units[copyUnit41] = map[string]string{"Id": copyUnit41, "LoadState": "loaded", "ActiveState": "activating", "MainPID": "0"}
	if _, err := w.remove("yes"); err == nil || !strings.Contains(err.Error(), "running") || w.read(copyFile41) == "" {
		t.Errorf("removed while it runs: %v", err)
	}
	if out, err := w.allow("yes", argsOf()); err == nil || !strings.Contains(err.Error(), "running") {
		t.Errorf("set up anew while it runs: %v\n%s", err, out)
	}
}

// The databases that the role reaches are judged by who else uses them: our own unit as Odoo's user is nobody else.
func TestTheCopyJobCountsAsOurOwn(t *testing.T) {
	w := allowedWorld(t)
	w.copyUnit()
	p := properties{"FragmentPath": {copyFile41}, "DropInPaths": {""}}
	if !w.s.ownJob(copyUnit41, 41, p) {
		t.Errorf("%s is not taken for our own job", copyUnit41)
	}
	if w.s.ownJob(copyUnit41, 42, p) {
		t.Errorf("%s counts for another environment too", copyUnit41)
	}
	if w.s.ownJob(copyUnit41, 41, properties{"FragmentPath": {copyFile41}, "DropInPaths": {"/etc/systemd/system/x.d/y.conf"}}) {
		t.Error("with a drop-in of somebody's it is not our own")
	}
}

// A run is refused before Odoo is stopped when the unit is not as this version writes it, or systemd has not read it.
func TestARunNeedsTheCopyUnitAsItWasSetUp(t *testing.T) {
	for name, spoil := range map[string]func(d *deploying){
		"changed": func(d *deploying) { d.write(copyFile41, d.copyUnit()+"User=root\n") },
		"gone": func(d *deploying) {
			d.copyUnit()
			if err := os.Remove(d.s.at(copyFile41)); err != nil {
				d.t.Fatal(err)
			}
		},
		"not read": func(d *deploying) {
			d.copyUnit()
			d.units[copyUnit41] = map[string]string{"Id": copyUnit41, "LoadState": "loaded", "ActiveState": "inactive", "MainPID": "0", "NeedDaemonReload": "yes"}
		},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			spoil(d)
			d.ends("set_up_again")
		})
	}
}
