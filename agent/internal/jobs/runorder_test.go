package jobs

// The request "run" of the deploy job: one signed order is taken once, judged completely, and its end is written
// down. Every refusal is the order of TestAGoodOrderIsTakenAndGoesNoFurtherYet with one thing changed.

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/hex"
	"errors"
	"os"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

type alter = func(o, dep map[string]any)

func set(key string, value any) alter { return func(o, _ map[string]any) { o[key] = value } }

func ofDeploy(key string, value any) alter { return func(_, dep map[string]any) { dep[key] = value } }

func ofRelease(key string, value any) alter {
	return func(_, dep map[string]any) { dep["release"].(map[string]any)[key] = value }
}

// changed is a setup that asks for something else than the one before: one with nothing to change ends before it
// looks at anything.
func changed() []string { return argsOf("--submodule", "git@git.example.com:a/b") }

// notBuilt is the end of an order that passed every check, as long as nothing is switched yet.
const notBuilt = "not_built"

func TestAGoodOrderIsTakenAndGoesNoFurtherYet(t *testing.T) {
	d := deployable(t)
	if r := d.checked(); len(r["changed"])+len(r["shared"]) != 0 {
		t.Fatal("the server of this test is not as its administrator allowed it:", r)
	}
	d.refusedAfter(d.order(), notBuilt)
	if d.asks != 1 {
		t.Errorf("the modules were asked %d times", d.asks)
	}
	// The same with other folders in the order, which odoo.conf keeps until a deploy is built.
	d = deployable(t)
	d.refusedAfter(d.order(d.addonsPath([]string{currentCode, odooFolder})), notBuilt)
}

// addonsPath is the change of odoo.conf as SHISO reads it from a check.
func (d *deploying) addonsPath(after []string) alter {
	d.t.Helper()
	r := d.checked()
	if len(r["odoo_conf_fingerprint"]) != 1 {
		d.t.Fatal("no mark of odoo.conf:", r)
	}
	return ofDeploy("addons_path", map[string]any{"before": r["addons_path"], "after": after, "file_sha256": r["odoo_conf_fingerprint"][0]})
}

// Step 1: an order that does not count changes nothing, not even run.json, and the answer says why.
func TestAnOrderThatDoesNotCountChangesNothing(t *testing.T) {
	otherKey := ed25519.NewKeyFromSeed(make([]byte, ed25519.SeedSize))
	word := func(e *release.Refusal) string { return e.Code }
	for name, c := range map[string]struct {
		order func(d *deploying) *setup.Order
		want  string
	}{
		"unsigned":              {func(d *deploying) *setup.Order { o := d.order(); o.Signature = ""; return o }, word(statement.ErrBadSignature)},
		"signed by another key": {func(d *deploying) *setup.Order { return signedText(d.order().Statement, otherKey) }, word(statement.ErrBadSignature)},
		"changed after signing": {func(d *deploying) *setup.Order {
			o := d.order()
			o.Statement = strings.Replace(o.Statement, `"user:7"`, `"user:8"`, 1)
			return o
		}, word(statement.ErrBadSignature)},
		"two orders in one": {func(d *deploying) *setup.Order {
			return signedText(d.order().Statement+d.order().Statement, signerKey)
		}, word(statement.ErrBadStatement)},
		"a setup": {func(d *deploying) *setup.Order {
			s := deploys()
			s.Seen = strings.Repeat("0", 64) // a whole order of its kind, but no deploy
			return sign(d.orderFor(s))
		}, word(statement.ErrWrongOrder)},
		"another agent": {func(d *deploying) *setup.Order {
			return d.order(set("agent_id", "0a1b2c3d-0000-4000-8000-000000000002"))
		}, word(statement.ErrWrongServer)},
		"another machine":     {func(d *deploying) *setup.Order { return d.order(set("machine_id", strings.Repeat("e", 32))) }, word(statement.ErrWrongServer)},
		"another environment": {func(d *deploying) *setup.Order { return d.order(set("environment", 42)) }, word(statement.ErrWrongEnvironment)},
		"another service":     {func(d *deploying) *setup.Order { return d.order(set("service", "systemd:odoo-18.service")) }, word(statement.ErrWrongEnvironment)},
		"another kind":        {func(d *deploying) *setup.Order { return d.order(set("environment_kind", "staging")) }, word(statement.ErrWrongKind)},
		"expired": {func(d *deploying) *setup.Order {
			return d.order(set("expires_at", d.s.now().Add(-time.Second).UTC().Format(clockFormat)))
		}, word(statement.ErrExpired)},
		"ends too far ahead": {func(d *deploying) *setup.Order {
			return d.order(set("expires_at", d.s.now().Add(2*time.Hour).UTC().Format(clockFormat)))
		}, word(statement.ErrTooFarAhead)},
		"a number from the future": {func(d *deploying) *setup.Order {
			return d.order(set("number", d.number()+(71*time.Minute).Milliseconds()))
		}, word(statement.ErrNumberAhead)},
		"a number below the lowest of the server": {func(d *deploying) *setup.Order { return d.order(set("number", 1)) }, word(statement.ErrOldNumber)},
		"production without the code":             {func(d *deploying) *setup.Order { return d.order(set("authority", "person")) }, word(statement.ErrCodeRequired)},
		"another release runs":                    {func(d *deploying) *setup.Order { return d.order(ofRelease("replaces", "r0")) }, word(statement.ErrWrongRelease)},
		"an unknown database":                     {func(d *deploying) *setup.Order { return d.order(ofDeploy("databases", []string{"else"})) }, word(statement.ErrWrongDatabase)},
		"Enterprise": {func(d *deploying) *setup.Order {
			return d.order(ofDeploy("enterprise", map[string]any{"commit": theCommit, "content_number": strings.Repeat("1", 64), "odoo_version": "19.0"}))
		}, word(statement.ErrEnterprise)},
		"one backup as before": {func(d *deploying) *setup.Order {
			return d.order(ofDeploy("backup", nil), func(_, dep map[string]any) { delete(dep, "backups") })
		}, word(statement.ErrBadStatement)},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			d.refusedAtOnce(c.order(d), c.want)
		})
	}
}

// A request that is not the one form of a run is used up and nothing else; the form itself is taken.
func TestARunIsAskedForInOneForm(t *testing.T) {
	d := deployable(t)
	o := d.order()
	good := runRequest(o)
	at := d.s.at(requests + "/" + deploy.RequestFile)
	before, same := d.whole(), d.asItWas()
	for name, plant := range map[string]func(){
		"a link":        func() { d.write0(d.python+"/request", good); os.Symlink(d.python+"/request", at) },
		"a pipe":        func() { unix.Mkfifo(at, 0o666) },
		"huge":          func() { d.write0(at, good); os.Truncate(at, 1<<30) },
		"too long":      func() { d.write0(at, good+strings.Repeat(" ", 128<<10+1-len(good))) },
		"another field": func() { d.write0(at, strings.Replace(good, `"request"`, `"release":"r9","request"`, 1)) },
		"a space":       func() { d.write0(at, strings.Replace(good, `"order":`, `"order": `, 1)) },
		"two orders": func() {
			d.write0(at, strings.Replace(good, `"request"`, `"order":{"statement":"{}","signature":""},"request"`, 1))
		},
		"no order":     func() { d.write0(at, `{"id":"`+requestID+`","request":"run","version":1}`) },
		"a null order": func() { d.write0(at, `{"id":"`+requestID+`","order":null,"request":"run","version":1}`) },
		"version 2":    func() { d.write0(at, strings.Replace(good, `"version":1}`, `"version":2}`, 1)) },
		"no id":        func() { d.write0(at, strings.Replace(good, requestID, "../x", 1)) },
	} {
		plant()
		_, lines := d.start()
		if lines[len(lines)-1] != `{"v":1,"event":"failed","error":"bad_request"}` || len(d.requestsLeft()) > 0 || d.whole() != before {
			t.Errorf("%s: %q, left %v", name, lines, d.requestsLeft())
		}
		os.RemoveAll(at)
	}
	same()
	d.refusedAfter(o, notBuilt)
}

// The server must still be as its administrator allowed it, and able to say so.
func TestARunLooksAtTheServerBeforeItTakesTheOrder(t *testing.T) {
	for name, c := range map[string]struct {
		change func(d *deploying)
		want   string
	}{
		"another role": {func(d *deploying) { d.write(odooConf, d.read(odooConf)+"db_user = other\n") }, "server_changed"},
		"another group of the service": {func(d *deploying) {
			d.units[odoo]["Group"], d.groups["web"], d.groups["5000"] = "web", "5000", "5000"
		}, "server_changed"},
		"nobody says which agent this is": {func(d *deploying) { os.Remove(d.s.at(enrolledPath)) }, "cannot_judge"},
		"the look takes too long":         {func(d *deploying) { d.s.limit = 0 }, "cannot_judge"},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			o := d.order()
			c.change(d)
			d.refusedAtOnce(o, c.want)
		})
	}
	// A backup that was set up after the deploys does not refuse every deploy.
	d := deployable(t)
	l := d.list()
	l.Backups = "/var/backups/another"
	d.write(list41, l.text())
	now := l
	if _, err := d.s.judge(context.Background(), &now); err != nil || !slices.Contains(l.changedTo(now), "backup_folder") {
		t.Fatal("the folder of the backups is not another one:", err, l.changedTo(now))
	}
	d.refusedAfter(d.order(), notBuilt)
}

// Another environment in reach: no rule of SHISO's deploys there.
func TestARuleDoesNotDeployWhereAnotherEnvironmentIsInReach(t *testing.T) {
	rules := func(t *testing.T) (*deploying, *setup.Order) {
		d := deployable(t, setUpWith("--kind", "development", "--accept-rules"))
		d.runsNow()
		d.folders(odooFolder, currentCode)
		d.checked()
		return d, d.order(set("environment_kind", "development"), set("authority", "rule"), set("approved_by", "rule:deploy.development"))
	}
	d, o := rules(t)
	d.refusedAfter(o, notBuilt)

	d, o = rules(t)
	d.write("/etc/odoo/dev.conf", "[options]\ndb_name = dev\n")
	d.service("odoo-dev.service", "odoo", "/usr/bin/odoo -c /etc/odoo/dev.conf")
	if r := d.checked(); len(r["shared"]) == 0 {
		t.Fatal("nothing is shared on the server of this test")
	}
	before, same := d.whole(), d.asItWas()
	if said := d.runs(o); said != "refused:shared" {
		t.Errorf("%q", said)
	}
	same()
	if d.whole() != before {
		t.Error("something changed")
	}
}

// Step 3: the order is taken, and everything is looked at before Odoo is touched.
func TestWhatARunRefusesBeforeOdooIsTouched(t *testing.T) {
	appends := func(path string) func(*deploying) {
		return func(d *deploying) { d.write(path, d.read(path)+"# of an earlier agent\n") }
	}
	removes := func(path string) func(*deploying) { return func(d *deploying) { os.Remove(d.s.at(path)) } }
	release2 := env41 + "/releases/r2"
	for name, c := range map[string]struct {
		change func(d *deploying) // before the order is made
		order  func(d *deploying) alter
		later  func(d *deploying) // after it
		want   string
	}{
		"no unit for the question":       {later: removes(pendingFile), want: "set_up_again"},
		"the question's unit is another": {later: appends(pendingFile), want: "set_up_again"},
		"no unit for the check":          {later: removes("/etc/systemd/system/shiso-job-try-e41.service"), want: "set_up_again"},
		"the check's unit is another":    {later: appends("/etc/systemd/system/shiso-job-try-e41.service"), want: "set_up_again"},
		"the deploy's unit is another":   {later: appends(unit41), want: "set_up_again"},

		"modules to update": {order: func(*deploying) alter {
			return func(_, dep map[string]any) { dep["modules"], dep["update_minutes"] = []string{"sale_x"}, 120 }
		}, want: "not_supported"},
		"keep":              {order: func(*deploying) alter { return ofDeploy("direction", "keep") }, want: "not_supported"},
		"go back":           {order: func(*deploying) alter { return ofDeploy("direction", "go_back") }, want: "not_supported"},

		"somebody linked a release": {later: func(d *deploying) { os.Symlink("releases/r2", d.s.at(env41+"/current")) }, want: "link_changed"},

		"a release that is not there": {order: func(*deploying) alter { return ofRelease("name", "r9") }, want: "bad_release"},
		"another content number":      {order: func(*deploying) alter { return ofRelease("content_number", strings.Repeat("1", 64)) }, want: "bad_release"},
		"another commit":              {order: func(*deploying) alter { return ofRelease("commit", strings.Repeat("b", 40)) }, want: "bad_release"},
		"other packages": {order: func(*deploying) alter {
			return ofDeploy("packages", []any{map[string]any{"file": "xlrd-2.0.1-py2.py3-none-any.whl", "sha256": strings.Repeat("1", 64)}})
		}, want: "bad_release"},
		"a file changed":              {later: func(d *deploying) { d.write(release2+"/code/sale_x/__manifest__.py", "{'x': 1}\n") }, want: "bad_release"},
		"others can write a file":     {later: func(d *deploying) { os.Chmod(d.s.at(release2+"/code/sale_x/__init__.py"), 0o666) }, want: "bad_release"},
		"the release is not finished": {later: removes(release2 + "/release.json"), want: "bad_release"},

		"odoo.conf changed since the check": {order: func(d *deploying) alter { return d.addonsPath([]string{currentCode, odooFolder}) },
			later: func(d *deploying) { d.write(odooConf, d.read(odooConf)+"workers = 2\n") }, want: "conf_changed"},
		"the service says its folders itself": {order: func(d *deploying) alter { return d.addonsPath([]string{currentCode, odooFolder}) },
			later: func(d *deploying) {
				d.write("/proc/"+d.units[odoo]["MainPID"]+"/environ", "ODOO_ADDONS_PATH=/srv/x\x00")
			}, want: "conf_not_writable"},
		"a folder that the release has not": {order: func(d *deploying) alter { return d.addonsPath([]string{env41 + "/current/code/none", odooFolder}) }, want: "folder_missing"},

		"odoo.conf does not name current":       {change: func(d *deploying) { d.folders(odooFolder) }, want: "not_in_use"},
		"odoo.conf names a release by its name": {change: func(d *deploying) { d.folders(odooFolder, currentCode, release2+"/code") }, want: "not_in_use"},
		"an entry with a variable":              {change: func(d *deploying) { d.folders(currentCode, "$HOME/addons") }, want: "not_in_use"},
		"an entry with a home":                  {change: func(d *deploying) { d.folders(currentCode, "~/addons") }, want: "not_in_use"},
		"a link into the releases": {change: func(d *deploying) {
			os.MkdirAll(d.s.at("/srv"), 0o755)
			os.Symlink("../opt/shiso/envs/41/releases/r2/code", d.s.at("/srv/addons"))
			d.folders(currentCode, "/srv/addons")
		}, want: "not_in_use"},
		"the order takes current away": {order: func(d *deploying) alter { return d.addonsPath([]string{odooFolder}) }, want: "not_in_use"},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			var alters []alter
			if c.change != nil {
				c.change(d)
				d.checked()
			}
			if c.order != nil {
				alters = append(alters, c.order(d))
			}
			o := d.order(alters...)
			if c.later != nil {
				c.later(d)
			}
			d.refusedAfter(o, c.want)
		})
	}
}

// Whether the order is taken before this is seen is left open: a stopped Odoo has no process to judge.
func TestAStoppedOdooIsNotDeployedTo(t *testing.T) {
	d := deployable(t)
	o := d.order()
	d.stop(odoo)
	same := d.asItWas()
	if said := d.runs(o); said != "refused:not_running" {
		t.Errorf("%q", said)
	}
	same()
	if d.asks != 0 {
		t.Error("the databases of a stopped Odoo were asked")
	}
}

// The databases of an order are those of the environment, all of them.
func TestAnOrderNamesEveryDatabase(t *testing.T) {
	d := deployable(t, databases("a1", "b1", "c1"))
	d.refusedAfter(d.order(ofDeploy("databases", []string{"a1", "b1"})), "other_databases")
	d = deployable(t, databases("a1", "b1", "c1"))
	d.refusedAfter(d.order(), notBuilt)
}

// A module that waits would be installed, upgraded or removed at the next start: the database is named.
func TestAModuleThatWaitsRefusesTheRun(t *testing.T) {
	for _, state := range []string{"to install", "to upgrade", "to remove"} {
		d := deployable(t, databases("a1", "b1", "c1"))
		d.says(moduleIsThere, `[["sale_x","installed","1.0"],["stock","`+state+`","1.0"]]`, moduleIsThere)
		result := d.refusedAfter(d.order(), "modules_pending")
		if !slices.Equal(result["database"], []string{"b1"}) {
			t.Errorf("%s: %v", state, result)
		}
	}
	d := deployable(t)
	d.says(`[["sale_x","uninstallable",""]]`)
	d.refusedAfter(d.order(), notBuilt)
}

// No answer is not "clear".
func TestAQuestionAboutModulesWithoutAWholeAnswerRefusesTheRun(t *testing.T) {
	for name, change := range map[string]func(*deploying){
		"Python fails":           func(d *deploying) { d.write0(d.python+"/fails", "") },
		"a database is left out": func(d *deploying) { d.says(moduleIsThere) },
		"ended by a signal": func(d *deploying) {
			d.mangle = func(s string) string { first, _, _ := strings.Cut(s, "\n"); return first + "\n" }
		},
		"answered twice":          func(d *deploying) { d.mangle = func(s string) string { return s + s } },
		"nothing in the journal":  func(d *deploying) { d.mangle = func(string) string { return "" } },
		"a unit that ended badly": func(d *deploying) { d.startFails = true },
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t, databases("a1", "b1"))
			change(d)
			d.refusedAfter(d.order(), "modules_unknown")
			if d.asks != 1 {
				t.Errorf("asked %d times", d.asks)
			}
		})
	}
}

// readsModules: a question that reads the modules of a database, not only one that looks for the table.
var readsModules = regexp.MustCompile(`(?i)(from|join)\s+(public\.)?"?ir_module_module`)

// The modules are asked as Odoo's own user, by a unit of its own that takes no request.
func TestTheModulesAreAskedByAUnitOfOdoosUser(t *testing.T) {
	d := deployable(t)
	unit := d.read(pendingFile)
	for _, want := range []string{"\nUser=odoo\n", "\nExecStart=/usr/local/bin/shiso-agent job run ", "\nNoNewPrivileges=yes\n"} {
		if !strings.Contains(unit, want) {
			t.Errorf("%s does not say %q: %q", pendingUnit, want, unit)
		}
	}
	if strings.Contains(unit, "planted-secret") || strings.Contains(unit, "/var/lib/shiso-jobs") {
		t.Errorf("a password, or a request folder:\n%s", unit)
	}
	if _, err := os.Lstat(d.s.at("/var/lib/shiso-jobs/shiso-job-facts-pending-e41")); err == nil {
		t.Error("the question has a folder for requests")
	}
	if strings.Contains(d.read("/etc/shiso-agent/helper.toml"), "facts-pending") {
		t.Error("the agent may start the question's unit")
	}
	if r := d.checked(); len(r["shared"])+len(r["changed"]) != 0 {
		t.Error("its own unit counts:", r)
	}
	d.refusedAfter(d.order(), notBuilt)
	for _, call := range d.calls {
		if readsModules.MatchString(call) || strings.Contains(call, "planted-secret") {
			t.Errorf("asked as PostgreSQL's superuser, or with a password: %s", call)
		}
	}
	if _, err := d.remove("yes"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Lstat(d.s.at(pendingFile)); err == nil {
		t.Error("the unit stays after the deploys are removed")
	}
}

// How a result is heard after a power cut: the same order is answered from the record, before every refusal.
func TestTheSameOrderTwiceIsAnsweredFromTheRecord(t *testing.T) {
	for _, word := range []string{notBuilt, "modules_pending"} {
		d := deployable(t)
		if word != notBuilt {
			d.says(`[["sale_x","to upgrade","1.0"]]`)
		}
		o := d.order()
		first := d.refusedAfter(o, word)
		again := func(what string) {
			t.Helper()
			before, same := d.whole(), d.asItWas()
			// The whole answer, the database too: it is what SHISO hears after a power cut.
			if said, result := d.sends(runRequest(o)); said != "refused:"+word || !reflect.DeepEqual(result, first) {
				t.Errorf("%s: %q %v, want refused:%s %v", what, said, result, word, first)
			}
			same()
			if d.whole() != before || d.asks != 1 {
				t.Errorf("%s: something was done again", what)
			}
		}
		again("at once")
		// A bad request after it leaves the answer.
		record := d.read(run41)
		if said := d.runs(d.order(set("authority", "person"), set("number", d.number()+1))); said != "refused:"+statement.ErrCodeRequired.Code || d.read(run41) != record {
			t.Errorf("a bad order after a run: %q, run.json %q", said, d.read(run41))
		}
		again("after a bad one")
		d.stop(odoo)
		d.write(odooConf, d.read(odooConf)+"db_user = other\n")
		later := d.s.now().Add(2 * time.Hour)
		d.s.now = func() time.Time { return later }
		os.Remove(d.s.at(pendingFile))
		d.checked()
		again("expired, on a server that changed")
	}
}

func TestANumberCountsOnce(t *testing.T) {
	d := deployable(t)
	first := d.number()
	d.refusedAfter(d.order(), notBuilt)
	record := d.read(run41)
	d.asks = 0
	for name, number := range map[string]int64{"the same number": first, "an older one": first - 1} {
		d.refusedAtOnce(d.order(set("number", number), set("plan_digest", strings.Repeat("b", 64))), statement.ErrOldNumber.Code)
		if d.read(run41) != record {
			t.Error(name, "changed run.json")
		}
	}
	// And a newer one is a run of its own.
	d.refusedAfter(d.order(set("number", first+1)), notBuilt)
}

// Every end after the order was taken writes "done", an error too.
func TestAnOrderThatCannotBeUsedUpStillEndsTheRun(t *testing.T) {
	d := deployable(t)
	if err := os.Mkdir(d.s.at(state41)+".new", 0o700); err != nil { // the number cannot be written
		t.Fatal(err)
	}
	same := d.asItWas()
	said := d.runs(d.order())
	same()
	r, there := d.runRecord()
	if !there || r.Phase != deploy.RunDone || r.Outcome == "" || r.Reason == notBuilt || d.asks != 0 {
		t.Errorf("%q: run.json %v %+v, asked %d", said, there, r, d.asks)
	}
}

// A run that was cut off before Odoo was touched ends as failed at the next start, and nothing waits for it.
func TestAStartEndsARunThatWasCutOff(t *testing.T) {
	record := func(d *deploying, phase, order string) {
		d.write(run41, deploy.Run{Version: 1, Order: order, Operation: agentID, Phase: phase, AcceptedAt: "2027-01-15T08:00:00Z"}.Text())
		os.Chmod(d.s.at(run41), 0o600)
	}
	d := deployable(t)
	o := d.order()
	record(d, deploy.RunAccepted, hashOf(o))
	// Until then the setup waits, and what it tells the administrator to start is what settles it.
	if _, err := d.allow("yes", changed()); err == nil || !strings.Contains(err.Error(), deployUnit41) {
		t.Errorf("the setup beside a run that was cut off: %v", err)
	}
	same := d.asItWas()
	d.starts41()
	same()
	if r, _ := d.runRecord(); r.Phase != deploy.RunDone || r.Outcome != "failed" || r.Reason != "interrupted" || r.Order != hashOf(o) || r.AcceptedAt != "2027-01-15T08:00:00Z" {
		t.Errorf("run.json: %+v", r)
	}
	if said := d.runs(o); said != "failed:interrupted" || d.asks != 0 {
		t.Errorf("%q", said)
	}
	d.mustAllow(changed())

	// The later phases belong to what stops Odoo, which this agent never does: nothing is touched.
	for _, text := range []string{deploy.RunClosed, deploy.RunOpened, deploy.RunGoingBack, "waiting", ""} {
		d := deployable(t)
		if text == "" {
			d.write(run41, "{")
			os.Chmod(d.s.at(run41), 0o600)
		} else {
			record(d, text, strings.Repeat("a", 64))
		}
		before, same := d.whole(), d.asItWas()
		for _, request := range []string{checkText, runRequest(d.order())} {
			if said, _ := d.sends(request); said != "job:bad_state" {
				t.Errorf("phase %q: %q", text, said)
			}
		}
		same()
		if d.whole() != before {
			t.Errorf("phase %q: something changed", text)
		}
	}
}

// A power cut at each point: one answer afterwards, and the number used once. What a cut leaves is the two records.
func TestAPowerCutAtEachPointLeavesOneAnswer(t *testing.T) {
	d := deployable(t)
	o := d.order()
	number := d.number()
	type left struct {
		state, run string
	}
	var cuts []left
	steps := 0
	now := func() { cuts = append(cuts, left{d.read(state41), d.read(run41)}) }
	runStep = func() { steps++; now() }
	d.during = now
	t.Cleanup(func() { runStep = func() {} })
	if said := d.runs(o); said != "refused:"+notBuilt {
		t.Fatalf("%q", said)
	}
	runStep, d.during = func() {}, nil
	now()
	if steps < 5 {
		t.Errorf("runStep was called %d times: it is called before and after each record that a run writes", steps)
	}
	seen := map[string]bool{}
	setups := 0
	for _, c := range cuts {
		os.Remove(d.s.at(run41))
		d.write(state41, c.state)
		phase := ""
		if c.run != "" {
			d.write(run41, c.run)
			os.Chmod(d.s.at(run41), 0o600)
			r, _ := d.runRecord()
			phase = r.Phase
		}
		used := d.lastNumber() == number
		point := phase + map[bool]string{true: ", number used", false: ""}[used]
		if seen[point] {
			continue
		}
		seen[point] = true
		want := "refused:" + notBuilt
		switch {
		case phase == "" && used:
			t.Error("the number is used and no record says for what")
			continue
		case phase == deploy.RunAccepted:
			want = "failed:interrupted"
		}
		for _, again := range []string{"first", "second"} {
			if said := d.runs(o); said != want {
				t.Errorf("after a cut at %q, the %s time: %q, want %s", point, again, said, want)
			}
		}
		if r, there := d.runRecord(); !there || r.Phase != deploy.RunDone {
			t.Errorf("after a cut at %q: %+v", point, r)
		}
		// Each time something to change: a setup with nothing to do looks at nothing.
		setups++
		d.mustAllow([][]string{argsOf(), changed()}[setups%2])
	}
	for _, point := range []string{"", "accepted", "accepted, number used", "done, number used"} {
		if !seen[point] {
			t.Errorf("no cut left %q: the record is written first, then the number (seen %v)", point, seen)
		}
	}
}

// The lock is held from before the first step to the end.
func TestARunHoldsTheLockToItsEnd(t *testing.T) {
	d := deployable(t)
	d.s.patience = 0
	records, err := os.OpenRoot(d.s.at("/var/lib/shiso-deploy/41"))
	if err != nil {
		t.Fatal(err)
	}
	defer records.Close()
	calls, free := 0, 0
	d.during = func() {
		calls++
		if lock, err := deploy.Lock(records, 0); !errors.Is(err, deploy.ErrLocked) {
			free++
			if err == nil {
				lock.Close()
			}
		}
	}
	d.refusedAfter(d.order(), notBuilt)
	if calls == 0 || free > 0 || d.asks != 1 {
		t.Errorf("the lock was free at %d of %d steps", free, calls)
	}
	d.during, d.asks = nil, 0
	// And while somebody else places or sets up, a run does not begin.
	held, err := deploy.Lock(records, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer held.Close()
	o := d.order(set("number", d.number()+1), set("plan_digest", hex.EncodeToString(make([]byte, 32))))
	before, same := d.whole(), d.asItWas()
	if said := d.runs(o); said != "job:locked" || d.whole() != before || d.asks != 0 {
		t.Errorf("%q", said)
	}
	same()
}

// No file means "no run", so "accepted" is on the disk before anything else is done for the order.
func TestTheRecordSaysAcceptedBeforeTheDatabasesAreAsked(t *testing.T) {
	d := deployable(t)
	seen := 0
	d.during = func() {
		if !slices.ContainsFunc(d.calls, func(c string) bool {
			return strings.HasPrefix(c, "systemctl start") && strings.HasSuffix(c, pendingUnit)
		}) {
			return
		}
		seen++
		if r, there := d.runRecord(); !there || r.Phase != deploy.RunAccepted || d.lastNumber() != d.number() {
			t.Errorf("after the question was put: %v %+v, number %d", there, r, d.lastNumber())
		}
	}
	d.refusedAfter(d.order(), notBuilt)
	if seen == 0 {
		t.Error("the databases were not asked")
	}
}

// odoo.conf that cannot be read for certain refuses the run: the record of the releases in use is then an old one.
func TestAnOdooConfThatCannotBeReadForCertainRefusesTheRun(t *testing.T) {
	for name, damage := range map[string]func(d *deploying){
		"gone":                          func(d *deploying) { os.Remove(d.s.at(odooConf)) },
		"a section that Odoo reads too": func(d *deploying) { d.write(odooConf, "[DEFAULT]\naddons_path = /x\n"+d.read(odooConf)) },
		"addons_path twice":             func(d *deploying) { d.write(odooConf, d.read(odooConf)+"addons_path = "+currentCode+"\n") },
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			o := d.order()
			damage(d)
			same := d.asItWas()
			if said := d.runs(o); !strings.HasPrefix(said, "refused:") || said == "refused:"+notBuilt {
				t.Errorf("%q", said)
			}
			same()
		})
	}
}

// run.json is compared byte for byte. A file as the agent before wrote it stays readable, or one update would keep
// every server from setting up, removing and placing.
func TestARunRecordOfTheAgentBeforeIsStillRead(t *testing.T) {
	d := deployable(t)
	o := d.order()
	d.write(run41, `{"version":1,"order":"`+hashOf(o)+`","operation":"`+agentID+`","phase":"done","accepted_at":"2027-01-15T08:00:00Z","closed_at":"","opened_at":"","outcome":"refused","reason":"not_built","was_running":false}`+"\n")
	os.Chmod(d.s.at(run41), 0o600)
	d.mustAllow(changed())
	if said := d.runs(o); said != "refused:"+notBuilt || d.asks != 0 {
		t.Errorf("%q", said)
	}
}

// The request is taken without the lock, and another can deploy meanwhile: what counts is what is there under the
// lock again.
func TestARunReadsTheStateAgainUnderItsLock(t *testing.T) {
	d := deployable(t)
	records, err := os.OpenRoot(d.s.at("/var/lib/shiso-deploy/41"))
	if err != nil {
		t.Fatal(err)
	}
	defer records.Close()
	o := d.order()
	higher := d.number() + 5
	changedMeanwhile := false
	d.ask(runRequest(o))
	var out bytes.Buffer
	d.s.runDeploy([]string{"--name", "acme-prod"}, writerFunc(func(line []byte) (int, error) {
		if bytes.Contains(line, []byte(`"event":"started"`)) {
			if lock, err := deploy.Lock(records, 0); err == nil {
				state := deploy.NoState()
				state.LastNumber = higher
				d.write(state41, state.Text())
				changedMeanwhile = true
				lock.Close()
			}
		}
		return out.Write(line)
	}))
	if !changedMeanwhile {
		t.Skip("the lock is held when the answer begins: nothing can change in between")
	}
	if !strings.Contains(out.String(), `"value":"`+statement.ErrOldNumber.Code+`"`) {
		t.Errorf("%s", out.String())
	}
	if _, there := d.runRecord(); there || d.lastNumber() != higher || d.asks != 0 {
		t.Errorf("run.json %v, last number %d, asked %d", there, d.lastNumber(), d.asks)
	}
}

type writerFunc func([]byte) (int, error)

func (f writerFunc) Write(p []byte) (int, error) { return f(p) }
