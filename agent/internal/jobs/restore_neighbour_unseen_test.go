package jobs

// An Odoo of another user whose files nobody can see: the text says that they are not closed.

import (
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

func TestAnOdooWhoseFilesNobodySeesIsSaid(t *testing.T) {
	w := restoreWorld(t)
	w.service("odoo-b.service", "other", "/usr/bin/odoo -c b.conf")
	seen := w.looks(restoreOf(codeFolder))
	said := result(seen) + strings.Join(seen[deploy.Text], "\n")
	if result(seen) != "ready" || !strings.Contains(said, "NOT CLOSED") || strings.Contains(said, "odoo-b") {
		t.Error(said)
	}
	if !strings.Contains(w.read(lastText), "odoo-b.service") {
		t.Error(w.read(lastText))
	}
	if r := w.setsUp(restoreOf(codeFolder)); result(r) != "done" {
		t.Fatal(result(r))
	}
	w.nextNumber()
	again := w.looks(restoreOf(codeFolder))
	if said := strings.Join(again[deploy.Text], "\n"); !strings.Contains(said, "nothing changes") || !strings.Contains(said, "NOT CLOSED") {
		t.Error(said)
	}
}

func TestAnOdooThatCanBeReadIsNotSaidToBeUnseen(t *testing.T) {
	w := restoreWorld(t)
	w.neighbour("other", "[options]\n")
	if said := strings.Join(w.looks(restoreOf(codeFolder))[deploy.Text], "\n"); strings.Contains(said, "NOT CLOSED") {
		t.Error(said)
	}
}
