package jobs

import (
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/restoretest"
)

// Every line of the unit, so that none goes unnoticed; restore_host_test.go tries what they do.
func TestTheUnitOfARestoreTest(t *testing.T) {
	u := restoreUnit{Name: "acme", Environment: "41", Service: "odoo-17.service", Port: 5433,
		Closed: []string{"/etc/odoo.conf", "/srv/data"}, Code: [][2]string{{"/opt/a", "/a"}, {"/opt/b", "/b"}}}
	const want = `# Made by the setup of this environment in SHISO. Set it up there again to change it.
[Unit]
Description=SHISO restore test of odoo-17.service: environment 41

[Service]
Type=exec
User=shiso-test-41
ExecStart=/usr/local/bin/shiso-agent job run restoretest --environment 41 --port 5433 --closed /etc/odoo.conf --closed /srv/data --code /opt/a:/a --code /opt/b:/b
ExecStopPost=/usr/local/bin/shiso-agent job run restoretest --clean
RuntimeMaxSec=4h5min
TimeoutStopSec=10min
MemoryMax=1G
MemorySwapMax=0
OOMPolicy=stop
OOMScoreAdjust=500
CPUQuota=100%
TasksMax=128
LimitCORE=0
KillMode=control-group
UMask=0007
Nice=19
IOSchedulingClass=idle

RootDirectory=/var/lib/shiso-restoretest/41/root
MountAPIVFS=yes
ProtectSystem=strict
TemporaryFileSystem=/run:ro /dev/shm:mode=1777 /tmp:mode=1777 /var/tmp:mode=1777
BindReadOnlyPaths=/usr -/bin -/sbin -/lib -/lib64
BindReadOnlyPaths=/etc/passwd /etc/group -/etc/hosts -/etc/nsswitch.conf -/etc/ld.so.cache -/etc/localtime -/etc/alternatives
BindReadOnlyPaths=-/opt/a
BindReadOnlyPaths=-/opt/b
BindPaths=/var/lib/shiso-jobs/shiso-job-restoretest-acme:/run/shiso-job/request
BindPaths=/var/lib/shiso-restoretest/41/files:/run/shiso-job/folder
InaccessiblePaths=-+/sys/fs/cgroup -+/etc/odoo.conf -+/srv/data
PrivateDevices=yes
PrivateNetwork=yes
PrivateIPC=yes
RestrictAddressFamilies=AF_INET AF_INET6
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectProc=invisible
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
RestrictRealtime=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@keyring io_uring_setup io_uring_enter io_uring_register socketpair
SystemCallErrorNumber=EPERM
`
	if got := u.render(); got != want {
		for _, line := range strings.Split(got, "\n") {
			if !strings.Contains(want, line+"\n") {
				t.Errorf("not in the list of this test: %s", line)
			}
		}
		for _, line := range strings.Split(want, "\n") {
			if !strings.Contains(got, line+"\n") {
				t.Errorf("not in the unit: %s", line)
			}
		}
		t.Error("the unit is not the one that was looked at")
	}
	// A deploy looks for the backup job of a service by its description, and this is not one.
	if strings.Contains(u.render(), "Description="+Owner(u.Service)) {
		t.Error("the unit looks like that of a backup")
	}
}

func TestFoldersThatAreNotForCode(t *testing.T) {
	folder := t.TempDir() // as /tmp/name/001, below a folder of the system
	u := restoreUnit{Environment: "41", homes: [][2]string{{"odoo", "/usr/share"}, {"postgres", "/usr/lib"}}, Closed: []string{"/usr/bin/data"}}
	for path, want := range map[string]string{
		folder: "/tmp is not for", "/usr": "first level", "/usr/share": "home of the user odoo", "/usr/lib/ssl": "PostgreSQL", "/usr/share/none": "not a folder", "/etc/ssl": "/etc is not for",
	} {
		if err := here.checkCode(u, path, nil); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: %v", path, err)
		}
	}
	u.homes = [][2]string{{"odoo", "/usr/share/doc/odoo"}}
	if err := here.checkCode(u, "/usr/share", nil); err == nil || !strings.Contains(err.Error(), "home of") {
		t.Errorf("above the home: %v", err)
	}
	u.homes = [][2]string{{"odoo", "/usr"}}
	if err := here.checkCode(u, "/usr/share", nil); err != nil {
		t.Errorf("below the home: %v", err)
	}
}

func TestAMountGivesAFolderASecondName(t *testing.T) {
	g := ground{
		{Disk: "8:1", Root: "/", At: ""}, {Disk: "8:2", Root: "/", At: "/srv/data"}, {Disk: "8:2", Root: "/files", At: "/opt/a"},
		{Disk: "8:1", Root: "/opt/code", At: "/opt/b"}, {Disk: "8:3", Root: "/", At: "/srv/data/db/big"}, {Disk: "8:3", Root: "/x", At: "/opt/c"},
	}
	for _, c := range []struct {
		path, other string
		in, holds   bool
	}{
		{"/srv/data", "/srv/data", true, true},
		{"/opt/a", "/srv/data", true, false}, // the root of a disk holds everything on it
		{"/opt/a", "/srv/data/files", true, true},
		{"/opt/a", "/srv/data/files/prod", false, true},
		{"/opt/b", "/opt/code", true, true},
		{"/opt/b/x", "/opt/code", true, false},
		{"/opt/c", "/srv/data", true, false}, // mounted in it
		{"/opt/c", "/srv/other", false, false},
		{"/opt/a", "/opt/code", false, false},
		{"/opt/codes", "/opt/code", false, false},
	} {
		if in, holds := g.overlap(c.path, c.other); in != c.in || holds != c.holds {
			t.Errorf("%s and %s: in %v, holds %v", c.path, c.other, in, holds)
		}
	}
	if below := g.below("/srv/data"); len(below) != 1 || below[0] != (restoretest.Mount{Disk: "8:3", Root: "/", At: "/srv/data/db/big"}) {
		t.Errorf("%v", below)
	}
}
