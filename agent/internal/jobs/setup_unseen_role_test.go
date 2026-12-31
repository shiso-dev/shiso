package jobs

// An Odoo of another user that cannot be seen in full may use any role: no lines for a login are given then.

import (
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

func TestNoLoginLinesBesideAServiceThatCannotBeSeenInFull(t *testing.T) {
	w := sharedWorld(t)
	w.write("/etc/odoo/b.conf", "[options]\n")
	w.service("super.service", "root", "/usr/bin/supervisord")
	long := "/usr/bin/x\x00" + strings.Repeat("a", 1<<20-20) + "\x00"
	procs := w.units["super.service"]["MainPID"] + "\n"
	for _, pid := range []string{"801", "802", "803", "804", "805", "806"} {
		w.write("/proc/"+pid+"/cmdline", long)
		if pid == "806" {
			w.write("/proc/"+pid+"/cmdline", "/usr/bin/odoo\x00-c\x00/etc/odoo/b.conf\x00")
		}
		w.write("/proc/"+pid+"/environ", "LANG=C\x00")
		w.runsAs(pid, "4044")
		procs += pid + "\n"
	}
	w.write("/sys/fs/cgroup/system.slice/super.service/cgroup.procs", procs)
	r := w.looks(backupOf("prod"))
	text := strings.Join(r[deploy.Text], "\n")
	if result(r) != "ready" || !strings.Contains(text, "super.service") || strings.Contains(w.read(lastText), loginLines) {
		t.Error(result(r), text)
	}
}
