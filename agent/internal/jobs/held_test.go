package jobs

import (
	"errors"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// Odoo takes an indented line as more of the option above it, so a value can hold the next lines of the file.
func TestARefusalOfTheSetupRepeatsNoFurtherLineOfOdooConf(t *testing.T) {
	for name, says := range map[string]string{"syslog": "syslog = True,", "log_config": "log_config = True,", "db_name": "db_name", "data_dir": "data_dir"} {
		w := newWorld(t)
		w.write(odooConf, "[options]\ndb_password = planted-secret\n"+name+" = True\n  admin_passwd = planted-next-line\n")
		out, err := w.allow("yes", argsOf())
		if err == nil || !strings.Contains(err.Error(), says) {
			t.Errorf("%s: %v", name, err)
			continue
		}
		if strings.Contains(out+err.Error(), "planted-next-line") {
			t.Errorf("%s repeats the next line: %v\n%s", name, err, out)
		}
	}
}

func TestARecordThatCannotBeReadIsNotWrittenAnew(t *testing.T) {
	const held = `{"version":1,"saved":[],"back":"r1"}` + "\n"
	for what, damage := range map[string]func(*world){
		"others can write it": func(w *world) { os.Chmod(w.s.at(inUse41), 0o666) },
		"half written":        func(w *world) { w.write(inUse41, held[:20]) },
	} {
		w := allowed(t)
		w.write(inUse41, held)
		damage(w)
		before := w.read(inUse41)
		if _, known := w.s.inUseNow(w.list()); known {
			t.Errorf("%s: something is known", what)
		}
		w.ask(checkText)
		code, lines := w.start()
		if code == 0 || !strings.Contains(strings.Join(lines, "\n"), "bad_state") || w.read(inUse41) != before {
			t.Errorf("%s: %d %q, record %q", what, code, lines, w.read(inUse41))
		}
	}
}

func TestAFolderThatOnlyOdooCanFillInKeepsTheNamesThatWereSaved(t *testing.T) {
	for _, folder := range []string{env41 + "/releases/*/code", env41 + "/releases/r?/code", env41 + "/releases/r[1]/code", "$SHISO/code", "~/code"} {
		w := allowed(t)
		w.hasRelease("r1")
		w.addons(env41 + "/releases/r1/code")
		w.starts41()
		w.addons(folder)
		w.starts41()
		w.used(`{"version":1,"saved":["r1"],"back":null}` + "\n")
	}
}

func TestReleasesWithoutAStateNameOdooConfInTheirRefusal(t *testing.T) {
	w := newWorld(t)
	w.hasRelease("earlier")
	if _, err := w.allow("yes", argsOf()); err == nil || !strings.Contains(err.Error(), "out of addons_path in "+odooConf) || !strings.Contains(err.Error(), "restart "+odoo) {
		t.Error(err)
	}
}

func TestAFullDiskHasAWordOfItsOwn(t *testing.T) {
	if got := recordWord(errors.Join(deploy.ErrDiskFull, errors.New("x"))); got != "disk_full" {
		t.Error(got)
	}
	if got := recordWord(deploy.ErrCannotWrite); got != "bad_state" {
		t.Error(got)
	}
}
