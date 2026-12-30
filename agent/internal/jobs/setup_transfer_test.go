package jobs

import (
	"bytes"
	"context"
	"os"
	"slices"
	"strconv"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	transferE41   = "/etc/systemd/system/shiso-job-transfer-e41.service"
	transferAsked = "/var/lib/shiso-jobs/shiso-job-transfer-e41"
	copiesFolder  = "/srv/copies"
)

func backupNumber(database string, number int64) statement.Setup {
	o := backupOf(database)
	o.Backup.DatabaseNumber = number
	return o
}

func (w *world) has(path string) bool {
	_, err := os.Lstat(w.s.at(path))
	return err == nil
}

// mayWrite: the transfer user of environment 41 may pass through the folder, and no more.
func (w *world) mayWrite(folder string) bool {
	w.t.Helper()
	f, err := os.Open(w.s.at(folder))
	if err != nil {
		return false
	}
	defer f.Close()
	list, err := getACL(f)
	if err != nil {
		w.t.Fatal(err)
	}
	uid, _ := strconv.ParseUint(strings.Fields(w.users["shiso-transfer-41"])[0], 10, 32)
	return slices.ContainsFunc(list, func(e aclEntry) bool { return e.Tag == aclUser && e.ID == uint32(uid) && e.Perm == 1 })
}

func TestTheSetupOfABackupSetsUpTheTransferJob(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	unit := w.read(transferE41)
	for _, want := range []string{
		"Description=SHISO transfer of backups: environment 41\n", "User=shiso-transfer-41\n",
		"ExecStart=/usr/local/bin/shiso-agent job run transfer --environment 41 --agent shiso-agent\n",
		"LimitCORE=0\n", "BindReadOnlyPaths=-/run/systemd/resolve -/run/resolvconf -/run/NetworkManager\n",
		"BindReadOnlyPaths=-/etc/shiso-agent/server.json\n", "BindReadOnlyPaths=" + transferAsked + ":/run/shiso-job/request\n",
		"BindReadOnlyPaths=-" + backupInto + "\n", "InaccessiblePaths=-/etc/odoo/odoo.conf\n",
		"ProtectSystem=strict\n", "ProtectHome=tmpfs\n", "TemporaryFileSystem=/run:ro /var:ro /srv:ro /mnt:ro /media:ro /etc/shiso-agent:ro\n",
		"RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\n", "CapabilityBoundingSet=\n", "NoNewPrivileges=yes\n",
		"SystemCallFilter=~io_uring_setup io_uring_enter io_uring_register\n",
	} {
		if !strings.Contains(unit, want) {
			t.Errorf("the unit lacks %q", want)
		}
	}
	if strings.Contains(unit, "SupplementaryGroups") || strings.Contains(unit, "\nBindPaths=") {
		t.Errorf("more than the backups:\n%s", unit)
	}
	if got, gid := w.owned[transferAsked], w.groups["shiso-transfer-41"]; got[1] != gid {
		t.Error("the request folder belongs to", got)
	}
	if control, _ := w.mayBe("shiso-job-transfer-e41.service"); !control {
		t.Error("SHISO cannot start it")
	}
	w.nextNumber()
	if r := w.looks(backupOf("prod")); result(r) != "nothing" {
		t.Error(result(r))
	}
}

// A setup that was cut off after the backup job, or one of an earlier version, gets its transfer job.
func TestASetupAddsTheTransferJobThatIsMissing(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	os.Remove(w.s.at(transferE41))
	w.nextNumber()
	if r := w.setsUp(backupOf("prod")); result(r) != "done" || !w.has(transferE41) {
		t.Fatal(result(r))
	}
}

func TestTheTransferJobGoesWithTheLastBackup(t *testing.T) {
	w := backupWorld(t)
	w.pg = `{"found":true,"strong":false,"databases":[["prod",true,true],["second",true,true]]}`
	w.write("/var/lib/odoo/.local/share/Odoo/filestore/second/a", "")
	w.write("/etc/odoo/odoo.conf", "[options]\n")
	for _, o := range []string{"prod", "second"} {
		number := int64(7)
		if o == "second" {
			number = 8
		}
		if r := w.setsUp(backupNumber(o, number)); result(r) != "done" {
			t.Fatal(result(r))
		}
		w.nextNumber()
	}
	const second = "BindReadOnlyPaths=-/var/backups/shiso/e41-d8\n"
	if !strings.Contains(w.read(transferE41), second) || !strings.Contains(w.read(transferE41), "BindReadOnlyPaths=-"+backupInto+"\n") {
		t.Fatal(w.read(transferE41))
	}
	one := backupNumber("second", 8)
	one.Action = "remove"
	if r := w.setsUp(one); result(r) != "done" {
		t.Fatal(result(r))
	}
	if strings.Contains(w.read(transferE41), second) || !w.has(transferE41) {
		t.Fatal("the folder of the removed backup is still bound")
	}
	w.nextNumber()
	if r := w.setsUp(noBackup()); result(r) != "done" {
		t.Fatal(result(r))
	}
	if w.has(transferE41) || w.has(transferAsked) {
		t.Error("the transfer job stayed")
	}
	if control, _ := w.mayBe("shiso-job-transfer-e41.service"); control {
		t.Error("SHISO may still start it")
	}
	if w.users["shiso-transfer-41"] == "" {
		t.Error("the user of the backups' group is gone")
	}
}

func TestNoSetupWhileTheTransferJobRuns(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.units["shiso-job-transfer-e41.service"] = map[string]string{"ActiveState": "active"}
	w.nextNumber()
	w.refusesBackup("is running", noBackup())
}

func TestCopyFoldersAreAgreedAtTheServer(t *testing.T) {
	w := backupWorld(t)
	before := w.read(yesPath)
	if strings.Contains(before, "copies_to") {
		t.Fatal("a yes without folders is as it was before", before)
	}
	for name, c := range map[string]struct{ folder, want string }{
		"not a full path":          {"srv/copies", "full path"},
		"not there":                {"/srv/nothing", "no folder"},
		"the backup folder":        {"/var/backups/shiso", "backup folder"},
		"inside the backup folder": {"/var/backups/shiso/x", "backup folder"},
		"above the backup folder":  {"/var/backups", "backup folder"},
		"SHISO's own":              {"/etc/shiso-agent", "SHISO"},
		"below home":               {"/home/deploy/x", "read-only"},
		"a link":                   {"/srv/link", "link"},
		"open to everybody":        {"/srv/open", "everybody"},
	} {
		w.write("/var/backups/shiso/x/a", "")
		w.write("/home/deploy/x/a", "")
		w.write("/srv/open/a", "")
		w.write("/srv/real/a", "")
		os.Chmod(w.s.at("/srv/open"), 0o777)
		if !w.has("/srv/link") {
			os.Symlink(w.s.at("/srv/real"), w.s.at("/srv/link"))
		}
		out, err := w.allowServer("yes\n", "--approval-key", signerA, "--copies-to", c.folder)
		if err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%s: %v\n%s", name, err, out)
		}
	}
	if w.read(yesPath) != before {
		t.Error("a refusal wrote")
	}
}

func TestTheTransferJobAndTheCopyFolders(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.write(copiesFolder+"/a", "")
	// Named after the environment was set up: its job gets the folder all the same.
	out, err := w.allowServer("yes\n", "--approval-key", signerA, "--copies-to", copiesFolder)
	if err != nil || !strings.Contains(out, copiesFolder) {
		t.Fatal(err, out)
	}
	if !strings.Contains(w.read(transferE41), "BindPaths=-"+copiesFolder+"/e41\n") || !w.mayWrite(copiesFolder) {
		t.Fatal(w.read(transferE41))
	}
	// Its own folder below the destination's folder, which only its user can open.
	uid := strings.Fields(w.users["shiso-transfer-41"])[0]
	if info, got, _, err := w.s.ownerOf(copiesFolder + "/e41"); err != nil || got != uid || info.Mode().Perm() != 0o700 {
		t.Error("the environment's folder", got, err)
	}
	if folders, err := w.s.Folders(41); err != nil || !slices.Equal(folders, []string{copiesFolder}) {
		t.Error(folders, err)
	}
	// Named once, it stays; a second time nothing changes.
	if out, err := w.allowServer("", "--approval-key", signerA); err != nil || !strings.Contains(out, "nothing changes") {
		t.Error(err, out)
	}
	w.nextNumber()
	if r := w.looks(backupOf("prod")); result(r) != "nothing" {
		t.Error(result(r))
	}
	// An empty value takes the last folder away.
	if out, err := w.allowServer("yes\n", "--approval-key", signerA, "--copies-to", ""); err != nil {
		t.Fatal(err, out)
	}
	if strings.Contains(w.read(transferE41), copiesFolder) || w.mayWrite(copiesFolder) || strings.Contains(w.read(yesPath), "copies_to") {
		t.Error("the folder stayed", w.read(transferE41))
	}
}

func TestRemovingTheTransferJobAndTheServer(t *testing.T) {
	w := backupWorld(t)
	w.write(copiesFolder+"/a", "")
	if out, err := w.allowServer("yes\n", "--approval-key", signerA, "--copies-to", copiesFolder); err != nil {
		t.Fatal(err, out)
	}
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	if !w.mayWrite(copiesFolder) {
		t.Fatal("the job cannot write copies")
	}
	out, err := w.removeServer("yes\n")
	if err != nil || strings.Contains(out, "STAYED") {
		t.Fatal(err, out)
	}
	if w.has(transferE41) || w.has(transferAsked) || w.mayWrite(copiesFolder) {
		t.Error("something of the transfer job stayed")
	}
}

// A move removes each job by its name; the last backup may have taken the transfer job away already.
func TestJobRemoveTransfer(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	for range 2 {
		var out bytes.Buffer
		if err := w.s.removeTransfer(context.Background(), "41", strings.NewReader("yes\n"), &out); err != nil {
			t.Fatal(err, out.String())
		}
		if w.has(transferE41) {
			t.Fatal("still there")
		}
	}
}

// A removal that fails in between can be run again, and leaves no transfer job behind.
func TestARemovalOfABackupThatWasCutOffRunsAgain(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	remove := func() error {
		return w.s.removeBackup(context.Background(), backupUnit{Name: "e41-d7"}, strings.NewReader("yes\n"), &bytes.Buffer{})
	}
	w.broken = true
	if err := remove(); err == nil {
		t.Fatal("the helper does not start")
	}
	w.broken = false
	if err := remove(); err != nil || w.has(transferE41) || w.has(backupE41) {
		t.Fatal(err)
	}
}

func TestRemovingTheServerWithAHelperFileThatNobodyCanRead(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.write("/etc/shiso-agent/helper.toml", "not toml [")
	out, _ := w.removeServer("yes\n")
	if w.has(transferE41) || w.has(backupE41) || strings.Contains(out, "shiso-job-backup-e41-d7.service is gone, but not") {
		t.Error(out)
	}
}
