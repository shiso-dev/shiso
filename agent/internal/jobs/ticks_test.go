package jobs

import (
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

func ticked(control, logs bool) statement.Setup {
	action := "allow"
	if !control && !logs {
		action = "remove"
	}
	return statement.Setup{Action: action, Part: "service", Unit: odoo, Control: control, Logs: logs}
}

// mayBe says whether the helper lets SHISO stop the service, and read its log.
func (w *world) mayBe(unit string) (control, logs bool) {
	w.t.Helper()
	conf, err := helper.ParseConfig(w.read(helper.DefaultConfig))
	if err != nil {
		w.t.Fatal(err)
	}
	return strings.Contains(strings.Join(conf.AllowUnits, " ")+" ", unit+" "), strings.Contains(strings.Join(conf.AllowLogUnits, " ")+" ", unit+" ")
}

// nextNumber lets a second order come after a first one: the clock of the tests stands still.
func (w *world) nextNumber() {
	now := w.s.now().Add(time.Millisecond)
	w.s.now = func() time.Time { return now }
}

// byHand adds a line as somebody would.
func (w *world) byHand(list string) {
	text, err := helper.EditList(w.read(helper.DefaultConfig), list, odoo, true)
	if err != nil {
		w.t.Fatal(err)
	}
	w.write(helper.DefaultConfig, text)
}

func TestTheTicksAreTwo(t *testing.T) {
	w := readyWorld(t)
	for _, c := range [][2]bool{{true, false}, {false, true}, {true, true}, {false, false}} {
		w.nextNumber()
		if r := w.setsUp(ticked(c[0], c[1])); result(r) != "done" {
			t.Fatal(c, result(r))
		}
		if control, logs := w.mayBe(odoo); control != c[0] || logs != c[1] {
			t.Errorf("%v: control %v, logs %v", c, control, logs)
		}
	}
	if r := w.looks(ticked(false, false)); result(r) != "nothing" {
		t.Error(result(r))
	}
}

func TestTheTextNamesEachTick(t *testing.T) {
	w := readyWorld(t)
	before := w.besides()
	text := strings.Join(w.looks(ticked(true, false))[deploy.Text], "\n")
	for _, want := range []string{odoo, "Start and stop", "Logs", "without SHISO"} {
		if !strings.Contains(text, want) {
			t.Errorf("no %q in\n%s", want, text)
		}
	}
	if after := w.besides(); after != before {
		t.Error("a look changed something")
	}
}

func TestNoTickForAServiceThatIsNoOdooOfThisEnvironment(t *testing.T) {
	for name, c := range map[string]struct {
		want    string
		unit    string
		prepare func(w *world)
	}{
		"ssh":   {"is not an Odoo", "ssh.service", func(w *world) { w.service("ssh.service", "other", "/usr/sbin/sshd -D") }},
		"cron":  {"is not an Odoo", "cron.service", func(w *world) { w.service("cron.service", "other", "/usr/sbin/cron -f") }},
		"nginx": {"runs as root", "nginx.service", func(*world) {}},
		"a web server with a settings file of Odoo's form": {"is not an Odoo", "web.service", func(w *world) {
			w.service("web.service", "other", "/usr/bin/web -c /etc/odoo/odoo.conf")
		}},
		"no Odoo database":                   {"is not an Odoo", odoo, func(w *world) { w.about = map[string]string{"prod": aboutOther} }},
		"root":                               {"runs as root", odoo, func(w *world) { w.units[odoo]["User"] = "root" }},
		"a root group":                       {"docker", odoo, func(w *world) { w.users["odoo"] = "4041 odoo docker" }},
		"a changed unit file":                {"read", odoo, func(w *world) { w.units[odoo]["NeedDaemonReload"] = "yes" }},
		"the service of another environment": {"environment 42", odoo, func(w *world) { w.other("e42", 42, odoo, "else") }},
		"the ticks of another environment": {"environment 42", odoo, func(w *world) {
			w.write(linesPath, `{"version":1,"lines":[{"environment":42,"unit":"`+odoo+`","list":"allow_units"}]}`+"\n")
		}},
	} {
		t.Run(name, func(t *testing.T) {
			w := readyWorld(t)
			c.prepare(w)
			o := ticked(true, true)
			o.Unit = c.unit
			before := w.read(helper.DefaultConfig)
			if r := w.looks(o); r["result"][0] != "refused" || !strings.Contains(result(r), c.want) {
				t.Fatal(result(r), r[deploy.Text])
			}
			if w.read(helper.DefaultConfig) != before {
				t.Error("the lists changed")
			}
		})
	}
}

func TestALineWrittenByHandStays(t *testing.T) {
	w := readyWorld(t)
	w.byHand("allow_units")
	w.setsUp(ticked(false, true))
	w.nextNumber()
	if said := strings.Join(w.looks(ticked(false, false))[deploy.Text], "\n"); strings.Contains(said, "may not start or stop") || !strings.Contains(said, "still may start") {
		t.Error("the text of a line by hand:", said)
	}
	if r := w.setsUp(ticked(false, false)); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, logs := w.mayBe(odoo); !control || logs {
		t.Errorf("control %v, logs %v", control, logs)
	}
}

func TestATickIsTakenAwayFromAServiceThatIsGone(t *testing.T) {
	w := readyWorld(t)
	w.setsUp(ticked(true, true))
	w.stop(odoo)
	w.pg = ""
	w.nextNumber()
	if r := w.setsUp(ticked(false, false)); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, logs := w.mayBe(odoo); control || logs {
		t.Error("still allowed")
	}
}

func TestAHelperThatDoesNotStartKeepsItsOldListsAndTheRecord(t *testing.T) {
	w := readyWorld(t)
	before := w.read(helper.DefaultConfig)
	seen := w.looks(ticked(true, false))
	w.broken = true
	o := ticked(true, false)
	o.Seen = sum(seen)
	if r := w.orders(w.orderFor(o)); r["result"][0] != "failed" {
		t.Fatal(result(r))
	}
	if w.read(helper.DefaultConfig) != before || strings.Contains(w.read(linesPath), odoo) {
		t.Error(w.read(helper.DefaultConfig), w.read(linesPath))
	}
}

func TestLogsAreTakenAwayFromAServiceThatStands(t *testing.T) {
	w := readyWorld(t)
	w.setsUp(ticked(true, true))
	w.stop(odoo)
	w.nextNumber()
	if r := w.setsUp(ticked(true, false)); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, logs := w.mayBe(odoo); !control || logs {
		t.Errorf("control %v, logs %v", control, logs)
	}
}

func TestTheTicksWhenDeploysGo(t *testing.T) {
	w := readyWorld(t)
	o := deploys()
	o.Control, o.Logs = true, true
	if r := w.setsUp(o); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.nextNumber()
	if r := w.setsUp(noDeploys()); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, logs := w.mayBe(odoo); control || logs {
		t.Errorf("control %v, logs %v", control, logs)
	}
}

// The ticks stand under every part.
func TestTheTicksComeWithDeploys(t *testing.T) {
	w := readyWorld(t)
	o := deploys()
	o.Control = true
	if r := w.setsUp(o); result(r) != "done" {
		t.Fatal(result(r))
	}
	if control, logs := w.mayBe(odoo); !control || logs {
		t.Errorf("control %v, logs %v", control, logs)
	}
	o.Logs = true
	w.nextNumber()
	if r := w.setsUp(o); result(r) != "done" {
		t.Fatal("only a tick changed: ", result(r))
	}
	if _, logs := w.mayBe(odoo); !logs {
		t.Error("no logs")
	}
}

// Taking the yes back takes the lines of the ticks, and leaves those written by hand. No Odoo is stopped for it.
func TestRemoveServerTakesTheLinesOfTheTicks(t *testing.T) {
	w := readyWorld(t)
	w.byHand("allow_log_units")
	if r := w.setsUp(ticked(true, true)); result(r) != "done" {
		t.Fatal(result(r))
	}
	var stopped []string
	w.stopped = func(unit string) { stopped = append(stopped, unit) }
	out, err := w.removeServer("yes\n")
	if err != nil {
		t.Fatal(err, out)
	}
	if control, logs := w.mayBe(odoo); control || !logs {
		t.Errorf("control %v, logs %v", control, logs)
	}
	for _, unit := range stopped {
		if filepath.Base(unit) == odoo {
			t.Error("the Odoo was stopped")
		}
	}
	if w.read(linesPath) != "" {
		t.Error("the record stays")
	}
}

func sum(seen deploy.Result) string { return setup.Sum(seen[deploy.Text]) }
