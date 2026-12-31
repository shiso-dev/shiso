package jobs

import (
	"os"
	"slices"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// An Odoo that failed or restarts has no process either, and is not deployed to.
func TestAnOdooThatDoesNotStartIsNotDeployedTo(t *testing.T) {
	for _, state := range []string{"failed", "activating"} {
		d := deployable(t)
		o := d.order()
		d.units[odoo]["ActiveState"] = state
		d.refusedAtOnce(o, "not_running")
	}
}

// A server that several share goes on when a person approved the order with a code.
func TestASharedServerGoesOnWithTheCode(t *testing.T) {
	d := deployable(t, setUpWith("--kind", "staging"))
	d.write("/etc/odoo/dev.conf", "[options]\ndb_name = dev\n")
	d.service("odoo-dev.service", "odoo", "/usr/bin/odoo -c /etc/odoo/dev.conf")
	if r := d.checked(); len(r["shared"]) == 0 {
		t.Fatal("nothing is shared on the server of this test")
	}
	staging := set("environment_kind", "staging")
	d.refusedAtOnce(d.order(staging, set("authority", "person")), "shared")
	d.refusedAfter(d.order(staging), "not_built")
}

func TestAnUncertainOdooConfIsABadState(t *testing.T) {
	d := deployable(t)
	o := d.order()
	d.write(odooConf, d.read(odooConf)+"addons_path = "+currentCode+"\n")
	d.refusedAtOnce(o, "bad_state")
}

// The database whose modules could not be read is named, also when there are several.
func TestADatabaseThatGivesNoAnswerIsNamed(t *testing.T) {
	d := deployable(t, databases("a1", "b1"))
	d.write0(d.python+"/said.json", `{"failed":1}`)
	if result := d.refusedAfter(d.order(), "modules_unknown"); !slices.Equal(result["database"], []string{"b1"}) {
		t.Error(result)
	}
}

// After a power cut a place request waits until a start has settled the run.
func TestARunThatWasCutOffKeepsThePlaceJobWaitingUntilAStart(t *testing.T) {
	d := deployable(t)
	d.write(run41, deploy.Run{Version: 1, Order: hashOf(d.order()), Operation: agentID, Phase: deploy.RunAccepted, AcceptedAt: "2027-01-15T08:00:00Z"}.Text())
	os.Chmod(d.s.at(run41), 0o600)
	if err := d.s.runFinished(d.list()); err == nil {
		t.Error("nothing waits")
	}
	d.starts41()
	if err := d.s.runFinished(d.list()); err != nil {
		t.Error(err)
	}
}

// An end that cannot be written is no answer: the next start ends the run, and that is the one answer.
func TestAnEndThatCannotBeWrittenIsNotAnswered(t *testing.T) {
	d := deployable(t)
	o := d.order()
	steps := 0
	runStep = func() {
		if steps++; steps == 5 { // before "done"
			os.Mkdir(d.s.at(run41)+".new", 0o700)
		}
	}
	t.Cleanup(func() { runStep = func() {} })
	if said := d.runs(o); said != "job:bad_state" {
		t.Errorf("%q", said)
	}
	os.Remove(d.s.at(run41) + ".new")
	if said := d.runs(o); said != "failed:interrupted" {
		t.Errorf("%q", said)
	}
}

func TestRemovingTheServerTakesTheQuestionsUnit(t *testing.T) {
	w := newWorld(t)
	if out, err := w.allowServer("yes\n", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	w.mustAllow(argsOf())
	if w.read(pendingFile) == "" {
		t.Fatal("no unit for the question")
	}
	if out, err := w.removeServer("yes\n"); err != nil {
		t.Fatal(err, out)
	}
	if _, err := os.Lstat(w.s.at(pendingFile)); err == nil {
		t.Error("the unit stays")
	}
}
