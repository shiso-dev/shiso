package jobs

// The lines for the login of a backup, when another Odoo of the server uses the same database role.

import (
	"bytes"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

const (
	sameRoleText = "odoo-b.service logs in to PostgreSQL as the same role clientb"
	loginLines   = "pg_hba.conf, above"
)

// sharedWorld is a backup whose odoo.conf names the role of another user, without a login for it.
func sharedWorld(t *testing.T) *world {
	w := backupWorld(t)
	w.users["clientb"] = "4044 clientb"
	w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\ndb_user = clientb\n")
	return w
}

func (w *world) otherOdoo(user, conf string) {
	w.write("/etc/odoo/b.conf", "[options]\n"+conf)
	w.service("odoo-b.service", user, "/usr/bin/odoo -c /etc/odoo/b.conf")
}

func TestNoLoginLinesForTheRoleOfAnotherUsersOdoo(t *testing.T) {
	for name, c := range map[string]struct {
		change func(*world)
		shared bool
	}{
		"the settings file names the role": {func(w *world) { w.otherOdoo("clientb", "") }, true},
		"the rewritten command line names it": {func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\n")
			w.write("/proc/"+w.units[odoo]["MainPID"]+"/cmdline", "/usr/bin/python3\x00/opt/odoo/odoo-bin\x00-c\x00/etc/odoo/odoo.conf\x00--db_user=clientb\x00")
			w.otherOdoo("clientb", "")
		}, true},
		"the other one is stopped": {func(w *world) { w.otherOdoo("clientb", ""); w.stop("odoo-b.service") }, true},
		"an Odoo of the same user": {func(w *world) { w.otherOdoo("odoo", "db_user = clientb\n") }, false},
		"another port":             {func(w *world) { w.otherOdoo("clientb", "db_port = 5433\n") }, false},
		"another socket": {func(w *world) {
			w.folder("/run/other", 0o755)
			w.otherOdoo("clientb", "db_host = /run/other\n")
		}, false},
		"another Odoo that cannot be read": {func(w *world) {
			w.users["clientc"] = "4045 clientc"
			w.service("odoo-c.service", "clientc", "/usr/bin/odoo")
		}, false},
	} {
		t.Run(name, func(t *testing.T) {
			w := sharedWorld(t)
			c.change(w)
			r := w.looks(backupOf("prod"))
			if result(r) != "ready" {
				t.Fatal(result(r))
			}
			text, last := strings.Join(r[deploy.Text], "\n"), w.read(lastText)
			if got := strings.Contains(text, sameRoleText); got != c.shared {
				t.Errorf("named %v, want %v:\n%s", got, c.shared, text)
			}
			if got := strings.Contains(last, loginLines); got == c.shared {
				t.Errorf("lines %v:\n%s", got, last)
			}
			if !c.shared && !strings.Contains(last, "the role of another client") {
				t.Errorf("no warning:\n%s", last)
			}
		})
	}
}

func TestNoLoginLinesForATypedBackupOfSuchARole(t *testing.T) {
	w := sharedWorld(t)
	w.otherOdoo("clientb", "")
	var out bytes.Buffer
	u := backupUnit{Name: "acme", Service: odoo, Database: "prod", Folder: "/var/backups/shiso/acme"}
	_ = w.s.allowBackup(t.Context(), u, "41", "shiso-agent", strings.NewReader("no\n"), &out)
	if !strings.Contains(out.String(), sameRoleText) || strings.Contains(out.String(), loginLines) {
		t.Error(out.String())
	}
}

func TestABackupThatIsThereNamesAnOdooThatCameLater(t *testing.T) {
	w := sharedWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.otherOdoo("clientb", "")
	w.nextNumber()
	r := w.looks(backupOf("prod"))
	if text := strings.Join(r[deploy.Text], "\n"); result(r) != "nothing" || !strings.Contains(text, sameRoleText) {
		t.Error(result(r), text)
	}
	if last := w.read(lastText); strings.Contains(last, loginLines) {
		t.Error(last)
	}
}

// One unit of root's can run the Odoo of this user and that of another.
func TestNoLoginLinesForTheRoleOfAnOdooBesideThisUsers(t *testing.T) {
	w := sharedWorld(t)
	w.write("/etc/odoo/b.conf", "[options]\n")
	w.write("/etc/odoo/a.conf", "[options]\n")
	w.service("supervisor.service", "root", "/usr/bin/supervisord")
	for pid, of := range map[string][2]string{"800": {"4041", "/etc/odoo/a.conf"}, "801": {"4044", "/etc/odoo/b.conf"}} {
		w.write("/proc/"+pid+"/cmdline", "/usr/bin/odoo\x00-c\x00"+of[1]+"\x00")
		w.write("/proc/"+pid+"/environ", "LANG=C\x00")
		w.runsAs(pid, of[0])
	}
	w.write("/sys/fs/cgroup/system.slice/supervisor.service/cgroup.procs", w.units["supervisor.service"]["MainPID"]+"\n800\n801\n")
	r := w.looks(backupOf("prod"))
	text := strings.Join(r[deploy.Text], "\n")
	if result(r) != "ready" || !strings.Contains(text, "supervisor.service logs in to PostgreSQL as the same role clientb") || strings.Contains(w.read(lastText), loginLines) {
		t.Error(result(r), text)
	}
}
