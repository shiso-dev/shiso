package jobs

// "Odoo answers": systemctl says little, so the job looks at the process, at the port and at /web/health. Each case is
// a run that was opened and cut off: it succeeds when Odoo answers, and goes back when it does not.

import (
	"context"
	"reflect"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// takenToAnswer starts the job for a run that was opened, and says whether the new release was taken to answer.
func takenToAnswer(t *testing.T, prepare func(c *closing)) (answered bool, c *closing) {
	t.Helper()
	c = closedWorld(t)
	c.needsPause()
	c.cut(deploy.RunOpened, false)
	c.closedDown()
	prepare(c)
	c.boot()
	r, _ := c.runRecord()
	if r.Phase != deploy.RunDone {
		t.Fatalf("not ended: %+v", r)
	}
	return r.Outcome == "succeeded", c
}

func (c *closing) answering(release string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.silent[release] = false
}

// later runs f when this much time has passed for the job.
func (c *closing) later(after time.Duration, f func()) {
	start, done := c.s.now(), false
	now := c.s.now
	c.s.now = func() time.Time {
		t := now()
		if !done && t.Sub(start) >= after {
			done = true
			f()
		}
		return t
	}
}

func TestWhatCountsAsAnOdooThatAnswers(t *testing.T) {
	for name, c2 := range map[string]struct {
		prepare func(c *closing)
		answers bool
	}{
		"active, listening and healthy": {prepare: func(*closing) {}, answers: true},
		"a start that did not start it": {prepare: func(c *closing) { c.onStart = func() {} }},
		"the port is another program's": {prepare: func(c *closing) { c.listens("0100007F", 4100000) }},
		"nothing listens":               {prepare: func(c *closing) { c.write("/proc/net/tcp", "  sl  local_address\n") }},
		"/web/health says 500":          {prepare: func(c *closing) { c.silent["r2"] = true }},
		"listening on another address of this server, where the job cannot reach": {prepare: func(c *closing) {
			c.write(odooConf, strings.Replace(c.read(odooConf), "http_interface = 127.0.0.1", "http_interface = 192.0.2.5", 1))
			c.listens("050200C0", c.pid)
			c.silent["r2"] = true // nothing there to ask
		}, answers: true},
		"no web server: the same process for half a minute": {prepare: func(c *closing) {
			c.write(odooConf, c.read(odooConf)+"http_enable = False\n")
			c.write("/proc/net/tcp", "  sl  local_address\n")
		}, answers: true},
		"no web server, and the process is another one after a moment": {prepare: func(c *closing) {
			c.write(odooConf, c.read(odooConf)+"http_enable = False\n")
			c.write("/proc/net/tcp", "  sl  local_address\n")
			pid := 4100001
			c.onStart = func() {
				c.running()
				c.seen = func(string) { // another main process each time somebody looks
					pid++
					c.units[odoo]["MainPID"] = strconv.Itoa(pid)
				}
			}
		}},
		"ready after two minutes": {prepare: func(c *closing) {
			c.silent["r2"] = true
			c.later(2*time.Minute, func() { c.answering("r2") })
		}, answers: true},
		"ready only after six minutes": {prepare: func(c *closing) {
			c.silent["r2"] = true
			c.later(6*time.Minute, func() { c.answering("r2") })
		}},
	} {
		t.Run(name, func(t *testing.T) {
			answered, c := takenToAnswer(t, c2.prepare)
			if answered != c2.answers {
				t.Errorf("answered %v, want %v", answered, c2.answers)
			}
			if answered && name == "no web server: the same process for half a minute" && c.waited < 30*time.Second {
				t.Errorf("waited %s", c.waited)
			}
		})
	}
}

// A clock that only the waits move: without the seam a test of five minutes would take five minutes.
func TestTheWaitsOfTheJobCanBeReplaced(t *testing.T) {
	var s server
	f, ok := reflect.TypeOf(s).FieldByName("pause")
	if !ok || f.Type != reflect.TypeOf((func(context.Context, time.Duration) error)(nil)) {
		t.Fatal(noPause)
	}
}
