package jobs

// A start that finds Odoo kept closed leaves it so at the next start too.

import (
	"fmt"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

func TestWhatKeepsOdooClosedKeepsItClosedAtTheNextStart(t *testing.T) {
	for name, plant := range map[string]func(c *closing){
		"odoo.conf that somebody else changed": func(c *closing) {
			c.cut(deploy.RunClosed, true)
			c.closedDown()
			c.write(odooConf, strings.Replace(c.read(odooConf), "addons_path = ", "addons_path = /srv/other,", 1))
		},
		"an updated database": func(c *closing) {
			c.cut(deploy.RunClosed, false)
			r, _ := c.runRecord()
			r.UpdatingAt = r.ClosedAt
			c.record(r)
			c.closedDown()
		},
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			plant(c)
			c.calls = nil
			c.boot()
			code, _ := c.boot()
			c.staysClosed(code)
		})
	}
}

// The new release is opened and does not answer, and the disk is full: the next start must neither take the old release
// for the new one, nor get stuck.
func TestAWayBackFromOpenedThatCouldNotBeWrittenStaysAWayBack(t *testing.T) {
	for name, files := range map[string][]string{"run.json": {"run.json"}, "run.json and state.json": {"run.json", "state.json"}} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			c.cut(deploy.RunOpened, true)
			c.closedDown()
			c.silent["r2"] = true
			for _, f := range files {
				if err := os.Mkdir(c.s.at(stateFolder41+"/"+f+".new"), 0o700); err != nil {
					t.Fatal(err)
				}
			}
			if code, said := c.boot(); code != tryAgain {
				t.Errorf("%d %q", code, said)
			}
			c.isOpen("r1")
			for _, f := range files {
				if err := os.Remove(c.s.at(stateFolder41 + "/" + f + ".new")); err != nil {
					t.Fatal(err)
				}
			}
			if code, said := c.boot(); code != 0 {
				t.Errorf("%d %q", code, said)
			}
			c.ended("went_back")
			c.isOpen("r1")
			c.isBack()
		})
	}
}

// Another program on the same port of another address says nothing about this Odoo.
func TestAListenerOnAnotherAddressDoesNotCount(t *testing.T) {
	answered, _ := takenToAnswer(t, func(c *closing) {
		c.write("/proc/net/tcp", c.read("/proc/net/tcp")+
			fmt.Sprintf("   1: 057100CB:%04X 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 7 1 0000000000000000 100 0 0 10 0\n", c.port))
	})
	if !answered {
		t.Error("the Odoo was not taken to answer")
	}
}
