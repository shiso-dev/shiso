package jobs

// What the start line of the unit names stays closed, also when the process says something else about itself.

import (
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

func TestTheSettingsOfTheStartLineStayClosed(t *testing.T) {
	const live = "/var/lib/odoo/.local/share/Odoo"
	w := restoreWorld(t)
	w.write("/etc/odoo/alt.conf", "[options]\ndata_dir = /srv/alt\n")
	w.write("/srv/alt/filestore/x", "")
	w.write("/proc/"+w.units[odoo]["MainPID"]+"/cmdline", "/usr/bin/odoo\x00-c\x00/etc/odoo/alt.conf\x00")
	seen := w.looks(restoreOf(codeFolder))
	text := strings.Join(seen[deploy.Text], "\n")
	for _, want := range []string{"/etc/odoo/odoo.conf", "/etc/odoo/alt.conf", live + "/filestore", "/srv/alt/filestore"} {
		if !strings.Contains(text, "--closed "+want+" ") {
			t.Errorf("not closed: %s\n%s", want, result(seen))
		}
	}
	if got := result(w.looks(restoreOf(live + "/filestore"))); !strings.HasPrefix(got, "refused") {
		t.Error(got)
	}
}
