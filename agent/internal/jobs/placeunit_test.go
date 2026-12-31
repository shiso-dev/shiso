package jobs

import (
	"fmt"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

func TestThePlaceUnitStartsAndShowsOnlyWhatIsItsOwn(t *testing.T) {
	unit := placeText(41, "1001")
	lines := strings.Split(unit, "\n")
	for _, want := range []string{
		"NoExecPaths=/ /var/tmp /opt/shiso/envs/41 /opt/shiso/envs/41/releases " + fetchStore41 + " /var/lib/shiso-deploy/41 /var/lib/shiso-jobs/shiso-job-place-e41",
		"TemporaryFileSystem=/run:ro /var:ro /opt/shiso/envs:ro", "BindPaths=/opt/shiso/envs/41", "ReadOnlyPaths=/opt/shiso/envs/41",
		"ReadWritePaths=/opt/shiso/envs/41/releases", "InaccessiblePaths=-/srv -/mnt -/media -/etc",
	} {
		found := false
		for _, line := range lines {
			found = found || line == want
		}
		if !found {
			t.Errorf("no line %q in:\n%s", want, unit)
		}
	}
}

// /opt stays in sight, so that the job can look at the way to its folder. The odoo.conf in it are hidden one by one, the
// job's own Odoo's and those of the others.
func TestThePlaceUnitHidesTheOdooConfsThatStayInSight(t *testing.T) {
	w := readyWorld(t)
	w.write("/opt/c/odoo.conf", "[options]\n")
	w.service("odoo-c.service", "other", "/usr/bin/odoo -c /opt/c/odoo.conf")
	if out, err := w.allow("yes", argsOf()); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	unit := w.read(unitDir + "/" + placeName(41) + ".service")
	if want := "\nInaccessiblePaths=-/srv -/mnt -/media -/etc -/opt/c/odoo.conf\n"; !strings.Contains(unit, want) {
		t.Errorf("no %q in:\n%s", want, unit)
	}
}

// A unit cannot name every path. Such an odoo.conf is refused, never left readable without a word. It can be another
// client's, so its name stays on the server: SHISO is only told where to read it.
func TestAnOdooConfThatAUnitCannotNameIsRefused(t *testing.T) {
	const path = "/opt/c%d/odoo.conf"
	w := readyWorld(t)
	w.write(path, "[options]\n")
	w.service("odoo-c.service", "other", "/usr/bin/odoo -c "+path)
	if out, err := w.allow("yes", argsOf()); err == nil || !strings.Contains(onTerminal(err), spelled(path)) {
		t.Errorf("on the server: %v\n%s", err, out)
	}
	r := w.looks(deploys())
	if said := fmt.Sprint(r); !strings.HasPrefix(result(r), "refused") || strings.Contains(said, "c%d") || !strings.Contains(said, "job last") {
		t.Errorf("to SHISO: %s", said)
	}
	if last := w.read(lastText); !strings.Contains(last, spelled(path)) || !strings.Contains(last, "odoo-c.service") {
		t.Errorf("job last: %s", last)
	}
	w.write("/opt/c d/odoo.conf", "[options]\n")
	if _, _, err := w.s.placeConfs(t.Context(), List{Conf: "/opt/c d/odoo.conf"}); err == nil || !strings.Contains(onTerminal(err), "/opt/c d/odoo.conf") {
		t.Errorf("a space: %v", err)
	}
}

// A doubled "/" is no odd path: the units hide the file under its plain name.
func TestAnOdooConfWithADoubledSlashIsHidden(t *testing.T) {
	w := readyWorld(t)
	w.write("/etc/odoo-c/odoo.conf", "[options]\n")
	w.service("odoo-c.service", "other", "/usr/bin/odoo -c /etc//odoo-c/odoo.conf")
	if out, err := w.allow("yes", argsOf()); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	if unit := w.read(fetchFile41); !strings.Contains(unit, " -/etc/odoo-c/odoo.conf") || strings.Contains(unit, "//") {
		t.Error(unit)
	}
}

// A stopped Odoo whose path has a space cannot be found: its start line is split there. The setup says that a service
// is not closed, and names it on the server only. That the deploys share with it is said apart, further up.
func TestAStoppedOdooThatCannotBeFoundIsSaid(t *testing.T) {
	w := readyWorld(t)
	w.write("/opt/c d/odoo.conf", "[options]\n")
	w.service("odoo-c.service", "other", "/usr/bin/odoo -c /opt/c d/odoo.conf")
	w.stop("odoo-c.service")
	says := func(r deploy.Result, want, also string) {
		t.Helper()
		said := strings.Join(r[deploy.Text], "\n")
		_, notice, there := strings.Cut(said, "NOT CLOSED")
		if result(r) != want || !there || !strings.Contains(said, also) || strings.Contains(notice, "odoo-c") {
			t.Errorf("to SHISO: %s\n%s", result(r), said)
		}
		if last := w.read(lastText); !strings.Contains(last, "odoo-c.service") {
			t.Errorf("job last: %s", last)
		}
	}
	says(w.looks(deploys()), "ready", "")
	if r := w.setsUp(deploys()); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.nextNumber()
	w.units[odoo]["DropInPaths"] = dropIn17 // systemd has read it
	says(w.looks(deploys()), "nothing", "nothing changes")
}

// The step before the job looks at every folder of the job, not only at the way to the environment's: the job itself
// sees the parents that systemd made for it, never the server's.
func TestTheFolderIsNotClosedWhenAnotherCanWriteOnAWayOfTheJob(t *testing.T) {
	for _, open := range []string{"/var/lib/shiso-jobs", "/var/lib/shiso-deploy", "/var/lib/shiso-jobs/fetch"} {
		s := server{root: t.TempDir(), uid: os.Getuid(), gid: os.Getgid()}
		for _, err := range []error{os.Chmod(s.root, 0o755), os.MkdirAll(s.root+open, 0o755), os.Chmod(s.root+open, 0o777)} {
			if err != nil {
				t.Fatal(err)
			}
		}
		if exit := s.closeFolder(List{Environment: 41}, int64(os.Getgid())); exit != 1 {
			t.Errorf("%s: exit %d", open, exit)
		}
		if _, err := os.Lstat(s.root + "/opt/shiso"); err == nil {
			t.Error(open + ": the folder was made")
		}
	}
}

// The step before the job makes nothing when somebody other than root could have chosen where the way leads.
func TestTheFolderIsNotClosedBehindALink(t *testing.T) {
	s := server{root: t.TempDir(), uid: os.Getuid(), gid: os.Getgid()}
	elsewhere := t.TempDir()
	for _, err := range []error{os.Chmod(s.root, 0o755), os.MkdirAll(s.root+"/opt", 0o755), os.Symlink(elsewhere, s.root+"/opt/shiso")} {
		if err != nil {
			t.Fatal(err)
		}
	}
	if exit := s.closeFolder(List{Environment: 41}, int64(os.Getgid())); exit != 1 {
		t.Errorf("exit %d", exit)
	}
	if left, err := os.ReadDir(elsewhere); err != nil || len(left) > 0 {
		t.Error("something was made behind the link", left, err)
	}
}
