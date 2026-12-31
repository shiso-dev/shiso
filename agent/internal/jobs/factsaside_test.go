package jobs

// The facts job beside the rest of a server: it is not another service of Odoo's user, and it goes with the deploys.

import (
	"context"
	"os"
	"strings"
	"testing"
)

// installed is the facts unit as systemd knows it after a setup.
func (w *world) installed(unit string) {
	path := "/etc/systemd/system/" + unit
	text := w.read(path)
	w.service(unit, "odoo", "/usr/local/bin/shiso-agent job run facts")
	w.stop(unit)
	if text != "" {
		w.write(path, text)
	}
}

func TestTheFactsJobDoesNotShareTheUser(t *testing.T) {
	w := allowedWorld(t)
	w.installed(factsUnit41)
	out, err := w.allow("", argsOf())
	if err != nil || !strings.Contains(out, "nothing changes") || strings.Contains(out, "SHARED") {
		t.Errorf("its own unit: %v\n%s", err, out)
	}
	w = allowedWorld(t)
	w.installed(factsUnit41)
	w.installed("shiso-job-facts-e42.service")
	if out, err := w.allow("yes", argsOf()); err != nil || !strings.Contains(out, "SHARED") {
		t.Errorf("another environment's: %v\n%s", err, out)
	}
	w = allowedWorld(t)
	w.installed(factsUnit41)
	w.write("/etc/systemd/system/x.conf", "[Service]\nExecStartPre=/bin/x\n")
	w.units[factsUnit41]["DropInPaths"] = "/etc/systemd/system/x.conf"
	if out, err := w.allow("yes", argsOf()); err != nil || !strings.Contains(out, "SHARED") {
		t.Errorf("one with a drop-in: %v\n%s", err, out)
	}
}

func gone41(t *testing.T, w *world) {
	t.Helper()
	for _, path := range []string{factsFile41, factsAsked41} {
		if _, err := os.Lstat(w.s.at(path)); !os.IsNotExist(err) {
			t.Error("still there:", path)
		}
	}
	if strings.Contains(w.read("/etc/shiso-agent/helper.toml"), factsUnit41) {
		t.Error("the helper still has it")
	}
}

func TestRemovingDeploysTakesTheFactsJob(t *testing.T) {
	w := allowedWorld(t)
	w.installed(factsUnit41)
	w.units[factsUnit41]["ActiveState"] = "activating"
	if _, err := w.remove("yes"); err == nil || w.read(factsFile41) == "" {
		t.Errorf("while it runs: %v", err)
	}
	w.units[factsUnit41]["ActiveState"] = "inactive"
	out, err := w.remove("yes")
	if err != nil || !strings.Contains(out, "facts") {
		t.Fatalf("%v\n%s", err, out)
	}
	gone41(t, w)
}

func TestRemovingTheYesTakesTheFactsJob(t *testing.T) {
	w := allowedWorld(t)
	var out strings.Builder
	if err := w.s.removeServer(context.Background(), strings.NewReader("yes\n"), &out); err != nil {
		t.Fatalf("%v\n%s", err, out.String())
	}
	gone41(t, w)
}
