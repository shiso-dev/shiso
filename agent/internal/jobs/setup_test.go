package jobs

import (
	"bytes"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	agentID    = "0a1b2c3d-0000-4000-8000-000000000001"
	machineID  = "0123456789abcdef0123456789abcdef"
	listE41    = "/etc/shiso-agent/jobs/deploy-e41.json"
	unitE41    = "/etc/systemd/system/shiso-job-deploy-e41.service"
	setupFile  = "/etc/systemd/system/shiso-job-setup-server.service"
	setupAsked = "/var/lib/shiso-jobs/shiso-job-setup-server"
	lastText   = "/var/lib/shiso-setup/last.txt"
)

// signerKey is the private half of signerA, from RFC 8032.
var signerKey = func() ed25519.PrivateKey {
	seed, _ := hex.DecodeString("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
	return ed25519.NewKeyFromSeed(seed)
}()

// ready is a server whose administrator said yes, with nothing set up.
func readyWorld(t *testing.T) *world {
	t.Helper()
	w := newWorld(t)
	w.write("/etc/systemd/system/"+helperUnit, "[Service]\n")
	w.write("/etc/shiso-agent/enrolled.json", `{"agent_id":"`+agentID+`","machine_id":"`+machineID+`"}`+"\n")
	w.write("/etc/machine-id", machineID+"\n")
	if out, err := w.allowServer("yes\n", "--approval-key", signerA); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	w.calls = nil
	return w
}

func deploys() statement.Setup {
	return statement.Setup{Action: "allow", Part: "deploy", Unit: odoo, Deploy: &statement.SetupDeploy{Also: []string{}, Repository: "git@git.example.com:acme/odoo.git",
		Submodules: []string{}, HostKeys: []string{hostKey}}}
}

func noDeploys() statement.Setup {
	return statement.Setup{Action: "remove", Part: "deploy", Unit: odoo}
}

// orderFor is a whole order for environment 41, as SHISO would sign it.
func (w *world) orderFor(o statement.Setup) statement.Statement {
	now := w.s.now()
	return statement.Statement{Version: 1, Kind: "setup", Number: now.UnixMilli(), AgentID: agentID, MachineID: machineID, Environment: 41, EnvironmentKind: "staging",
		Service: "systemd:" + o.Unit, Authority: "person_with_code", ApprovedBy: "user:7", OperationID: agentID, PlanDigest: strings.Repeat("a", 64),
		ExpiresAt: now.Add(time.Hour).UTC().Format("2006-01-02T15:04:05Z"), Setup: &o}
}

func sign(s statement.Statement) *setup.Order {
	b, _ := json.Marshal(s)
	text, err := canonicaljson.Canonicalize(b)
	if err != nil {
		panic(err)
	}
	return &setup.Order{Statement: string(text), Signature: base64.StdEncoding.EncodeToString(ed25519.Sign(signerKey, append([]byte(statement.Prefix), text...)))}
}

// runs starts the setup job with this request and reads its answer as the agent does.
func (w *world) runs(r setup.Request) deploy.Result {
	w.t.Helper()
	r.ID = requestID
	w.write(setupAsked+"/request.json", r.Text())
	var out bytes.Buffer
	w.s.runSetup(&out)
	if _, err := os.Lstat(w.s.at(setupAsked + "/request.json")); err == nil {
		w.t.Error("the request is still there")
	}
	if strings.Contains(out.String(), "planted-secret") {
		w.t.Errorf("a password in the answer: %s", out.String())
	}
	g := deploy.Gather{ID: requestID}
	for _, l := range strings.Split(strings.TrimSuffix(out.String(), "\n"), "\n") {
		if ended, err := g.Add(l); err != nil {
			w.t.Fatalf("%v: %s", err, out.String())
		} else if ended {
			return g.Result
		}
	}
	w.t.Fatalf("no answer: %q", out.String())
	return nil
}

func (w *world) looks(o statement.Setup) deploy.Result {
	w.t.Helper()
	return w.runs(setup.Request{Environment: 41, Look: &setup.Look{EnvironmentKind: "staging", Setup: o}})
}

func (w *world) orders(s statement.Statement) deploy.Result {
	w.t.Helper()
	return w.runs(setup.Request{Environment: 41, Order: sign(s)})
}

// setsUp looks and then orders exactly that, as SHISO does.
func (w *world) setsUp(o statement.Setup) deploy.Result {
	w.t.Helper()
	seen := w.looks(o)
	if seen["result"][0] != "ready" {
		w.t.Fatalf("the look: %v", seen)
	}
	o.Seen = setup.Sum(seen[deploy.Text])
	return w.orders(w.orderFor(o))
}

func result(r deploy.Result) string {
	return strings.Join(append(slices.Clone(r["result"]), r["reason"]...), ": ")
}

// besides is the server without what a look may change: its request and the last text.
func (w *world) besides() string {
	os.RemoveAll(w.s.at(setupAsked + "/request.json"))
	var kept []string
	for _, l := range strings.Split(w.whole(), "\n") {
		if !strings.Contains(l, "/var/lib/shiso-setup") && !strings.Contains(l, setupAsked) && !strings.Contains(l, lockPath) && !strings.HasPrefix(l, w.s.root+"/run ") {
			kept = append(kept, l)
		}
	}
	return strings.Join(kept, "\n")
}

// 14 and 15: a look changes nothing, whichever way it ends, and says the same each time.
func TestALookChangesNothing(t *testing.T) {
	other := deploys()
	other.Unit = "nginx.service"
	withTick := deploys()
	withTick.Logs = true
	for name, c := range map[string]struct {
		there bool // the environment is set up already
		ask   statement.Setup
		want  string
	}{
		"the first time":       {false, deploys(), "ready"},
		"nothing to do":        {true, deploys(), "nothing"},
		"take away":            {true, noDeploys(), "ready"},
		"refused":              {false, other, "refused"},
		"nothing to take away": {false, noDeploys(), "refused"},
		"with a tick":          {false, withTick, "ready"},
		"a tick alone":         {false, ticked(true, false), "ready"},
		"no tick to take away": {false, ticked(false, false), "nothing"},
	} {
		t.Run(name, func(t *testing.T) {
			w := readyWorld(t)
			for i := range 9 { // several drop-ins and files with variables, in no order
				file := fmt.Sprintf("/etc/odoo/%d.env", i)
				w.write(file, fmt.Sprintf("X%d=1\n", i))
				w.units[odoo]["EnvironmentFiles"] += fmt.Sprintf("\n%s (ignore_errors=no)", file)
			}
			w.units[odoo]["EnvironmentFiles"] = strings.TrimPrefix(w.units[odoo]["EnvironmentFiles"], "\n")
			if c.there {
				if r := w.setsUp(deploys()); result(r) != "done" {
					t.Fatal(r)
				}
			}
			before, first := w.besides(), ""
			for range 20 {
				r := w.looks(c.ask)
				if r["result"][0] != c.want || (c.want == "refused") != (len(r["reason"]) == 1) {
					t.Fatalf("%v", r)
				}
				if said := fmt.Sprint(r); first == "" {
					first = said
				} else if said != first {
					t.Fatalf("not the same text:\n%s\n%s", first, said)
				}
			}
			if after := w.besides(); after != before {
				t.Errorf("something changed:\n%s\n---\n%s", before, after)
			}
			for _, call := range w.calls {
				if f := strings.Fields(call); f[0] == "systemctl" && !slices.Contains([]string{"show", "list-units", "list-unit-files"}, f[1]) && !c.there {
					t.Errorf("a look ran %s", call)
				}
			}
			if strings.Contains(first, "Type yes") {
				t.Error("the question itself is in the text")
			}
		})
	}
}

// 13: the first setup of an environment without records, and what an order leaves behind.
func TestASetupWritesWhatWasRead(t *testing.T) {
	w := readyWorld(t)
	seen := w.looks(deploys())
	o := deploys()
	o.Seen = setup.Sum(seen[deploy.Text])
	order := w.orderFor(o)
	if r := w.orders(order); result(r) != "done" {
		t.Fatal(r)
	}
	l, err := w.s.readList("e41")
	if err != nil || l.Environment != 41 || l.Kind != "staging" || l.Repository != o.Deploy.Repository {
		t.Fatalf("%+v %v", l, err)
	}
	if state, err := w.s.readState(l); err != nil || state.LastNumber < order.Number {
		t.Errorf("%+v %v", state, err)
	}
	if text := w.read(helperToml); !strings.Contains(text, filepath.Base(unitE41)) || !strings.Contains(text, filepath.Base(setupFile)) {
		t.Error(text)
	}
	before := w.besides()
	if r := w.orders(order); !strings.Contains(result(r), "refused: ") || w.besides() != before {
		t.Errorf("the same order again: %v", r)
	}
	if r := w.looks(deploys()); result(r) != "nothing" {
		t.Error(r)
	}
	changed := deploys()
	changed.Deploy.AcceptsRules = true
	if text := strings.Join(w.looks(changed)[deploy.Text], "\n"); !strings.Contains(text, "- without a person") || !strings.Contains(text, "+ without a person") || !strings.Contains(text, "code from") {
		t.Errorf("not the whole list with its changes:\n%s", text)
	}
	w.s.now = func() time.Time { return time.UnixMilli(1_800_000_060_000) }
	if r := w.setsUp(noDeploys()); result(r) != "done" || w.read(listE41) != "" || w.read(unitE41) != "" {
		t.Errorf("take away: %v", r)
	}
}

// 16: what changes between the look and the order.
func TestASetupAfterAChange(t *testing.T) {
	for name, change := range map[string]func(*world){
		"the user": func(w *world) { w.service(odoo, "other", "/usr/bin/python3 /opt/odoo/odoo-bin -c /etc/odoo/odoo.conf") },
		"the database": func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = else\n")
			w.pg = `{"found":true,"databases":[["else",true,true],["prod",true,true]]}`
		},
		"a neighbour": func(w *world) { w.service("web.service", "odoo", "/usr/bin/web") },
		"no more db_name": func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\n")
			w.pg = `{"found":true,"databases":[["else",true,true],["prod",true,true]]}`
		},
		"PYTHONPATH": func(w *world) { w.sets("Environment=PYTHONPATH=/opt/more", "/opt/more") },
	} {
		w := readyWorld(t)
		o := deploys()
		o.Seen = setup.Sum(w.looks(o)[deploy.Text])
		change(w)
		before := w.besides()
		if r := w.orders(w.orderFor(o)); result(r) != "changed" {
			t.Errorf("%s: %v", name, r)
		}
		if w.besides() != before {
			t.Errorf("%s: something was written", name)
		}
	}
}

// 11, 12, 17: orders that do not count, before a service is looked at.
func TestOrdersThatDoNotCount(t *testing.T) {
	for name, c := range map[string]struct {
		change func(*statement.Statement, *setup.Request)
		want   string
	}{
		"another agent":       {func(s *statement.Statement, _ *setup.Request) { s.AgentID = strings.Replace(agentID, "0a", "0b", 1) }, "for another server"},
		"another machine":     {func(s *statement.Statement, _ *setup.Request) { s.MachineID = strings.Repeat("b", 32) }, "for another server"},
		"another environment": {func(s *statement.Statement, _ *setup.Request) { s.Environment = 42 }, "for another environment"},
		"expired":             {func(s *statement.Statement, _ *setup.Request) { s.ExpiresAt = "2027-01-01T00:00:00Z" }, "expired"},
		"an old number":       {func(s *statement.Statement, _ *setup.Request) { s.Number = 5 }, "newer order"},
		"a number far ahead":  {func(s *statement.Statement, _ *setup.Request) { s.Number = 1<<53 - 1 }, "number"},
		"without the code":    {func(s *statement.Statement, _ *setup.Request) { s.Authority = "person" }, "needs a person with the code"},
		"by a rule":           {func(s *statement.Statement, _ *setup.Request) { s.Authority = "rule" }, "needs a person with the code"},
		"a folder more": {func(s *statement.Statement, _ *setup.Request) {
			s.Setup.Backup = &statement.SetupBackup{Database: "prod", DatabaseNumber: 1}
		}, "not valid"},
		"a line break": {func(s *statement.Statement, _ *setup.Request) {
			s.Setup.Unit = "a\nb.service"
			s.Service = "systemd:a\nb.service"
		}, "not valid"},
	} {
		w := readyWorld(t)
		o := deploys()
		o.Seen = setup.Sum(w.looks(o)[deploy.Text])
		s, before := w.orderFor(o), w.besides()
		c.change(&s, nil)
		w.calls = nil
		r := w.orders(s)
		if got := result(r); !strings.HasPrefix(got, "refused") || !strings.Contains(got, c.want) {
			t.Errorf("%s: %s", name, got)
		}
		if w.besides() != before || len(w.calls) > 0 {
			t.Errorf("%s: something was written or asked: %v", name, w.calls)
		}
	}
	w := readyWorld(t)
	o := deploys()
	o.Seen = strings.Repeat("0", 64)
	forged := sign(w.orderFor(o))
	forged.Statement = strings.Replace(forged.Statement, "staging", "development", 1)
	if r := w.runs(setup.Request{Environment: 41, Order: forged}); !strings.Contains(result(r), "signature") {
		t.Error(r)
	}
	os.WriteFile(w.s.at(machineFile), []byte(strings.Repeat("b", 32)+"\n"), 0o644)
	if r := w.orders(w.orderFor(o)); !strings.HasPrefix(result(r), "refused") {
		t.Errorf("a copy of the server: %v", r)
	}
}

// The clock of SHISO may be 70 minutes ahead, and the first setup of an environment must not take that number back.
func TestTheNumberOfASetupStays(t *testing.T) {
	w := readyWorld(t)
	o := deploys()
	o.Seen = setup.Sum(w.looks(o)[deploy.Text])
	order := w.orderFor(o)
	order.Number = w.s.now().Add(65 * time.Minute).UnixMilli()
	if r := w.orders(order); result(r) != "done" {
		t.Fatal(r)
	}
	if state, err := w.s.readState(List{Environment: 41}); err != nil || state.LastNumber != order.Number {
		t.Errorf("%+v %v: the order counts a second time", state, err)
	}
}

// Requests come from the agent, which can be taken over.
func TestTheSetupJobTakesOnlyItsRequests(t *testing.T) {
	good := setup.Request{ID: requestID, Environment: 41, Look: &setup.Look{EnvironmentKind: "staging", Setup: deploys()}}
	both := good
	both.Order = &setup.Order{}
	neither := good
	neither.Look = nil
	for name, text := range map[string]string{
		"nothing in it":  "",
		"an extra field": strings.Replace(good.Text(), `"version"`, `"folder":"/etc","version"`, 1),
		"two":            both.Text(),
		"neither":        neither.Text(),
		"a check":        checkText,
		"with a space":   good.Text() + " ",
	} {
		w := readyWorld(t)
		before := w.besides()
		w.write(setupAsked+"/request.json", text)
		var out bytes.Buffer
		if code := w.s.runSetup(&out); code == 0 || !strings.Contains(out.String(), "bad_request") {
			t.Errorf("%s: %s", name, out.String())
		}
		if len(w.calls) > 0 || w.besides() != before {
			t.Errorf("%s: %v", name, w.calls)
		}
	}
	w := readyWorld(t)
	os.Symlink("/etc/shadow", w.s.at(setupAsked+"/request.json"))
	var out bytes.Buffer
	if w.s.runSetup(&out); !strings.Contains(out.String(), "bad_request") {
		t.Error(out.String())
	}
}

// 1 and 7: without the yes nothing is looked at, and the lock that the removal waits for is not even touched.
func TestNoSetupWithoutTheYes(t *testing.T) {
	w := readyWorld(t)
	os.Remove(w.s.at(yesPath))
	lock, err := w.s.lockServer()
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	w.s.patience = 10 * time.Second
	start := time.Now()
	if r := w.looks(deploys()); !strings.HasPrefix(result(r), "refused") || time.Since(start) > time.Second || len(w.calls) > 0 {
		t.Errorf("%v after %s: %v", r, time.Since(start), w.calls)
	}
	o := deploys()
	o.Seen = strings.Repeat("0", 64)
	if r := w.orders(w.orderFor(o)); !strings.HasPrefix(result(r), "refused") {
		t.Error(r)
	}
}

func TestASetupWhileAnotherCommandWrites(t *testing.T) {
	w := readyWorld(t)
	lock, err := w.s.lockServer()
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	if r := w.looks(deploys()); result(r) != "busy" {
		t.Error(r)
	}
}

// 7: the setup job is stopped before the removal asks for the lock, wherever that job is.
func TestRemoveServerStopsASetupThatRuns(t *testing.T) {
	w := readyWorld(t)
	lock, err := w.s.lockServer() // the setup job has it
	if err != nil {
		t.Fatal(err)
	}
	w.stopped = func(unit string) {
		if _, err := os.Lstat(w.s.at(yesPath)); unit == filepath.Base(setupFile) && err != nil {
			lock.Close()
		}
	}
	if out, err := w.removeServer("yes\n"); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	if w.read(setupFile) != "" || strings.Contains(w.read(helperToml), "shiso-job-") {
		t.Error("the setup job is still there")
	}
}

// 7 and 38: a setup that was cut off after any of its files is finished by the next one, and taken away by a removal.
func TestASetupThatWasCutOff(t *testing.T) {
	files := []string{"/var/lib/shiso-deploy/41/state.json", "/var/lib/shiso-deploy/41/" + deploy.FingerprintFile, listE41, dropIn17, unitE41, helperToml}
	for cut := range files {
		for _, again := range []bool{true, false} {
			w := readyWorld(t)
			w.s.now = func() time.Time { return time.UnixMilli(1_800_000_000_000) }
			listed := w.read(helperToml)
			if r := w.setsUp(deploys()); result(r) != "done" {
				t.Fatal(r)
			}
			for _, f := range files[cut:] {
				os.Remove(w.s.at(f))
			}
			os.Remove(w.s.at(wanted(filepath.Base(unitE41))))
			w.write(helperToml, listed)
			w.s.now = func() time.Time { return time.UnixMilli(1_800_000_060_000) }
			if again {
				if r := w.setsUp(deploys()); result(r) != "done" || w.read(unitE41) == "" || !strings.Contains(w.read(helperToml), filepath.Base(unitE41)) {
					t.Errorf("cut off before %s: %v", files[cut], r)
				}
				continue
			}
			if out, err := w.removeServer("yes\n"); err != nil || w.read(listE41) != "" || w.read(unitE41) != "" || w.read(dropIn17) != "" || strings.Contains(w.read(helperToml), "shiso-job-") {
				t.Errorf("cut off before %s, removed: %v\n%s", files[cut], err, out)
			}
		}
	}
}

// A setup that restarted the agent would lose its answer.
func TestASetupNeverRestartsTheAgent(t *testing.T) {
	w := readyWorld(t)
	if r := w.setsUp(deploys()); result(r) != "done" {
		t.Fatal(r)
	}
	if i := slices.IndexFunc(w.calls, func(c string) bool { return strings.HasSuffix(c, agentUnit) && !strings.HasPrefix(c, "systemctl show") }); i >= 0 {
		t.Error(w.calls[i])
	}
	os.Remove(w.s.at(agentDropIn))
	if r := w.looks(noDeploys()); !strings.Contains(result(r), "job allow server") {
		t.Error(r)
	}
	if out, err := w.allowServer("yes\n", "--approval-key", signerA); err != nil || w.read(agentDropIn) == "" {
		t.Errorf("%v\n%s", err, out)
	}
	if out, _ := w.allowServer("yes\n", "--approval-key", signerA); !strings.Contains(out, "nothing changes") {
		t.Error(out)
	}
}

// 39: the list is there, the unit is gone and a change was cut off.
func TestASetupPutsTheUnitBackFirst(t *testing.T) {
	w := readyWorld(t)
	if r := w.setsUp(deploys()); result(r) != "done" {
		t.Fatal(r)
	}
	os.WriteFile(w.s.at(state41), []byte(`{"change":{"new":`+recordOf("r2")+`,"phase":"link"},"current":null,"last_number":7,"version":1}`+"\n"), 0o600)
	w.write(helper.ClosedMark("systemd:"+odoo), "")
	os.Remove(w.s.at(unitE41))
	w.stop(odoo)
	w.starts = func(unit string) {
		if unit == filepath.Base(unitE41) {
			var out bytes.Buffer
			w.s.runDeploy([]string{"--name", "e41"}, &out)
			os.Remove(w.s.at(helper.ClosedMark("systemd:" + odoo)))
		}
	}
	if r := w.looks(noDeploys()); !strings.HasPrefix(result(r), "refused") {
		t.Errorf("taken away with an unfinished change: %v", r)
	}
	w.s.now = func() time.Time { return time.UnixMilli(1_800_000_060_000) }
	if r := w.setsUp(deploys()); result(r) != "done" || w.read(unitE41) == "" || strings.Contains(w.read(state41), `"phase"`) {
		t.Errorf("%v\n%s", r, w.read(state41))
	}
}

// 19: what an administrator pastes comes from the server, and from nowhere else.
func TestLinesToPasteStayOnTheServer(t *testing.T) {
	const line = "REVOKE CREATE ON SCHEMA public FROM PUBLIC;"
	w := readyWorld(t)
	w.doors(`["REVOKE ALL",true,true],["else",true,true],["prod",true,true]`)
	w.pg = strings.Replace(w.pg, `["else",false,false]`, `["else",false,false],["REVOKE ALL",true,false]`, 1)
	w.inside = map[string]string{"else": open}
	r := w.looks(deploys())
	if said := fmt.Sprint(r); strings.Contains(said, "REVOKE") || !strings.Contains(said, "job last") {
		t.Errorf("%s", said)
	}
	var out bytes.Buffer
	if err := w.s.last(&out); err != nil || !strings.Contains(out.String(), line) || !strings.Contains(out.String(), `"REVOKE ALL"`) ||
		!strings.HasPrefix(out.String(), "2027-01-15T08:00:00Z, ") || !strings.Contains(strings.Split(out.String(), "\n")[0], ", environment 41, deploy, allow, "+odoo) {
		t.Errorf("%v\n%s", err, out.String())
	}
	if info, err := os.Lstat(w.s.at(lastText)); err != nil || info.Mode().Perm() != 0o600 {
		t.Errorf("%v %v", info, err)
	}
	if info, err := os.Lstat(w.s.at(filepath.Dir(lastText))); err != nil || info.Mode().Perm() != 0o700 {
		t.Errorf("%v %v", info, err)
	}
}

// 20: whatever a look is asked about, the answer is a refusal without a password.
func TestALookAtWhatIsNoOdoo(t *testing.T) {
	w := readyWorld(t)
	w.service("web.service", "other", "/usr/bin/web")
	for _, unit := range []string{"web.service", "nginx.service", "shiso-agent.service", "sshd.service", "nothing.service"} {
		o := deploys()
		o.Unit = unit
		if r := w.looks(o); !strings.HasPrefix(result(r), "refused") {
			t.Errorf("%s: %v", unit, r)
		}
	}
}
