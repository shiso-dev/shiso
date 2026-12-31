package jobs

import (
	"bytes"
	"context"
	"errors"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	restoreE41 = "/etc/systemd/system/shiso-job-restoretest-e41.service"
	codeFolder = "/opt/odoo/code"
	codeFile   = codeFolder + "/addons/sale.py"
)

// restoreWorld is backupWorld with a folder of code, and what a restore test reads of the server.
func restoreWorld(t *testing.T) *world {
	t.Helper()
	w := backupWorld(t)
	w.write("/etc/passwd", "root:x:0:0::/root:/bin/bash\nodoo:x:4041:4041::/var/lib/odoo:/bin/false\nanna:x:1001:1001::/home/deploy:/bin/sh\n")
	w.write("/proc/self/mountinfo", "22 1 8:1 / / rw,relatime - ext4 /dev/sda1 rw\n")
	w.write(codeFile, "code")
	return w
}

func restoreOf(code ...string) statement.Setup {
	return statement.Setup{Action: "allow", Part: "restoretest", Unit: odoo, RestoreTest: &statement.SetupRestoreTest{Code: code}}
}

func noRestore() statement.Setup {
	return statement.Setup{Action: "remove", Part: "restoretest", Unit: odoo}
}

func (w *world) chmod(path string, mode os.FileMode) {
	w.t.Helper()
	if err := os.Chmod(w.s.at(path), mode); err != nil {
		w.t.Fatal(err)
	}
}

// neighbour is a second Odoo, of the user other or of the same one.
func (w *world) neighbour(user, conf string) {
	w.t.Helper()
	w.write("/etc/odoo/b.conf", conf)
	w.service("odoo-b.service", user, "/usr/bin/odoo -c /etc/odoo/b.conf")
}

func TestTheSetupOfARestoreTest(t *testing.T) {
	w := restoreWorld(t)
	before := w.besides()
	seen := w.looks(restoreOf(codeFolder))
	if result(seen) != "ready" || w.besides() != before {
		t.Fatal(result(seen))
	}
	if again := w.looks(restoreOf(codeFolder)); sum(again) != sum(seen) {
		t.Error("another text the second time")
	}
	if r := w.setsUp(restoreOf(codeFolder)); result(r) != "done" {
		t.Fatal(result(r))
	}
	unit := w.read(restoreE41)
	for _, want := range []string{"User=shiso-test-41", "--code " + codeFolder + ":", "--closed /etc/odoo/odoo.conf", "--closed /var/lib/odoo/.local/share/Odoo/filestore"} {
		if !strings.Contains(unit, want) {
			t.Errorf("not in the unit: %s\n%s", want, unit)
		}
	}
	if strings.Contains(unit, "job allow restoretest") {
		t.Error("the unit names a command that is gone")
	}
	if w.comments["shiso-test-41"] != testComment {
		t.Error("no comment on the user")
	}
	if control, _ := w.mayBe("shiso-job-restoretest-e41.service"); !control {
		t.Error("SHISO cannot start it")
	}
	w.nextNumber()
	if r := w.looks(restoreOf(codeFolder)); result(r) != "nothing" {
		t.Error(result(r), r[deploy.Text])
	}
	// New code that the test cannot read: there is something to do again.
	w.chmod(codeFile, 0o600)
	if r := w.looks(restoreOf(codeFolder)); result(r) != "ready" {
		t.Error("new code:", result(r))
	}
	if r := w.setsUp(restoreOf(codeFolder)); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.nextNumber()
	if r := w.looks(restoreOf(codeFolder)); result(r) != "nothing" {
		t.Error("opened already:", result(r), r[deploy.Text])
	}
}

func TestNoRestoreTestThatOpensMore(t *testing.T) {
	for name, c := range map[string]struct {
		want   string
		code   string
		change func(w *world)
	}{
		"a web server": {"is not an Odoo", codeFolder, func(w *world) { w.service(odoo, "odoo", "/usr/sbin/webserver -c /etc/odoo/odoo.conf") }},
		"a service of another environment": {"belongs to environment 40", codeFolder, func(w *world) {
			w.write("/etc/systemd/system/shiso-job-backup-e40-d3.service", "Description=SHISO backup of "+odoo+": database prod\n")
		}},
		"a unit that somebody else can write": {"other than root", codeFolder, func(w *world) { w.chmod("/etc/systemd/system/"+odoo, 0o666) }},
		"two names with one number":           {"shares its number", codeFolder, func(w *world) { w.users["alias"] = "4041 alias" }},
		"a user that somebody else made":      {"did not make", codeFolder, func(w *world) { w.users["shiso-test-41"], w.groups["shiso-test-41"] = "990 shiso-test-41", "990" }},
		"a folder of the system":              {"/etc is not for", "/etc/odoo", func(*world) {}},
		"a home":                              {"home of the user anna", "/home/deploy", func(w *world) { w.write("/home/deploy/x.py", "") }},
		"code that Odoo cannot reach": {"cannot reach", codeFolder, func(w *world) {
			w.s.reach = func(_ accountOf, path string) error {
				if strings.HasSuffix(path, codeFolder) {
					return errors.New("permission denied")
				}
				return nil
			}
		}},
		"a file that Odoo cannot read": {"cannot read", codeFolder, func(w *world) {
			w.chmod(codeFile, 0o600)
			w.s.reach = func(_ accountOf, path string) error {
				if path == codeFile {
					return errors.New("permission denied")
				}
				return nil
			}
		}},
		"a second name of a file": {"second name", codeFolder, func(w *world) {
			w.chmod(codeFile, 0o600)
			if err := os.Link(w.s.at(codeFile), w.s.at("/opt/odoo/other.py")); err != nil {
				w.t.Fatal(err)
			}
		}},
		"an Odoo of the same user that cannot be read": {"odoo-b.service", codeFolder, func(w *world) { w.neighbour("odoo", "planted-secret\n") }},
		"the data of another Odoo": {"stays closed", "/opt/b", func(w *world) {
			w.write("/opt/b/data/filestore/x", "")
			w.neighbour("other", "[options]\ndata_dir = /opt/b/data\n")
		}},
		"a root unit whose Odoo runs as this user": {"odoo-b.service", codeFolder, func(w *world) {
			w.write("/etc/odoo/b.conf", "planted-secret\n")
			w.service("odoo-b.service", "root", "/usr/bin/odoo -c /etc/odoo/b.conf")
			w.runsAs(w.units["odoo-b.service"]["MainPID"], "4041")
		}},
		"a disk that the job may not write": {"may not write", codeFolder, func(w *world) {
			w.chmod(codeFile, 0o600)
			w.s.readOnly = func(string) bool { return true }
		}},
	} {
		t.Run(name, func(t *testing.T) {
			w := restoreWorld(t)
			if r := w.looks(restoreOf(codeFolder)); result(r) != "ready" {
				t.Fatal("without the change:", result(r))
			}
			c.change(w)
			before := w.besides()
			r := w.looks(restoreOf(c.code))
			if got := result(r); !strings.HasPrefix(got, "refused") || !strings.Contains(got, c.want) {
				t.Errorf("want a refusal with %q, got %s", c.want, got)
			}
			if w.besides() != before {
				t.Error("a refused look changed something")
			}
		})
	}
}

// A client's own names and what the server's administrator could paste do not go to SHISO.
func TestLinesOfARestoreTestStayOnTheServer(t *testing.T) {
	w := restoreWorld(t)
	w.users["shiso-test-41"], w.groups["shiso-test-41"] = "990 shiso-test-41", "990"
	r := w.looks(restoreOf(codeFolder))
	if strings.Contains(result(r), "usermod") || !strings.Contains(w.read(lastText), "usermod -l shiso-old-990 shiso-test-41") {
		t.Error(result(r), w.read(lastText))
	}
}

func TestTheFilesOfEveryOdooStayClosed(t *testing.T) {
	w := restoreWorld(t)
	w.write("/usr/local/other/filestore/x", "")
	w.write("/usr/local/etc/b.conf", "[options]\ndata_dir = /usr/local/other\n")
	w.service("odoo-b.service", "other", "/usr/bin/odoo -c /usr/local/etc/b.conf")
	if r := w.setsUp(restoreOf(codeFolder)); result(r) != "done" {
		t.Fatal(result(r))
	}
	unit := w.read(restoreE41)
	for _, want := range []string{"--closed /usr/local/etc/b.conf", "--closed /usr/local/other/filestore"} {
		if !strings.Contains(unit, want) {
			t.Errorf("not closed: %s\n%s", want, unit)
		}
	}
}

func TestARestoreTestIsTakenAway(t *testing.T) {
	w := restoreWorld(t)
	if r := w.looks(noRestore()); result(r) != "nothing" { // nothing there to take away
		t.Error(result(r))
	}
	o := restoreOf(codeFolder)
	o.Control = true
	if r := w.setsUp(o); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, _ := w.mayBe(odoo); !control {
		t.Error("no tick")
	}
	w.nextNumber()
	if r := w.setsUp(noRestore()); result(r) != "done" {
		t.Fatal(result(r))
	}
	if _, err := os.Lstat(w.s.at(restoreE41)); err == nil {
		t.Error("the unit stayed")
	}
	if control, _ := w.mayBe(odoo); control {
		t.Error("the tick stayed")
	}
	if control, _ := w.mayBe("shiso-job-restoretest-e41.service"); control {
		t.Error("still listed")
	}
	if w.users["shiso-test-41"] == "" {
		t.Error("the user is gone")
	}
}

// The group is asked about again when the test is there already.
func TestAMemberOfTheTestsGroupIsRefused(t *testing.T) {
	w := restoreWorld(t)
	if r := w.setsUp(restoreOf(codeFolder)); result(r) != "done" {
		t.Fatal(result(r))
	}
	run := w.s.run
	w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		if name == "getent" && args[0] == "group" && args[len(args)-1] == "shiso-test-41" {
			return "shiso-test-41:x:990:anna\n", nil
		}
		return run(ctx, uid, name, args...)
	}
	w.nextNumber()
	if r := w.looks(restoreOf(codeFolder)); !strings.Contains(result(r), "has members") {
		t.Error(result(r))
	}
}

// The names of files in the code are Odoo's user's choice, and do not go to SHISO.
func TestTheNameOfAFileIsNotRepeated(t *testing.T) {
	w := restoreWorld(t)
	file := codeFolder + "/run this now.py"
	w.write(file, "x")
	f, err := os.Open(w.s.at(file))
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	// Somebody else's mask lets nobody but the owner read it.
	if err := setACL(f, []aclEntry{{aclOwner, 6, aclNobody}, {aclUser, 4, 1234}, {aclGroup, 0, aclNobody}, {aclMask, 0, aclNobody}, {aclOther, 0, aclNobody}}); err != nil {
		t.Skip("no access lists here:", err)
	}
	r := w.looks(restoreOf(codeFolder))
	if got := result(r); !strings.HasPrefix(got, "refused") || strings.Contains(got, "run this now") || !strings.Contains(w.read(lastText), "run this now") {
		t.Error(got)
	}
}

// The name of a neighbour's folder is its user's choice, and does not go to SHISO.
func TestANeighboursNameIsNotRepeated(t *testing.T) {
	w := restoreWorld(t)
	w.write(codeFolder+"/run this now/x", "")
	w.neighbour("other", "[options]\ndata_dir = "+codeFolder+"/run this now\n")
	r := w.looks(restoreOf(codeFolder))
	if got := result(r); !strings.HasPrefix(got, "refused") || strings.Contains(got, "run this now") || !strings.Contains(w.read(lastText), "run this now") {
		t.Error(got)
	}
}

// One that was allowed by hand under another name keeps it.
func TestARestoreTestThatWasNamedByHand(t *testing.T) {
	w := restoreWorld(t)
	if r := w.setsUp(restoreOf(codeFolder)); result(r) != "done" {
		t.Fatal(result(r))
	}
	const byHand = "/etc/systemd/system/shiso-job-restoretest-acme.service"
	if err := os.Rename(w.s.at(restoreE41), w.s.at(byHand)); err != nil {
		t.Fatal(err)
	}
	w.nextNumber()
	if r := w.setsUp(restoreOf(codeFolder)); result(r) != "done" {
		t.Fatal(result(r))
	}
	if _, err := os.Lstat(w.s.at(restoreE41)); err == nil {
		t.Error("a second unit for one environment")
	}
}

func TestTheRestoreTestIsNoLongerTyped(t *testing.T) {
	err := Command(context.Background(), []string{"allow", "restoretest", "--name", "a"}, strings.NewReader(""), &bytes.Buffer{})
	if err == nil || err.Error() != usage || strings.Contains(usage, "allow restoretest") {
		t.Error(err)
	}
}

// A new environment with the numbers of an earlier SHISO's finds its backups, and is told what to do.
func TestTheBackupsOfAnEarlierSHISOAreNotTaken(t *testing.T) {
	w := backupWorld(t)
	w.write(finishedOne, "{}")
	w.refusesBackup("move", backupOf("prod"))
	if !strings.Contains(w.read(lastText), "mv "+backupInto+" ") {
		t.Error(w.read(lastText))
	}
}
