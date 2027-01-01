package jobs

// The server that the tests of the repair work with does what they rely on. Without this a fault of its own would only
// show once there is something to test.

import (
	"context"
	"fmt"
	"net/http"
	"os"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
)

func TestTheServerThatCanBeClosedDoesWhatItSays(t *testing.T) {
	c := closedWorld(t)
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	systemctl := func(args ...string) error {
		_, err := c.s.run(ctx, 0, "systemctl", args...)
		return err
	}
	runs := func() []string {
		all, err := c.s.running(properties{"Id": {odoo}, "ControlGroup": {c.units[odoo]["ControlGroup"]}, "MainPID": {c.units[odoo]["MainPID"]}})
		if err != nil {
			t.Fatal(err)
		}
		var pids []string
		for _, p := range all {
			pids = append(pids, p.pid)
		}
		return pids
	}
	health := func() int {
		answer, err := http.Get(fmt.Sprintf("http://127.0.0.1:%d/web/health", c.port))
		if err != nil {
			t.Fatal(err)
		}
		answer.Body.Close()
		return answer.StatusCode
	}
	pid := strconv.Itoa(c.pid)

	if err := systemctl("stop", "--", odoo); err != nil || c.active() || len(runs()) != 0 {
		t.Errorf("after a stop: %v, active %v, %v", err, c.active(), runs())
	}
	c.mark()
	if err := systemctl("start", "--", odoo); err != nil || c.active() {
		t.Errorf("a start with the mark: %v, active %v", err, c.active())
	}
	os.Remove(c.s.at(closedMark))
	if err := systemctl("start", "--", odoo); err != nil || !c.active() || !slices.Equal(runs(), []string{pid}) {
		t.Errorf("a start: %v, active %v, %v", err, c.active(), runs())
	}
	if got := health(); got != http.StatusOK {
		t.Error("/web/health:", got)
	}
	c.silent["r1"] = true
	if got := health(); got != http.StatusInternalServerError {
		t.Error("/web/health of a silent release:", got)
	}
	link, err := os.Readlink(c.s.at("/proc/" + pid + "/fd/7"))
	table := c.read("/proc/net/tcp")
	if err != nil || link != fmt.Sprintf("socket:[%d]", c.inode) || !strings.Contains(table, fmt.Sprintf(":%04X ", c.port)) || !strings.Contains(table, fmt.Sprintf(" %d 1 ", c.inode)) {
		t.Errorf("the socket: %v %q %q", err, link, table)
	}

	c.lingers = true
	if err := systemctl("stop", "--", odoo); err != nil || c.active() || !slices.Equal(runs(), []string{pid}) {
		t.Errorf("a process that stays: %v, active %v, %v", err, c.active(), runs())
	}
	c.lingers = false
	c.running()
	c.stuck[odoo] = true
	if err := systemctl("stop", "--", odoo); err == nil || !c.active() {
		t.Errorf("a stop that does not stop: %v, active %v", err, c.active())
	}
	if err := systemctl("stop", "--", ourUnits[1]); err == nil {
		t.Error("a unit that is not loaded was stopped")
	}
}
