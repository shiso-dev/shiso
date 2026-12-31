//go:build realodoo

package try

// The private check against a real Odoo, in its image: see scripts/acceptance/backup_capture.sh. The odoo.conf of
// TRY_CONF says what the check has to say otherwise: a log file, a quiet log, workers and jobs.

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestOdooTry(t *testing.T) {
	conf, series := os.Getenv("TRY_CONF"), os.Getenv("TRY_VERSION")
	release := t.TempDir()
	write := func(path, text string) {
		path = filepath.Join(release, "shiso_try", path)
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	model := `from odoo import fields, models


class ShisoTry(models.Model):
    _name = "shiso.try"
    _description = "SHISO try"

    name = fields.Char()
`
	write("__manifest__.py", `{"name": "SHISO try", "version": "`+series+`.0.1.0", "depends": ["base"], "license": "LGPL-3", "installable": True}`)
	// What the server was told about workers and jobs, and as whom it runs.
	const said = "/tmp/shiso_try_said"
	write("__init__.py", `import os
from odoo.tools import config
from . import models
with open("`+said+`", "a") as f:
    f.write("%s %s %s\n" % (config["workers"], config["max_cron_threads"], os.getuid()))
`)
	write("models.py", model)
	addons := "--addons-path=" + release
	install := exec.Command("python3", "/usr/bin/odoo", "-c", conf, addons, "--db_user=odoo", "--db_port=5432", "-d", "trying", "-i", "shiso_try",
		"--without-demo=True", "--stop-after-init", "--logfile=", "--pidfile=")
	if out, err := install.CombinedOutput(); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	run := func(what, want string) {
		t.Helper()
		var out bytes.Buffer
		start := time.Now()
		code := Trial{Databases: []string{"trying"}, Conf: conf, Role: "odoo", Port: 5432, Python: "python3", Odoo: "/usr/bin/odoo",
			Options: []string{addons}, Current: release, UID: os.Geteuid(), Limit: 5 * time.Minute, FreePort: FreePort, Out: &out}.Run()
		t.Logf("%s: %d after %s: %s", what, code, time.Since(start).Round(time.Second), out.String())
		if want == "" && code != 0 || want != "" && (code != 1 || !strings.Contains(out.String(), want)) {
			t.Errorf("%s: want %q", what, want)
		}
	}
	if err := os.Remove(said); err != nil {
		t.Fatal(err)
	}
	run("a whole release", "")
	// The first to load the add-on is the server: no workers, no scheduled action, and not root.
	if text, _ := os.ReadFile(said); !strings.HasPrefix(string(text), "0 0 ") || strings.HasPrefix(string(text), "0 0 0\n") {
		t.Errorf("the server was told: %q", text)
	}
	// A new field, and no module update.
	write("models.py", model+"    new = fields.Char()\n")
	run("a field without its column", "field_without_column")
	write("models.py", "raise Exception('broken')\n")
	run("an add-on that cannot be loaded", `"event":"failed"`)
}
