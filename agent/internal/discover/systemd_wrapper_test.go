package discover

import (
	"strings"
	"testing"
)

// A wrapper can itself be called odoo. After its `exec` another path stands in the command line.
// The command lines of the ordinary installs are what systemd 252, 255 and 257 give.
func TestTheOdooOfTheStartLineMustBeTheOneThatRuns(t *testing.T) {
	const py = "/usr/bin/python3"
	for name, c := range map[string]struct {
		line    string
		argv    []string
		unclear bool
	}{
		"the Debian package":         {"/usr/bin/odoo --config /etc/x", []string{py, "/usr/bin/odoo", "--config", "/etc/x"}, false},
		"a venv":                     {"/opt/venv/bin/python /opt/o/odoo-bin", []string{"/opt/venv/bin/python", "/opt/o/odoo-bin"}, false},
		"a relative path":            {py + " odoo-bin", []string{py, "odoo-bin"}, false},
		"a bare name":                {"odoo", []string{py, "/usr/bin/odoo"}, false},
		"a script for env":           {"/opt/o/odoo", []string{"python3", "/opt/o/odoo"}, false},
		"the prefix -":               {"-/usr/bin/odoo", []string{py, "/usr/bin/odoo"}, false},
		"the prefix +":               {"+" + py + " /opt/o/odoo-bin", []string{py, "/opt/o/odoo-bin"}, false},
		"a template unit":            {py + " /opt/i/%i/odoo-bin", []string{py, "/opt/i/one/odoo-bin"}, false},
		"a variable":                 {py + " ${ODOO_HOME}/odoo-bin", []string{py, "/opt/o/odoo-bin"}, false},
		"a wrapper called odoo":      {"/usr/local/bin/odoo", []string{py, "/opt/o/odoo-bin"}, true},
		"a wrapper for the package":  {"/usr/local/bin/odoo", []string{py, "/usr/bin/odoo"}, true},
		"a bare name of a wrapper":   {"odoo", []string{py, "/opt/o/odoo-bin"}, true},
		"a variable and a wrapper":   {"${ODOO_HOME}/odoo", []string{py, "/opt/o/odoo-bin"}, true},
		"a start through the shell":  {"|/usr/bin/odoo", []string{py, "/usr/bin/odoo"}, true},
		"a prefix before that shell": {"-|/usr/bin/odoo", []string{py, "/usr/bin/odoo"}, true},
	} {
		h := newHost()
		h.addUnit("odoo.service", "odoo", 7, strings.Join(c.argv, "\x00")+"\x00")
		h.files[unitFile] = "[Service]\nExecStart=" + c.line + "\n"
		h.shows["odoo.service"] += "DropInPaths=\n"
		unit := find(t, items(t, run(t, Systemd, h.env()), "units"), "unit", "odoo.service")
		same(t, name, databaseOf(unit)["unclear"], c.unclear)
	}
}

// A stopped service has no command line: nothing is said about its database, as before.
func TestAStoppedUnitSaysNothingAboutItsDatabase(t *testing.T) {
	h := newHost()
	h.addUnit("odoo.service", "odoo", 0, "")
	unit := find(t, items(t, run(t, Systemd, h.env()), "units"), "unit", "odoo.service")
	same(t, "process", unit["process"], nil)
}
