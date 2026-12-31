package jobs

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// A setup order is checked against the number before a look that takes a while: what was taken meanwhile counts.
func TestASetupOrderNeverLowersTheNumber(t *testing.T) {
	d := deployable(t)
	d.refusedAfter(d.order(), "not_built")
	before, number := d.read(state41), d.lastNumber()
	for _, older := range []int64{number - 1, number} {
		err := d.s.useUp(statement.Statement{Environment: 41, Number: older})
		if !errors.Is(err, statement.ErrOldNumber) || d.read(state41) != before {
			t.Errorf("%d: %v, %s", older, err, d.read(state41))
		}
	}
}

// An order that was answered "failed" holds back every older one, and is not taken later itself.
func TestAnOrderThatFailedIsNotTakenLater(t *testing.T) {
	for how, c := range map[string]struct {
		stop func(*deploying)
		word string
	}{
		"cut off before the number": {func(*deploying) { panic("the power is gone") }, "failed:interrupted"},
		"the number is not written": {func(d *deploying) { os.Mkdir(d.s.at(state41)+".new", 0o700) }, "failed:cannot_write"},
	} {
		t.Run(how, func(t *testing.T) {
			d := deployable(t)
			older := d.order(set("number", d.number()-1))
			a := d.order()
			steps := 0
			runStep = func() {
				if steps++; steps == 3 { // the record is written, the number is not
					c.stop(d)
				}
			}
			t.Cleanup(func() { runStep = func() {} })
			func() {
				defer func() { _ = recover() }()
				d.runs(a)
			}()
			runStep = func() {}
			os.Remove(d.s.at(state41) + ".new")
			if said := d.runs(older); said != "refused:old_number" {
				t.Errorf("the older order: %q", said)
			}
			if said := d.runs(a); said != c.word {
				t.Errorf("the order again: %q", said)
			}
		})
	}
}

// A setup that cannot say which releases odoo.conf names says so, with the entry and never its text.
func TestASetupRefusesAnAddonsPathItCannotFollow(t *testing.T) {
	for _, folder := range []string{"$HOME/planted-secret", "~/planted-secret", "/opt/planted-secret*"} {
		w := readyWorld(t)
		w.addons("/opt/odoo/addons", folder)
		out, err := w.allow("yes", argsOf())
		if err == nil || !strings.Contains(err.Error(), "add-ons folder 2") || strings.Contains(err.Error()+out, "planted-secret") {
			t.Errorf("%s: %v\n%s", folder, err, out)
		}
	}
}

// Units that are right on the disk and that systemd has not read yet are not the set-up of this version.
func TestARunAsksWhetherSystemdReadTheUnits(t *testing.T) {
	d := deployable(t)
	l := d.list()
	for i, unit := range []string{l.unitName(), pendingName(41), tryName(41)} {
		o := d.order(set("number", d.number()+int64(i)))
		unit += ".service"
		d.units[unit] = map[string]string{"NeedDaemonReload": "yes"}
		d.refusedAfter(o, "set_up_again")
		delete(d.units, unit)
	}
}

// An Odoo that failed or restarts is not "stopped": the journal says what it may be and what to do.
func TestAnOdooThatIsNotActiveIsNotCalledStopped(t *testing.T) {
	d := deployable(t)
	d.units[odoo]["ActiveState"] = "failed"
	_, word, err := d.s.counts(context.Background(), d.list(), nil, deploy.Order{}, 0)
	if word != "not_running" || err == nil {
		t.Fatal(word, err)
	}
	for _, part := range []string{"not running", "restarts", "journalctl -u " + odoo} {
		if !strings.Contains(err.Error(), part) {
			t.Errorf("%q does not say %q", err, part)
		}
	}
}
