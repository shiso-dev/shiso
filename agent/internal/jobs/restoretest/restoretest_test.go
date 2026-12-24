package restoretest

import (
	"bytes"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// These tests run outside the closed place, so the job has to notice that.
func TestOutsideEveryWayIsNamed(t *testing.T) {
	conf := filepath.Join(t.TempDir(), "odoo.conf")
	os.WriteFile(conf, nil, 0o600)
	open := strings.Join(waysOut(1, []string{conf, "/nothing/here"}), "\n")
	for _, want := range []string{"unix sockets: they can be made\n", "pairs of them", conf + " can be opened", "whole server", "processes:"} {
		if !strings.Contains(open+"\n", want) {
			t.Errorf("%q is not in:\n%s", want, open)
		}
	}
	if strings.Contains(open, "/nothing/here") {
		t.Error(open)
	}
}

func newJob(t *testing.T) job {
	j := job{environment: "41", port: 1, request: t.TempDir(), folder: t.TempDir()}
	j.waysOut = func(int, []string) []string { return []string{"the network: open"} }
	return j
}

func TestAnOpenPlaceEndsTheTest(t *testing.T) {
	j := newJob(t)
	const id = "0123456789abcdef0123456789abcdef"
	os.WriteFile(filepath.Join(j.request, deploy.RequestFile), []byte(deploy.NewCheck(id)), 0o600)
	var out bytes.Buffer
	if code := j.run(t.Context(), &out); code != 0 {
		t.Errorf("exit %d", code)
	}
	g := deploy.Gather{ID: id}
	for _, line := range strings.Split(strings.TrimSpace(out.String()), "\n") {
		if _, err := g.Add(line); err != nil {
			t.Fatalf("%v: %s", err, line)
		}
	}
	if g.Result["result"][0] != "refused" || !strings.Contains(g.Result["reason"][0], "the network: open") {
		t.Errorf("%v", g.Result)
	}
	if left, _ := os.ReadDir(j.folder); len(left) > 0 {
		t.Errorf("made before the look: %v", left)
	}
	if left, _ := os.ReadDir(j.request); len(left) > 0 {
		t.Error("the request waits for the next start")
	}
}

func TestArguments(t *testing.T) {
	good := []string{"--environment", "41", "--port", "5432", "--closed", "/etc/odoo.conf", "--code", "/opt/a:/opt/a"}
	if j, err := arguments(good); err != nil || !slices.Equal(j.code, [][2]string{{"/opt/a", "/opt/a"}}) {
		t.Errorf("%+v %v", j, err)
	}
	for _, bad := range [][]string{nil, good[2:], good[:6], append(slices.Clone(good), "more"), append(slices.Clone(good), "--code", "/opt/a"), append(slices.Clone(good), "--x")} {
		if _, err := arguments(bad); err == nil {
			t.Errorf("%v was taken", bad)
		}
	}
}

func TestClearFollowsNoLink(t *testing.T) {
	folder, kept := t.TempDir(), t.TempDir()
	os.WriteFile(filepath.Join(kept, "file"), nil, 0o600)
	os.MkdirAll(filepath.Join(folder, "a/b"), 0o700)
	os.Symlink(kept, filepath.Join(folder, "link"))
	os.Symlink(kept, filepath.Join(folder, "a/b/link"))
	os.Chmod(filepath.Join(folder, "a/b"), 0)
	os.Chmod(filepath.Join(folder, "a"), 0)
	if err := clear(folder); err != nil {
		t.Error(err)
	}
	if left, _ := os.ReadDir(folder); len(left) > 0 {
		t.Errorf("left: %v", left)
	}
	if _, err := os.Stat(filepath.Join(kept, "file")); err != nil {
		t.Error(err)
	}
}

func TestReadable(t *testing.T) {
	folder := t.TempDir()
	source, err := Source(folder)
	if err != nil {
		t.Fatal(err)
	}
	conf := filepath.Join(folder, "odoo.conf")
	os.WriteFile(conf, nil, 0)
	for _, name := range []string{".git", "__pycache__"} {
		os.Mkdir(filepath.Join(folder, name), 0)
	}
	if err := readable(folder, source, []string{conf}); err != nil {
		t.Error(err)
	}
	if err := readable(folder, "/elsewhere", []string{conf}); err == nil {
		t.Error("another folder was taken")
	}
	if err := readable(folder, source, nil); err == nil || !strings.Contains(err.Error(), conf) {
		t.Errorf("a file that cannot be read: %v", err)
	}
}

func TestSource(t *testing.T) {
	const mounts = `21 1 0:20 / / rw - ext4 /dev/sda1 rw
22 21 0:21 / /srv rw - xfs /dev/sdb1 rw
23 21 0:20 /data/other /opt/swapped ro - ext4 /dev/sda1 rw
24 21 0:22 /@code/odoo /opt/odoo ro - btrfs /dev/sdc1 rw
`
	for path, want := range map[string]string{
		"/opt/code": "/opt/code", "/srv/code": "/code", "/opt/swapped": "/data/other", "/opt/odoo": "/@code/odoo", "/opt/odoo2": "/opt/odoo2",
	} {
		if got, err := source(mountsIn(mounts), path); err != nil || got != want {
			t.Errorf("%s: %q %v", path, got, err)
		}
	}
	if _, err := source(nil, "/opt"); err == nil {
		t.Error("no mounts")
	}
}
