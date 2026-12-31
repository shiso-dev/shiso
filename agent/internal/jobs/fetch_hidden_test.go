package jobs

// The fetch job reads no list of another environment and no odoo.conf of another Odoo.

import (
	"strings"
	"testing"
)

func TestTheFetchJobSeesNoOtherEnvironmentsFiles(t *testing.T) {
	w := readyWorld(t)
	for unit, path := range map[string]string{"odoo-b.service": "/etc/odoo/b.conf", "odoo-c.service": "/opt/c/odoo.conf"} {
		w.write(path, "[options]\n")
		w.service(unit, "other", "/usr/bin/odoo -c "+path)
	}
	if out, err := w.allow("yes", argsOf()); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	unit := w.read(fetchFile41)
	for _, line := range []string{" /etc/shiso-agent/jobs:ro\n", "\nBindReadOnlyPaths=/etc/shiso-agent/jobs/deploy-acme-prod.json\n",
		" -/etc/odoo/odoo.conf -/etc/odoo/b.conf\n"} {
		if !strings.Contains(unit, line) {
			t.Errorf("the unit lacks %q", line)
		}
	}
	if strings.Contains(unit, "/opt/c/") { // /opt is hidden whole
		t.Error(unit)
	}
}

// A link that lies where the unit hides it can lead to where it does not.
func TestAnotherOdoosSettingsAreHiddenWhereTheirLinkLeads(t *testing.T) {
	w := readyWorld(t)
	w.write("/etc/odoo/c.conf", "[options]\n")
	w.link("../../etc/odoo/c.conf", "/opt/c/odoo.conf")
	w.service("odoo-c.service", "other", "/usr/bin/odoo -c /opt/c/odoo.conf")
	if out, err := w.allow("yes", argsOf()); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	if unit := w.read(fetchFile41); !strings.Contains(unit, " -/etc/odoo/c.conf\n") || strings.Contains(unit, "/opt/c/") {
		t.Error(unit)
	}
}
