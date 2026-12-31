package jobs

// A start that finds Odoo kept closed leaves it so at the next start too.

import (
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
