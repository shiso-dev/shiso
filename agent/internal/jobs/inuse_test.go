package jobs

import (
	"context"
	"errors"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

const (
	env41    = "/opt/shiso/envs/41"
	inUse41  = "/var/lib/shiso-deploy/41/inuse.json"
	run41    = "/var/lib/shiso-deploy/41/run.json"
	odooConf = "/etc/odoo/odoo.conf"
	noneUsed = `{"version":1,"saved":[],"back":null}` + "\n"
)

// hasRelease puts a finished release into the environment.
func (w *world) hasRelease(name string) {
	at := env41 + "/releases/" + name
	w.write(at+"/release.json", recordOf(name)+"\n")
	w.write(at+"/code/sale_x/__manifest__.py", "{}")
	w.write(at+"/python/.keep", "")
}

// addons writes addons_path into the odoo.conf that newWorld wrote.
func (w *world) addons(folders ...string) {
	w.write(odooConf, "[options]\nadmin_passwd = planted-secret\ndb_password = planted-secret\ndb_name = prod\naddons_path = "+strings.Join(folders, ",")+"\n")
}

func (w *world) starts41() {
	w.t.Helper()
	if code, lines := w.start(); code != 0 {
		w.t.Fatalf("%d %q", code, lines)
	}
}

func (w *world) used(want string) {
	w.t.Helper()
	if got := w.read(inUse41); got != want {
		w.t.Errorf("the record of the releases in use: %q, want %q", got, want)
	}
}

func TestAStartOfTheDeployJobWritesWhichReleasesOdooConfNames(t *testing.T) {
	w := allowed(t)
	for _, name := range []string{"r1", "r2", "r3"} {
		w.hasRelease(name)
	}
	w.addons("/opt/odoo/addons", env41+"/releases/r2/code", env41+"/releases/r1/code/sale_x", env41+"/releases/r1/python",
		env41+"/releases/gone/code", "/opt/shiso/envs/42/releases/r3/code", env41+"/current/code")
	w.starts41()
	w.used(`{"version":1,"saved":["r1","r2"],"back":null}` + "\n")
	// odoo.conf names "current" again: after one start nothing is held by it.
	w.addons(env41 + "/current/code")
	w.starts41()
	w.used(noneUsed)
}

func TestAnOdooConfThatCannotBeReadKeepsTheNamesThatWereSaved(t *testing.T) {
	const old = `{"version":1,"saved":["r1"],"back":null}` + "\n"
	for what, damage := range map[string]func(*world){
		"gone":          func(w *world) { os.Remove(w.s.at(odooConf)) },
		"not certain":   func(w *world) { w.write(odooConf, "[DEFAULT]\naddons_path = /x\n[options]\ndb_name = prod\n") },
		"given twice":   func(w *world) { w.write(odooConf, "[options]\naddons_path = /x\naddons_path = /y\n") },
		"no permission": func(w *world) { os.Chmod(w.s.at(odooConf), 0) },
	} {
		t.Run(what, func(t *testing.T) {
			w := allowed(t)
			w.hasRelease("r1")
			w.addons(env41 + "/releases/r1/code")
			w.starts41()
			w.used(old)
			damage(w)
			w.starts41()
			w.used(old)
			// Without a record there is none to keep, and an empty one would let every release go.
			os.Remove(w.s.at(inUse41))
			w.starts41()
			if got := w.read(inUse41); got != "" {
				t.Errorf("written without knowing anything: %q", got)
			}
		})
	}
}

func TestTheRecordIsWrittenOnlyWithTheLock(t *testing.T) {
	w := allowed(t)
	w.s.patience = 0
	w.hasRelease("r1")
	w.addons(env41 + "/releases/r1/code")
	os.Remove(w.s.at(inUse41))
	records, err := os.OpenRoot(w.s.at("/var/lib/shiso-deploy/41"))
	if err != nil {
		t.Fatal(err)
	}
	defer records.Close()
	held, err := deploy.Lock(records, 0)
	if err != nil {
		t.Fatal(err)
	}
	before := w.whole()
	w.ask(checkText)
	if code, _ := w.start(); code == 0 || w.whole() != before {
		t.Error("something was written while another had the lock")
	}
	held.Close()
	w.starts41()
	w.used(`{"version":1,"saved":["r1"],"back":null}` + "\n")
}

func TestSettingUpDeploysWritesTheFirstRecordOfTheReleasesInUse(t *testing.T) {
	w := allowed(t)
	w.used(noneUsed)
	w.hasRelease("r1")
	w.addons(env41 + "/releases/r1/code")
	os.Remove(w.s.at(inUse41))
	if out, err := w.allow("yes", argsOf("--submodule", "git@git.example.com:a/b")); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	w.used(`{"version":1,"saved":["r1"],"back":null}` + "\n")
}

func TestSettingUpAndRemovingWaitForADeployThatIsNotFinished(t *testing.T) {
	run := func(phase string) string {
		return deploy.Run{Version: 1, Order: strings.Repeat("a", 64), Operation: requestID, Phase: phase, AcceptedAt: "2027-01-03T10:00:00Z"}.Text()
	}
	const unfinished = "A deploy to environment 41 is not finished. Start shiso-job-deploy-acme-prod.service, which settles it, and then run this command again."
	const unread = "The record of the last deploy to environment 41 cannot be read (" + run41 + "). Do not deploy or set up here before a person has looked at the server."
	more := argsOf("--submodule", "git@git.example.com:a/b")
	for what, c := range map[string]struct{ text, want string }{
		"accepted": {run(deploy.RunAccepted), unfinished}, "closed": {run(deploy.RunClosed), unfinished},
		"opened": {run(deploy.RunOpened), unfinished}, "going back": {run(deploy.RunGoingBack), unfinished},
		"an unknown phase": {run("waiting"), ""}, "rubbish": {"{", unread}, "empty": {"", unread},
		"done with a space": {strings.Replace(run(deploy.RunDone), ":", ": ", 1), unread}, "done with an unknown field": {strings.Replace(run(deploy.RunDone), "{", `{"x":1,`, 1), unread},
		"done with a field missing": {strings.Replace(run(deploy.RunDone), `,"was_running":false`, "", 1), unread}, "done of another version": {strings.Replace(run(deploy.RunDone), `"version":1`, `"version":2`, 1), unread},
		"done behind a link": {run(deploy.RunDone), unread},
	} {
		t.Run(what, func(t *testing.T) {
			w := allowed(t)
			w.write(run41, c.text)
			os.Chmod(w.s.at(run41), 0o600)
			if what == "done behind a link" {
				if err := errors.Join(os.Rename(w.s.at(run41), w.s.at(run41)+".other"), os.Symlink("run.json.other", w.s.at(run41))); err != nil {
					t.Fatal(err)
				}
			}
			before := w.tree()
			for command, try := range map[string]func() (string, error){
				"allow":  func() (string, error) { return w.allow("yes", more) },
				"remove": func() (string, error) { return w.remove("yes") },
			} {
				_, err := try()
				if err == nil || !strings.Contains(err.Error(), c.want) || !strings.Contains(err.Error(), "deploy") {
					t.Errorf("%s: %v, want %q", command, err, c.want)
				}
				if w.tree() != before {
					t.Fatal(command, "changed something")
				}
			}
		})
	}
	t.Run("done", func(t *testing.T) {
		w := allowed(t)
		w.write(run41, run(deploy.RunDone))
		os.Chmod(w.s.at(run41), 0o600)
		if out, err := w.allow("yes", more); err != nil {
			t.Fatalf("%v\n%s", err, out)
		}
		if out, err := w.remove("yes"); err != nil {
			t.Fatalf("%v\n%s", err, out)
		}
	})
}

func TestAnotherGroupOfTheServiceIsAChangeOfTheServer(t *testing.T) {
	w := allowed(t)
	if r := w.checked(); len(r["changed"]) != 0 {
		t.Fatal("changed before anything did:", r["changed"])
	}
	w.units[odoo]["Group"], w.groups["web"], w.groups["5000"] = "web", "5000", "5000"
	if r := w.checked(); !slices.Contains(r["changed"], "group") {
		t.Errorf("changed: %v", r["changed"])
	}
	// An order meets no key.
	l := w.list()
	e, err := w.s.openEnvironment(l)
	if err != nil {
		t.Fatal(err)
	}
	now := l
	if _, err := w.s.judge(context.Background(), &now); err != nil {
		t.Fatal(err)
	}
	if f, err := w.s.orderFacts(context.Background(), l, now, e.State); err == nil || !strings.Contains(err.Error(), "group") || f.Keys != "" {
		t.Errorf("an order: %v %+v", err, f)
	}
	w.mustAllow(argsOf())
	if got := w.owned[env41][1]; got != "5000" {
		t.Errorf("the folder has the group %s", got)
	}
	if r := w.checked(); len(r["changed"]) != 0 {
		t.Error("changed after setting up again:", r["changed"])
	}
	l = w.list()
	now = l
	if _, err := w.s.judge(context.Background(), &now); err != nil {
		t.Fatal(err)
	}
	if _, err := w.s.orderFacts(context.Background(), l, now, e.State); err != nil {
		t.Error("an order after setting up again:", err)
	}
}

func TestReleasesThatNoDeployOfThisAgentMadeRefuseTheSetup(t *testing.T) {
	w := newWorld(t)
	w.hasRelease("earlier")
	before := w.tree()
	out, err := w.allow("yes", argsOf())
	if err == nil || !strings.Contains(err.Error(), env41) || !strings.Contains(err.Error(), "holds releases that no deploy of this agent made. Take its folders out of addons_path in "+odooConf+" if they stand there, restart "+odoo+", then move the folder away, and run this command again.") {
		t.Errorf("%v\n%s", err, out)
	}
	if w.tree() != before {
		t.Error("something changed")
	}
	for path, owner := range w.owned {
		if strings.HasPrefix(path, env41) {
			t.Errorf("%s was given to %v", path, owner)
		}
	}
	// An empty folder is nobody's.
	w = newWorld(t)
	if err := os.MkdirAll(w.s.at(env41+"/releases"), 0o755); err != nil {
		t.Fatal(err)
	}
	w.mustAllow(argsOf())
	// And with the state of this agent, the releases are its own.
	w.hasRelease("r1")
	w.mustAllow(argsOf("--submodule", "git@git.example.com:a/b"))
}

func TestAnOdooConfThatHidesOdoosLogRefusesTheSetup(t *testing.T) {
	setUp := func(t *testing.T, lines string) (*world, string, error) {
		w := newWorld(t)
		w.write(odooConf, w.read(odooConf)+lines)
		out, err := w.allow("yes", argsOf())
		return w, out, err
	}
	end := "restart " + odoo + ", and set the environment up again"
	refused := func(t *testing.T, lines string, says ...string) {
		t.Helper()
		w, out, err := setUp(t, lines)
		if err == nil {
			t.Errorf("%q: not refused", lines)
			return
		}
		for _, want := range append(says, odooConf, end) {
			if !strings.Contains(err.Error(), want) {
				t.Errorf("%q: %v, want %q\n%s", lines, err, want, out)
			}
		}
		if _, err := os.Lstat(w.s.at(unit41)); err == nil {
			t.Errorf("%q: the unit is there", lines)
		}
	}
	// Odoo 17 and 18 read every value but "False", "false" and none at all as true, also "0" and "off".
	for _, value := range []string{"True", "true", "TRUE", "1", "yes", "on", "0", "no", "off", "FALSE"} {
		refused(t, "syslog = "+value+"\n", "odoo.conf has syslog = "+value+", so SHISO cannot read Odoo's log when it checks a release. Take the line out of ")
	}
	// Odoo 20: a file of its own says where the log goes.
	refused(t, "log_config = /etc/odoo/log.json\n", "odoo.conf has log_config = /etc/odoo/log.json, so SHISO cannot read Odoo's log when it checks a release. Take the line out of ")
	refused(t, "Syslog=True\n", "syslog = True")
	// The value, and the entry that the text names.
	for value, entry := range map[string]string{
		"odoo.modules:WARNING":                        "odoo.modules:WARNING",
		"odoo.modules:WARN":                           "odoo.modules:WARN",
		"odoo.modules:ERROR":                          "odoo.modules:ERROR",
		"odoo.modules:CRITICAL":                       "odoo.modules:CRITICAL",
		"odoo.modules:FATAL":                          "odoo.modules:FATAL",
		"odoo:ERROR":                                  "odoo:ERROR",
		":INFO,werkzeug:CRITICAL,odoo:WARNING":        "odoo:WARNING",
		":INFO, odoo.modules:ERROR ,odoo:INFO":        "odoo.modules:ERROR",
		"odoo.modules:INFO,odoo.modules:ERROR":        "odoo.modules:ERROR", // the later one counts
		"odoo.modules.loading:ERROR,odoo:INFO":        "odoo.modules.loading:ERROR",
		"odoo:INFO,odoo.modules:ERROR,:INFO":          "odoo.modules:ERROR",
		"odoo.modules:ERROR,odoo.modules.module:INFO": "odoo.modules:ERROR",
	} {
		refused(t, "log_handler = "+value+"\n", "quiets odoo.modules in log_handler", entry)
	}
	for _, fine := range []string{
		"", "syslog = False\n", "syslog = false\n", "syslog =\n", "log_config =\n", "log_config = False\n", "log_handler = :INFO\n",
		// the check's own `:INFO` comes after ":ERROR"
		"log_handler = :ERROR\n", "log_handler = odoo.modules:INFO\n", "log_handler = odoo.modules:DEBUG\n",
		"log_handler = odoo:ERROR,odoo.modules.loading:INFO\n", "log_handler = odoo.modules.loading:INFO,odoo:ERROR\n",
		"log_handler = odoo.modules:ERROR,odoo.modules:INFO\n", "log_handler = odoo.mod:ERROR\n", "log_handler = odoo.http:WARNING,werkzeug:CRITICAL\n",
		"log_handler = odoo.modules:LOUD\n", // Odoo takes a level that it does not know for INFO
	} {
		if _, out, err := setUp(t, fine); err != nil {
			t.Errorf("%q: %v\n%s", fine, err, out)
		}
	}
	// Only odoo.conf counts: the check starts Odoo with a command of its own.
	w := newWorld(t)
	w.service(odoo, "odoo", "/usr/bin/python3 /opt/odoo/odoo-bin -c /etc/odoo/odoo.conf --syslog --log-handler=odoo:ERROR")
	w.mustAllow(argsOf())
}

func TestTheInstallerStopsARunningPlaceJobWhenItSetsTheOldPlatformAside(t *testing.T) {
	raw, err := os.ReadFile("../../../platform/fleet/agents/scripts/install.sh")
	if err != nil {
		t.Fatal(err)
	}
	for line := range strings.Lines(string(raw)) {
		if strings.HasPrefix(strings.TrimSpace(line), "systemctl stop 'shiso-job-fetch-*'") {
			if !strings.Contains(line, " 'shiso-job-place-*' ") {
				t.Errorf("not stopped: %s", line)
			}
			return
		}
	}
	t.Error("the line that stops the jobs is not there")
}

// After the step into the server's view, which counts for one thread, nothing may start a goroutine: it would look in
// the unit's view without an error.
func TestNothingStartsAGoroutineAfterTheStepIntoTheServersView(t *testing.T) {
	f, err := parser.ParseFile(token.NewFileSet(), "placeunit.go", nil, 0)
	if err != nil {
		t.Fatal(err)
	}
	found := 0
	for _, d := range f.Decls {
		fn, ok := d.(*ast.FuncDecl)
		if ok && fn.Name.Name == "closeFolder" {
			startsNothing(t, fn.Body)
		}
		if !ok || fn.Name.Name != "RunPlace" {
			continue
		}
		ast.Inspect(fn.Body, func(n ast.Node) bool {
			step, ok := n.(*ast.IfStmt)
			if !ok {
				return true
			}
			for i, s := range step.Body.List {
				if first, ok := s.(*ast.IfStmt); ok && first.Init != nil && calls(first.Init, "serversView") {
					found++
					for _, after := range step.Body.List[i+1:] {
						startsNothing(t, after)
					}
				}
			}
			return true
		})
	}
	if found != 1 {
		t.Fatal("the step into the server's view is not where this test looks for it:", found)
	}
}

// startsNothing: no goroutine and no program, which needs goroutines.
func startsNothing(t *testing.T, in ast.Node) {
	t.Helper()
	ast.Inspect(in, func(n ast.Node) bool {
		if _, is := n.(*ast.GoStmt); is {
			t.Error("a go statement after serversView")
		}
		return true
	})
	for _, name := range []string{"Notify", "NotifyContext", "WithCancel", "WithTimeout", "WithDeadline", "AfterFunc", "within", "Command", "CommandContext", "run", "units", "systemctl", "serviceGroup"} {
		if calls(in, name) {
			t.Error(name, "after serversView")
		}
	}
}

func calls(in ast.Node, name string) (found bool) {
	ast.Inspect(in, func(n ast.Node) bool {
		if c, ok := n.(*ast.CallExpr); ok {
			switch f := c.Fun.(type) {
			case *ast.Ident:
				found = found || f.Name == name
			case *ast.SelectorExpr:
				found = found || f.Sel.Name == name
			}
		}
		return true
	})
	return found
}
