package jobs

// What a start of the deploy job answers while Odoo is closed and the job cannot go on.

import (
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// A folder or a file that is not there can be there a minute later, for example on a disk that is mounted late.
func TestWhatTheDiskDoesNotGiveWhileOdooIsClosedIsTriedAgain(t *testing.T) {
	for name, path := range map[string]string{
		"the folder of the environment": env41,
		"the folder of the records":     stateFolder41,
		"state.json":                    state41,
	} {
		for _, closed := range []bool{true, false} {
			t.Run(name, func(t *testing.T) {
				c := closedWorld(t)
				c.cut(deploy.RunClosed, true)
				if closed {
					c.closedDown()
				}
				if err := os.Rename(c.s.at(path), c.s.at(path)+".away"); err != nil {
					t.Fatal(err)
				}
				c.calls = nil
				code, said := c.boot()
				want := 1
				if closed {
					want = 75
				}
				if code != want || c.calledOdoo("stop")+c.calledOdoo("start") != 0 {
					t.Fatalf("mark %v: %d, want %d: %q, calls %q", closed, code, want, said, c.calls)
				}
				if err := os.Rename(c.s.at(path)+".away", c.s.at(path)); err != nil {
					t.Fatal(err)
				}
				if code, said = c.boot(); code != 0 {
					t.Errorf("when it is back: %d %q", code, said)
				}
				if closed {
					c.isOpen("r1")
				}
			})
		}
	}
}

func TestAClosedOdooWithoutARecordThatSaysWhyIsLeftForAPerson(t *testing.T) {
	for name, plant := range map[string]func(c *closing){
		"no run.json":          func(c *closing) {},
		"the last run is done": func(c *closing) { c.record(aRun(deploy.RunDone)) },
		"a run that never got to close": func(c *closing) {
			c.record(aRun(deploy.RunAccepted))
		},
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			plant(c)
			c.closedDown()
			c.calls = nil
			code, said := c.boot()
			if code != 1 || !strings.Contains(said, "not_repaired") || !strings.Contains(said, "Odoo is closed and no record says why") {
				t.Errorf("%d %q", code, said)
			}
			if !c.marked() || c.active() || c.calledOdoo("start") != 0 {
				t.Errorf("Odoo is not kept closed: mark %v, calls %q", c.marked(), c.calls)
			}
		})
	}
}

// 2 is how a Go program that crashed ends, 226 how systemd ends a unit whose folder is not there.
func TestTheDeployUnitTriesAgainAfterACrashAndAMissingFolder(t *testing.T) {
	unit := allowed(t).read(unit41)
	if !strings.Contains(part(unit, "Service"), "\nRestartForceExitStatus=2 75 226\n") {
		t.Errorf("the unit does not say it:\n%s", part(unit, "Service"))
	}
}
