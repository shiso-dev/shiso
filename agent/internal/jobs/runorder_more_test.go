package jobs

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/place"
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
	// Of a commit that was never fetched: a request that gets past the record ends there.
	text := place.Request{ID: requestID, Environment: 41, Release: theCommit, Commit: theCommit, ContentNumber: d.content["r2"], Keep: []string{"r2"}}.Text()
	asks := func() string {
		d.write(RequestFolder(place.Unit(41))+"/"+deploy.RequestFile, text)
		var out bytes.Buffer
		d.s.runPlace(context.Background(), 41, &out)
		return out.String()
	}
	kept := func() string {
		releases, err := os.ReadDir(d.s.at(env41 + "/releases"))
		if err != nil {
			t.Fatal(err)
		}
		return fmt.Sprint(releases, d.read(run41))
	}
	before := kept()
	if said := asks(); !strings.Contains(said, `"unfinished"`) || kept() != before {
		t.Error(said)
	}
	d.starts41()
	if said := asks(); !strings.Contains(said, `"not_fetched"`) {
		t.Error(said)
	}
}

// The add-ons path is judged as Odoo takes it, and what is said of it never repeats a value of odoo.conf.
func TestWhatOdooWouldLoadInsteadRefusesTheRun(t *testing.T) {
	d := deployable(t)
	l := d.list()
	for _, folder := range []string{"/x\nadmin_passwd = planted-secret", currentCode + "/code\nfoo", "relative", currentCode + "/../x"} {
		err := d.s.leadsToCurrent(l, []string{currentCode, folder})
		if err == nil || strings.Contains(err.Error(), "planted-secret") || !strings.Contains(err.Error(), "folder 2") {
			t.Errorf("%q: %v", folder, err)
		}
	}
	if err := d.s.leadsToCurrent(l, []string{"\n" + currentCode, odooFolder}); err != nil {
		t.Error(err)
	}
	// Odoo 19 takes the variable over odoo.conf, also when the order leaves odoo.conf alone.
	o := d.order()
	d.write("/proc/"+d.units[odoo]["MainPID"]+"/environ", "ODOO_ADDONS_PATH=/srv/x\x00")
	d.refusedAfter(o, "not_in_use")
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
