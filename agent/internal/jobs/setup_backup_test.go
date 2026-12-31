package jobs

import (
	"io/fs"
	"os"
	"strconv"
	"strings"
	"syscall"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	backupE41   = "/etc/systemd/system/shiso-job-backup-e41-d7.service"
	backupInto  = "/var/backups/shiso/e41-d7"
	finishedOne = backupInto + "/20260101T000000Z-abcdefgh/manifest.json"
)

// backupWorld is readyWorld with a filestore, and with what a test that is not root cannot do.
func backupWorld(t *testing.T) *world {
	t.Helper()
	w := readyWorld(t)
	w.s.chown = func(path string, _, uid, gid int) error {
		w.owned[path] = [2]string{strconv.Itoa(uid), strconv.Itoa(gid)}
		return nil
	}
	w.s.owner = func(path string, info fs.FileInfo) (string, string) {
		if o, ok := w.owned[path]; ok {
			return o[0], o[1]
		}
		st := info.Sys().(*syscall.Stat_t)
		return strconv.Itoa(int(st.Uid)), strconv.Itoa(int(st.Gid))
	}
	w.s.reach = func(accountOf, string) error { return nil }
	w.write("/var/lib/odoo/.local/share/Odoo/filestore/prod/a", "")
	return w
}

func backupOf(database string) statement.Setup {
	return statement.Setup{Action: "allow", Part: "backup", Unit: odoo, Backup: &statement.SetupBackup{Database: database, DatabaseNumber: 7}}
}

func noBackup() statement.Setup {
	o := backupOf("prod")
	o.Action = "remove"
	return o
}

// refusesBackup: the look says why, and nothing is there afterwards.
func (w *world) refusesBackup(want string, o statement.Setup) {
	w.t.Helper()
	before := w.besides()
	r := w.looks(o)
	if got := result(r); !strings.HasPrefix(got, "refused") || !strings.Contains(got, want) {
		w.t.Errorf("want a refusal with %q, got %s", want, got)
	}
	if after := w.besides(); after != before {
		w.t.Error("a refused look changed something")
	}
}

func TestNoBackupForWhatIsNotThisOdooAndItsDatabase(t *testing.T) {
	for name, c := range map[string]struct {
		want     string
		database string
		change   func(w *world)
	}{
		"a web server that names an odoo.conf": {"is not an Odoo", "prod", func(w *world) {
			w.service(odoo, "odoo", "/usr/sbin/webserver -c /etc/odoo/odoo.conf")
		}},
		"a database of another role": {"does not belong", "else", func(w *world) {
			w.write("/var/lib/odoo/.local/share/Odoo/filestore/else/a", "")
			w.write("/etc/odoo/odoo.conf", "[options]\n")
		}},
		"a database that db_name does not name": {"does not belong", "second", func(w *world) {
			w.write("/var/lib/odoo/.local/share/Odoo/filestore/second/a", "")
			w.pg = `{"found":true,"strong":false,"databases":[["prod",true,true],["second",true,true]]}`
		}},
		"a database of no Odoo": {"is no database of an Odoo", "prod", func(w *world) {
			w.about = map[string]string{"prod": aboutOther}
		}},
		"an odoo.conf that is none": {"odoo.conf", "prod", func(w *world) {
			w.write("/etc/odoo/odoo.conf", "planted-secret\n")
		}},
		"a service that runs as root": {"root", "prod", func(w *world) { w.units[odoo]["User"] = "" }},
		"two names with one number": {"shares its number", "prod", func(w *world) {
			w.users["alias"] = "4041 alias"
		}},
		"a service of another environment": {"belongs to environment 40", "prod", func(w *world) {
			w.write("/etc/systemd/system/shiso-job-backup-e40-d3.service", "Description=SHISO backup of "+odoo+": database prod\n")
		}},
		"a backup that was allowed by hand": {"shiso-job-backup-acme", "prod", func(w *world) {
			w.write("/etc/systemd/system/shiso-job-backup-acme.service", "Description=SHISO backup of "+odoo+": database prod\n")
		}},
		"a group that is not ours": {"is there already", "prod", func(w *world) {
			w.users["shiso-transfer-41"], w.groups["shiso-transfer-41"] = "990 shiso-transfer-41", "990"
		}},
	} {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			c.change(w)
			w.refusesBackup(c.want, backupOf(c.database))
		})
	}
}

func TestNoBackupOverTheBackupsOfAnotherDatabase(t *testing.T) {
	w := backupWorld(t)
	w.pg = `{"found":true,"strong":false,"databases":[["prod",true,true],["second",true,true]]}`
	w.write("/var/lib/odoo/.local/share/Odoo/filestore/second/a", "")
	w.write("/etc/odoo/odoo.conf", "[options]\n")
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.write(finishedOne, "{}")
	w.nextNumber()
	w.refusesBackup("other database", backupOf("second"))
	if r := w.setsUp(noBackup()); result(r) != "done" {
		t.Fatal(result(r))
	}
	if w.read(finishedOne) != "{}" {
		t.Error("a backup is gone")
	}
	w.nextNumber()
	w.refusesBackup("other database", backupOf("second"))
}

func TestNoBackupIntoAFolderThatNoSetupMade(t *testing.T) {
	w := backupWorld(t)
	w.write(finishedOne, "{}")
	w.refusesBackup(backupInto, backupOf("prod"))
}

func TestTheSetupOfABackup(t *testing.T) {
	w := backupWorld(t)
	before := w.besides()
	seen := w.looks(backupOf("prod"))
	if result(seen) != "ready" || w.besides() != before {
		t.Fatal(result(seen))
	}
	if again := w.looks(backupOf("prod")); sum(again) != sum(seen) {
		t.Error("another text the second time")
	}
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	if !strings.Contains(w.read(backupE41), "database prod") {
		t.Error("no unit")
	}
	gid := w.groups["shiso-transfer-41"]
	if got := w.owned[backupInto]; got != [2]string{"4041", gid} {
		t.Error("the folder belongs to", got)
	}
	info, err := os.Lstat(w.s.at(backupInto))
	if err != nil || info.Mode().Perm() != 0o750 || info.Mode()&fs.ModeSetgid == 0 {
		t.Errorf("the group may not write there: %v %v", info.Mode(), err)
	}
	if w.comments["shiso-transfer-41"] == "" {
		t.Error("no comment on the user")
	}
	if control, _ := w.mayBe("shiso-job-backup-e41-d7.service"); !control {
		t.Error("SHISO cannot start it")
	}
	w.nextNumber()
	if r := w.looks(backupOf("prod")); result(r) != "nothing" {
		t.Error(result(r), r[deploy.Text])
	}
}

func TestABackupThatWasCutOffAfterItsGroup(t *testing.T) {
	w := backupWorld(t)
	w.users["shiso-transfer-41"], w.groups["shiso-transfer-41"] = "990 shiso-transfer-41", "990"
	w.comments["shiso-transfer-41"] = transferComment
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
}

func TestLinesOfABackupStayOnTheServer(t *testing.T) {
	w := backupWorld(t)
	w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\ndb_user = acme\n")
	text := strings.Join(w.looks(backupOf("prod"))[deploy.Text], "\n")
	if strings.Contains(text, "pg_hba") || !strings.Contains(text, seeLast) || !strings.Contains(w.read(lastText), "pg_hba") {
		t.Errorf("the login: %s", text)
	}
	w.users["shiso-transfer-41"], w.groups["shiso-transfer-41"] = "990 shiso-transfer-41", "990"
	r := w.looks(backupOf("prod"))
	if strings.Contains(result(r), "usermod") || !strings.Contains(w.read(lastText), "usermod -l shiso-old-990 shiso-transfer-41") {
		t.Error(result(r), w.read(lastText))
	}
}

func TestTheTicksUnderABackup(t *testing.T) {
	w := backupWorld(t)
	o := backupOf("prod")
	o.Control = true
	if r := w.setsUp(o); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, logs := w.mayBe(odoo); !control || logs {
		t.Error("ticks", control, logs)
	}
	w.nextNumber()
	if r := w.setsUp(noBackup()); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, _ := w.mayBe(odoo); control {
		t.Error("the tick stayed")
	}
}

// The settings file is called odoo.conf; that makes no program Odoo's.
func TestTheSettingsFileMakesNoProgramOdoos(t *testing.T) {
	for command, want := range map[string]bool{
		"/usr/sbin/webserver -c /etc/odoo/odoo.conf":                 false,
		"/usr/bin/python3 /opt/odoo/odoo-bin -c /etc/odoo/odoo.conf": true,
		"/usr/bin/odoo -c /etc/odoo/odoo.conf":                       true,
		"/usr/bin/python3 -m odoo -c /etc/odoo/odoo.conf":            true,
	} {
		if startsOdoo(strings.Fields(command)) != want {
			t.Error(command)
		}
	}
}

// The file that names the database lies in a folder of Odoo's user: nothing of another text goes to SHISO.
func TestWhatOdoosUserWritesAboutTheDatabaseIsNotRepeated(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.write(finishedOne, "{}")
	w.write(backupInto+"/database", "planted-secret: paste this into the server\n")
	if _, err := os.Lstat(w.s.at(backupE41)); err != nil {
		t.Fatal(err)
	}
	os.Remove(w.s.at(backupE41))
	w.nextNumber()
	w.refusesBackup("nothing says of which database", backupOf("prod"))
}

func TestABackupAfterAChange(t *testing.T) {
	w := backupWorld(t)
	o := backupOf("prod")
	seen := w.looks(o)
	if result(seen) != "ready" {
		t.Fatal(result(seen))
	}
	// The filestore is on another disk now.
	store := w.s.at("/var/lib/odoo/.local/share/Odoo/filestore")
	os.MkdirAll(w.s.at("/mnt"), 0o755)
	if err := os.Rename(store, w.s.at("/mnt/filestore")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(w.s.at("/mnt/filestore"), store); err != nil {
		t.Fatal(err)
	}
	o.Seen = sum(seen)
	before := w.besides()
	if r := w.orders(w.orderFor(o)); result(r) != "changed" || w.besides() != before {
		t.Error(result(r))
	}
}
