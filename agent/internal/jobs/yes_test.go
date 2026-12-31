package jobs

// The administrator's yes for the whole server: what counts as one, that no order counts without it, and that taking
// it back works whatever else is broken.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const helperToml = "/etc/shiso-agent/helper.toml"

func yesFor(keys ...string) yes {
	return yes{Version: 1, Keys: keys, Since: "2027-01-03T10:00:00Z", Backups: "/var/backups/shiso", Postgres: "postgres", LowestNumber: 5}
}

func (w *world) allowServer(answer string, args ...string) (string, error) {
	var out bytes.Buffer
	err := w.s.allowServer(context.Background(), args, strings.NewReader(answer), &out)
	return out.String(), err
}

func (w *world) removeServer(answer string) (string, error) {
	var out bytes.Buffer
	err := w.s.removeServer(context.Background(), strings.NewReader(answer), &out)
	return out.String(), err
}

// signed is one order of the shared vectors, the public key that checks it, and the time it is for.
func signed(t *testing.T) (text, signature, key string, order statement.Statement, now time.Time) {
	t.Helper()
	raw, err := os.ReadFile("../../../docs/protocol/vectors/statements.json")
	if err != nil {
		t.Fatal(err)
	}
	var file struct {
		Keys map[string]struct {
			Public string `json:"public_key_base64"`
		}
		Cases []struct {
			ID, Text, Signature string
			Now                 time.Time
		}
	}
	if err := json.Unmarshal(raw, &file); err != nil {
		t.Fatal(err)
	}
	for _, c := range file.Cases {
		if c.ID == "production-with-code" {
			if err := json.Unmarshal([]byte(c.Text), &order); err != nil {
				t.Fatal(err)
			}
			return c.Text, c.Signature, file.Keys["shiso"].Public, order, c.Now
		}
	}
	t.Fatal("no such vector")
	return
}

// verdict is what this server says to that order: the code of its refusal, "" when it counts.
func (w *world) verdict(l List) string {
	w.t.Helper()
	text, signature, _, order, now := signed(w.t)
	state := deploy.NoState()
	facts, err := w.s.orderFacts(context.Background(), l, l, state)
	if err != nil && facts.Keys != "" {
		w.t.Errorf("a key without a yes: %+v", facts)
	}
	facts.AgentID, facts.MachineID, facts.Separate = order.AgentID, order.MachineID, true
	facts.Databases = order.Deploy.Databases
	facts.Current = &statement.Current{Name: *order.Deploy.Release.Replaces, Packages: order.Deploy.Packages}
	_, err = statement.Verify([]byte(text), signature, facts, now)
	if err == nil {
		return ""
	}
	return release.CodeOf(err)
}

func TestWithoutAValidYesNoOrderCounts(t *testing.T) {
	_, _, key, _, _ := signed(t)
	good := yesFor(key).text()
	change := func(old, new string) func(*world, string) {
		if !strings.Contains(good, old) {
			t.Fatalf("%s is not in %s", old, good)
		}
		return func(w *world, _ string) { w.write(yesPath, strings.Replace(good, old, new, 1)) }
	}
	for name, spoil := range map[string]func(w *world, path string){
		"missing":               func(w *world, path string) { os.Remove(path) },
		"another owner":         func(w *world, path string) { w.s.uid++ },
		"a group can write":     func(w *world, path string) { os.Chmod(path, 0o664) },
		"others can write":      func(w *world, path string) { os.Chmod(path, 0o666) },
		"a link":                func(w *world, path string) { os.Rename(path, path+".x"); os.Symlink(path+".x", path) },
		"a link to nothing":     func(w *world, path string) { os.Remove(path); os.Symlink("/nowhere", path) },
		"a hard link":           func(w *world, path string) { os.Link(path, path+".y") },
		"a folder":              func(w *world, path string) { os.Remove(path); os.MkdirAll(path+"/x", 0o755) },
		"its folder is open":    func(w *world, path string) { os.Chmod(filepath.Dir(path), 0o777) },
		"empty":                 func(w *world, path string) { w.write(yesPath, "") },
		"not JSON":              func(w *world, path string) { w.write(yesPath, "yes") },
		"an unknown field":      change(`{"version"`, `{"x":1,"version"`),
		"a field is missing":    change(`"postgres_user":"postgres",`, ""),
		"a field twice":         change(`{"version"`, `{"version":1,"version"`),
		"a later text":          change(`"version":1`, `"version":2`),
		"no key":                change(`["`+key+`"]`, "[]"),
		"null for the keys":     change(`["`+key+`"]`, "null"),
		"three keys":            change(`["`+key+`"]`, `["`+key+`","`+signerA+`","`+signerB+`"]`),
		"a key that is none":    change(key, "AAAA"),
		"no date":               change("2027-01-03T10:00:00Z", "yesterday"),
		"no lowest number":      change(`"lowest_number":5`, `"lowest_number":0`),
		"a folder of SHISO's":   change("/var/backups/shiso", "/opt/shiso/envs"),
		"a folder with a dot":   change("/var/backups/shiso", "/var/backups/../x"),
		"a user with an option": change(`"postgres_user":"postgres"`, `"postgres_user":"-x"`),
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			w.mustAllow(argsOf())
			l := w.list()
			w.write(yesPath, good)
			if got := w.verdict(l); got != "" {
				t.Fatalf("with the yes the order is refused: %s", got)
			}
			spoil(w, w.s.at(yesPath))
			if got := w.verdict(l); got != "no_key" {
				t.Errorf("the order: %q, want no_key", got)
			}
			if out, err := w.allow("yes", argsOf("--submodule", "git@git.example.com:a/b")); err == nil || strings.Contains(out, "Type yes") {
				t.Errorf("job allow deploy goes on: %v", err)
			}
			w.removeServer("yes\n")
			if _, err := os.Lstat(w.s.at(yesPath)); !os.IsNotExist(err) {
				t.Errorf("job remove server left it: %v", err)
			}
			if text := w.read(helperToml); strings.Contains(text, "shiso-job-") {
				t.Errorf("the helper still starts a job: %s", text)
			}
		})
	}
}

// The old key opens nothing after a new one was put here, also for an environment that was never set up.
func TestANewKeyEndsTheOldOneForTheWholeServer(t *testing.T) {
	_, _, key, order, _ := signed(t)
	w := newWorld(t)
	w.mustAllow(argsOf())
	l := w.list()
	never := l
	never.Environment, never.Name = 77, "never"
	os.Remove(w.s.at(yesPath))
	w.s.now = func() time.Time { return time.UnixMilli(order.Number - 1) }
	if out, err := w.allowServer("yes\n", "--approval-key", key); err != nil {
		t.Fatal(err, out)
	}
	if got := w.verdict(l); got != "" {
		t.Fatalf("before: %s", got)
	}
	out, err := w.allowServer("yes\n", "--approval-key", signerA)
	if err != nil || !strings.Contains(out, "- "+key) || !strings.Contains(out, "+ "+signerA) {
		t.Errorf("%v\n%s", err, out)
	}
	for _, l := range []List{l, never} {
		if got := w.verdict(l); got != "bad_signature" {
			t.Errorf("environment %d: %q", l.Environment, got)
		}
	}
}

// A number counts from the lowest one of the server on, also for an environment whose own last number is lower.
func TestTheLowestNumberOfTheServer(t *testing.T) {
	_, _, key, order, _ := signed(t)
	w := newWorld(t)
	w.mustAllow(argsOf())
	for lowest, want := range map[int64]string{order.Number - 1: "", order.Number: "old_number", order.Number + 1: "old_number"} {
		y := yesFor(key)
		y.LowestNumber = lowest
		w.write(yesPath, y.text())
		if got := w.verdict(w.list()); got != want {
			t.Errorf("%d: %q, want %q", lowest, got, want)
		}
	}
	const now = 1_800_000_000_000
	lowest := func(want int64, what string, args ...string) {
		t.Helper()
		if out, err := w.allowServer("yes\n", args...); err != nil {
			t.Fatal(what, err, out)
		}
		if y, err := w.s.readYes(); err != nil || y.LowestNumber != want {
			t.Errorf("%s: %d, want %d (%v)", what, y.LowestNumber, want, err)
		}
	}
	w.write(yesPath, yesFor(signerA).text())
	lowest(5, "a second key beside it", "--approval-key", signerB, "--approval-key", signerA)
	lowest(now, "a key goes", "--approval-key", signerB)
	w.write(yesPath, yesFor(signerA).text())
	lowest(now, "another key", "--approval-key", signerB)
	os.Remove(w.s.at(yesPath))
	lowest(now, "the first yes", "--approval-key", signerB)
}

func TestAllowServer(t *testing.T) {
	w := newWorld(t)
	w.write("/etc/shiso-agent/agent.toml", "platform_url = \"https://shiso.example.com\"\n")
	os.Remove(w.s.at(yesPath))
	before := w.tree()
	for _, answer := range []string{"", "\n", "y\n", "YES\n", "no\n", "yes please\n"} {
		if _, err := w.allowServer(answer, "--approval-key", signerA); err == nil || w.tree() != before {
			t.Errorf("%q: %v", answer, err)
		}
	}
	for name, args := range map[string][]string{
		"no key": {}, "three keys": {"--approval-key", signerA, "--approval-key", signerB, "--approval-key", hostKey},
		"a bad key": {"--approval-key", "AAAA"}, "the zero key": {"--approval-key", strings.Repeat("A", 43) + "="},
		"more": {"--approval-key", signerA, "x"}, "an unknown option": {"--approval-key", signerA, "--yes"},
		"a folder of SHISO's":       {"--approval-key", signerA, "--backup-folder", "/var/lib/shiso-deploy/41"},
		"a folder with a link":      {"--approval-key", signerA, "--backup-folder", "/etc/linked/x"},
		"a folder that is not full": {"--approval-key", signerA, "--backup-folder", "backups"},
		"a user that is not there":  {"--approval-key", signerA, "--postgres-user", "nobody-here"},
	} {
		w := newWorld(t)
		os.Remove(w.s.at(yesPath))
		os.Symlink("/tmp", w.s.at("/etc/linked"))
		if out, err := w.allowServer("yes\n", args...); err == nil || strings.Contains(out, "Type yes") || w.read(yesPath) != "" {
			t.Errorf("%s: %v\n%s", name, err, out)
		}
	}
	out, err := w.allowServer("yes\n", "--approval-key", signerA)
	if err != nil {
		t.Fatal(err, out)
	}
	if info, err := os.Lstat(w.s.at(yesPath)); err != nil || info.Mode().Perm() != 0o644 {
		t.Errorf("%v %v", info, err)
	}
	want := yes{Version: 1, Keys: []string{signerA}, Since: "2027-01-15T08:00:00Z", Backups: "/var/backups/shiso", Postgres: "postgres", LowestNumber: 1_800_000_000_000}
	if y, err := w.s.readYes(); err != nil || y.text() != want.text() {
		t.Errorf("%v %+v", err, y)
	}
	if out, err := w.allowServer("", "--approval-key", signerA); err != nil || strings.Contains(out, "Type yes") {
		t.Errorf("again: %v\n%s", err, out)
	}
	// What was chosen once stays when only the key changes.
	if out, err := w.allowServer("yes\n", "--approval-key", signerA, "--backup-folder", "/srv/backups"); err != nil || !strings.Contains(out, "/srv/backups") {
		t.Errorf("%v\n%s", err, out)
	}
	if _, err := w.allowServer("yes\n", "--approval-key", signerB); err != nil {
		t.Error(err)
	}
	if y, _ := w.s.readYes(); y.Backups != "/srv/backups" || y.Since != want.Since || !slices.Equal(y.Keys, []string{signerB}) {
		t.Errorf("%+v", y)
	}
	// A file that nobody here wrote is not made valid by a new yes.
	w.write(yesPath, "{}")
	if out, err := w.allowServer("yes\n", "--approval-key", signerA); err == nil || !strings.Contains(err.Error(), "job remove server") || strings.Contains(out, "Type yes") {
		t.Errorf("%v\n%s", err, out)
	}
}

// The administrator reads what he gives away, and what this server does not find out.
func TestTheTextOfTheYesSaysWhatItGivesAway(t *testing.T) {
	w := newWorld(t)
	w.write("/etc/shiso-agent/agent.toml", "platform_url = \"https://shiso.example.com\"\n")
	os.Remove(w.s.at(yesPath))
	out, _ := w.allowServer("no\n", "--approval-key", signerA)
	text := strings.Join(strings.Fields(out), " ")
	for _, says := range []string{
		"https://shiso.example.com", "every Odoo on this server, also for one that is added later", "deploy code",
		"/var/backups/shiso", "send these backups to the storage that is set in SHISO", "restore them",
		"start, stop and restart it, and read its log, which can hold customers' data",
		"web proxy (Nginx, Caddy, Traefik) and its PostgreSQL",
		"Whoever takes over SHISO can do all of this too", "run his own code in every Odoo of this server",
		"It cannot find out whether root runs something that Odoo's user can change",
		"Whoever takes over the program shiso-agent on this server needs neither SHISO nor a code to stop",
		"what you allowed here before with another command, or wrote into /etc/shiso-agent/helper.toml yourself",
		signerA, "sudo shiso-agent job remove server",
	} {
		if !strings.Contains(text, says) {
			t.Errorf("it does not say %q:\n%s", says, out)
		}
	}
	for _, line := range strings.Split(out, "\n") {
		if len(line) > 120 {
			t.Errorf("too long for a terminal: %s", line)
		}
	}
	os.Remove(w.s.at("/etc/shiso-agent/agent.toml"))
	if out, _ := w.allowServer("no\n", "--approval-key", signerA); !strings.Contains(out, "agent.toml") {
		t.Errorf("it does not say that nobody knows whom this is for:\n%s", out)
	}
}

func TestJobListBeginsWithTheYes(t *testing.T) {
	was := here
	defer func() { here = was }()
	w := newWorld(t)
	here = w.s
	first := func() string {
		var out bytes.Buffer
		list(&out)
		line, _, _ := strings.Cut(out.String(), "\n")
		return line
	}
	w.write(yesPath, yesFor(signerA).text())
	if line := first(); !strings.Contains(line, "2027-01-03") || !strings.Contains(line, signerA) {
		t.Error(line)
	}
	w.write(yesPath, "{}")
	if line := first(); !strings.Contains(line, "no order") || strings.Contains(line, signerA) {
		t.Error(line)
	}
	os.Remove(w.s.at(yesPath))
	if line := first(); !strings.Contains(line, "nobody allowed it") {
		t.Error(line)
	}
}

const (
	backupFile = "/etc/systemd/system/shiso-job-backup-acme.service"
	testFile   = "/etc/systemd/system/shiso-job-restoretest-acme.service"
)

// full is a server with one job of each kind, and a line that the administrator wrote by hand.
func full(t *testing.T) *world {
	w := newWorld(t)
	w.write(helperToml, "agent_user = \"shiso-agent\"\nallow_units = [\"odoo-17.service\"]\n")
	w.write("/etc/systemd/system/"+helperUnit, "[Service]\n")
	w.mustAllow(argsOf())
	w.write(backupFile, "[Unit]\nDescription=SHISO backup of odoo-17.service: acme\n[Service]\nBindPaths=/srv/backups/acme:/run/shiso-job/folder\n")
	w.write(testFile, "[Unit]\nDescription=SHISO restore test of odoo-17.service: environment 41\n[Service]\nUser=shiso-test-41\n")
	w.write("/srv/backups/acme/one.dump", "a backup")
	w.write("/var/lib/shiso-restoretest/41/files/x", "x")
	text := w.read(helperToml)
	for _, unit := range []string{backupFile, testFile, "/shiso-job-backup-without-a-file.service"} {
		var err error
		if text, err = helper.EditUnits(text, filepath.Base(unit), true); err != nil {
			t.Fatal(err)
		}
		if name := filepath.Base(unit); !strings.Contains(name, "without") {
			w.units[name] = map[string]string{"Id": name, "LoadState": "loaded", "ActiveState": "inactive", "MainPID": "0"}
		}
	}
	w.write(helperToml, text)
	w.calls = nil
	return w
}

// Everything that can be broken when the administrator takes the yes back: he is not asked to repair it first.
func TestRemoveServer(t *testing.T) {
	for name, spoil := range map[string]func(*world){
		"nothing is broken":              func(*world) {},
		"the list is broken":             func(w *world) { w.write(list41, "{}") },
		"the list is gone":               func(w *world) { os.Remove(w.s.at(list41)) },
		"the helper does not start":      func(w *world) { w.broken = true },
		"its configuration is broken":    func(w *world) { w.write(helperToml, w.read(helperToml)+"nonsense\n") },
		"its configuration is gone":      func(w *world) { os.Remove(w.s.at(helperToml)) },
		"the yes is a folder":            func(w *world) { os.Remove(w.s.at(yesPath)); w.write(yesPath+"/x", "x") },
		"the yes is a link to somewhere": func(w *world) { os.Remove(w.s.at(yesPath)); os.Symlink("/etc/passwd", w.s.at(yesPath)) },
		"a backup runs":                  func(w *world) { w.units[filepath.Base(backupFile)]["ActiveState"] = "active" },
		"a job of an unknown kind":       func(w *world) { w.write("/etc/systemd/system/shiso-job-copy-x.service", "[Service]\n") },
	} {
		t.Run(name, func(t *testing.T) {
			w := full(t)
			w.deployed()
			spoil(w)
			before := w.tree()
			if _, err := w.removeServer("no\n"); err == nil || w.tree() != before {
				t.Errorf("no: %v", err)
			}
			out, err := w.removeServer("yes\n")
			if left := strings.Contains(out, "STAYED"); left != (err != nil) {
				t.Errorf("%v\n%s", err, out)
			}
			if _, err := os.Lstat(w.s.at(yesPath)); !os.IsNotExist(err) {
				t.Error("the yes is still there")
			}
			if files, _ := filepath.Glob(w.s.at("/etc/systemd/system/shiso-job-*")); len(files) > 0 {
				t.Errorf("still there: %v\n%s", files, out)
			}
			off := slices.Contains(w.calls, "systemctl disable --now "+helperUnit)
			if text := w.read(helperToml); strings.Contains(text, "shiso-job-") && !off {
				t.Errorf("the helper runs, with %s", text)
			} else if !strings.Contains(text, odoo) && text != "" {
				t.Errorf("the line that was written by hand is gone: %s", text)
			}
			if off != strings.Contains(name, "configuration") {
				t.Errorf("the helper is switched off: %v", off)
			}
			for _, stays := range []string{"/srv/backups/acme/one.dump", "/opt/shiso/envs/41", dropIn17, "/etc/odoo/odoo.conf", state41} {
				if _, err := os.Lstat(w.s.at(stays)); err != nil {
					t.Errorf("%s is gone", stays)
				}
			}
			if !strings.Contains(w.read(dropIn17), "PYTHONPATH="+ourPath) {
				t.Error("Odoo does not find its packages at its next start")
			}
			for _, call := range w.calls {
				if f := strings.Fields(call); f[0] == "systemctl" && slices.Contains([]string{"restart", "stop", "start", "kill"}, f[1]) && !strings.HasPrefix(f[len(f)-1], "shiso-") {
					t.Errorf("%s", call)
				}
			}
			if out, err := w.removeServer("yes\n"); err != nil && name != "the helper does not start" && !strings.Contains(name, "configuration") {
				t.Errorf("run again: %v\n%s", err, out)
			}
		})
	}
}

// A job that runs is stopped, after nothing can start it again.
func TestRemoveServerStopsWhatRuns(t *testing.T) {
	w := full(t)
	if out, err := w.removeServer("yes\n"); err != nil {
		t.Fatal(err, out)
	}
	unlisted := slices.Index(w.calls, "systemctl restart "+helperUnit)
	for _, unit := range []string{filepath.Base(backupFile), filepath.Base(testFile), filepath.Base(unit41), "shiso-job-backup-without-a-file.service"} {
		if stopped := slices.Index(w.calls, "systemctl stop -- "+unit); stopped < unlisted || unlisted < 0 {
			t.Errorf("%s: stopped at %d, taken off the list at %d", unit, stopped, unlisted)
		}
	}
	if text := w.read(helperToml); strings.Contains(text, "shiso-job-") || !strings.Contains(text, odoo) {
		t.Error(text)
	}
}

// A start that was asked for before the lists changed cancels a stop: it is asked for again, and not without end.
func TestRemoveServerStopsAgainWhatAStartCancelled(t *testing.T) {
	for _, c := range []struct {
		cancelled int
		works     bool
	}{{2, true}, {1000, false}} {
		w := full(t)
		run, left := w.s.run, c.cancelled
		w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
			out, err := run(ctx, uid, name, args...)
			if name == "systemctl" && args[0] == "stop" && args[len(args)-1] == filepath.Base(unit41) && left > 0 {
				left--
				return "", errors.New("Job for " + filepath.Base(unit41) + " canceled.")
			}
			return out, err
		}
		if out, err := w.removeServer("yes\n"); (err == nil) != c.works {
			t.Errorf("cancelled %d times: %v\n%s", c.cancelled, err, out)
		}
	}
}

// What ran before runs again first. When that fails, nothing that a repair needs goes.
func TestRemoveServerWithAnUnfinishedDeploy(t *testing.T) {
	unfinished := `{"change":{"new":` + recordOf("r2") + `,"phase":"link"},"current":null,"last_number":7,"version":1}` + "\n"
	for _, repairs := range []bool{true, false} {
		w := full(t)
		w.repairs = repairs
		os.WriteFile(w.s.at(state41), []byte(unfinished), 0o600)
		out, err := w.removeServer("yes\n")
		if !slices.Contains(w.calls, "systemctl start --wait -- "+filepath.Base(unit41)) {
			t.Error("the job that repairs was not started, or nobody waited for it")
		}
		if _, err := os.Lstat(w.s.at(yesPath)); !os.IsNotExist(err) || strings.Contains(w.read(helperToml), "shiso-job-") {
			t.Error("SHISO can still work here")
		}
		kept := w.read(unit41) != "" && w.read(list41) != "" && strings.Contains(w.read(state41), `"phase"`)
		if repairs && (err != nil || kept || w.read(unit41) != "") {
			t.Errorf("repaired: %v\n%s", err, out)
		}
		if !repairs && (err == nil || !kept || !strings.Contains(out, "systemctl start "+filepath.Base(unit41))) {
			t.Errorf("not repaired: %v, kept %v\n%s", err, kept, out)
		}
		if w.read(backupFile) != "" {
			t.Error("the other jobs wait for it")
		}
	}
}

// The yes is taken back in another terminal while a command waits for its answer: the late one writes nothing.
func TestALateYesWritesNothing(t *testing.T) {
	more := argsOf("--submodule", "git@git.example.com:a/b")
	ctx := context.Background()
	for name, command := range map[string]func(s server, in *during, out *bytes.Buffer) error{
		"allow server": func(s server, in *during, out *bytes.Buffer) error {
			return s.allowServer(ctx, []string{"--approval-key", signerB}, in, out)
		},
		"allow deploy": func(s server, in *during, out *bytes.Buffer) error {
			return s.allowDeploy(ctx, more, "shiso-agent", in, out)
		},
		"remove deploy": func(s server, in *during, out *bytes.Buffer) error {
			return s.removeDeploy(ctx, []string{"--name", "acme-prod"}, in, out)
		},
		"remove backup": func(s server, in *during, out *bytes.Buffer) error {
			return s.removeBackup(ctx, backupUnit{Name: "acme"}, in, out)
		},
		"remove restoretest": func(s server, in *during, out *bytes.Buffer) error {
			return s.removeRestoreTest(ctx, restoreUnit{Name: "acme"}, in, out)
		},
		"any other": func(s server, in *during, out *bytes.Buffer) error { _, err := s.agreed(s.see(), in, out); return err },
	} {
		for _, had := range []bool{true, false} { // backups need no yes, so there may have been none
			if !had && strings.Contains(name, "deploy") {
				continue
			}
			w := full(t)
			if !had {
				os.Remove(w.s.at(yesPath))
			}
			var after string
			var out bytes.Buffer
			err := command(w.s, &during{func() {
				if said, err := w.removeServer("yes\n"); err != nil {
					t.Fatal(name, err, said)
				}
				after = w.tree()
			}, strings.NewReader("yes\n")}, &out)
			if err == nil || !strings.Contains(err.Error(), "changed while you were asked") || w.tree() != after {
				t.Errorf("%s, with a yes before %v: %v", name, had, err)
			}
		}
	}
}

// The same for the job's own list, which another terminal can have changed.
func TestAListThatChangedMeanwhile(t *testing.T) {
	w := newWorld(t)
	w.mustAllow(argsOf())
	other := func() { w.mustAllow(argsOf("--submodule", "git@git.example.com:other/one")) }
	err := w.s.allowDeploy(context.Background(), argsOf("--submodule", "git@git.example.com:a/b"), "shiso-agent", &during{other, strings.NewReader("yes\n")}, &bytes.Buffer{})
	if err == nil || !strings.Contains(err.Error(), "changed while you were asked") || !strings.Contains(w.read(list41), "other/one") {
		t.Errorf("%v %s", err, w.read(list41))
	}
}

// Every command that asks goes through the one function that takes the lock and looks again.
func TestNoCommandAsksWithoutTheLock(t *testing.T) {
	files, _ := filepath.Glob("*.go")
	asks := 0
	for _, f := range files {
		raw, _ := os.ReadFile(f)
		if strings.HasSuffix(f, "_test.go") {
			continue
		}
		if strings.Contains(string(raw), "confirmed(in, out)") && f != "yes.go" {
			t.Errorf("%s asks by itself", f)
		}
		asks += strings.Count(string(raw), ".agreed(")
	}
	if asks != 15 { // allow and remove of three kinds of jobs and of databases, another address of one, the unit of a deploy job that is gone, allow server, the ticks, remove fetch, remove place and remove of the transfer job
		t.Errorf("%d commands ask", asks)
	}
}

func TestTheLockOfTheServer(t *testing.T) {
	w := full(t)
	held, err := w.s.lockServer()
	if err != nil {
		t.Fatal(err)
	}
	if info, err := os.Lstat(w.s.at("/run/shiso-jobs.lock")); err != nil || info.Mode().Perm() != 0o600 { // a reader could hold it
		t.Errorf("%v %v", info, err)
	}
	before := w.tree()
	if _, err := w.allow("yes", argsOf("--submodule", "git@git.example.com:a/b")); err == nil || w.tree() != before {
		t.Errorf("beside another command: %v", err)
	}
	if _, err := w.removeServer("yes\n"); err == nil || w.read(yesPath) != "" {
		t.Errorf("the yes does not go at once: %v", err)
	}
	held.Close()
	if out, err := w.removeServer("yes\n"); err != nil {
		t.Errorf("%v\n%s", err, out)
	}
}

// The removal gives up while another command has the lock, on a server that never had a yes: a question that was open
// meanwhile is refused all the same.
func TestALateYesAfterARemovalThatDidNotGetTheLock(t *testing.T) {
	w := full(t)
	os.Remove(w.s.at(yesPath))
	err := w.s.allowServer(context.Background(), []string{"--approval-key", signerB}, &during{func() {
		held, err := w.s.lockServer()
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.removeServer("yes\n"); err == nil {
			t.Error("it worked beside another command")
		}
		held.Close()
	}, strings.NewReader("yes\n")}, &bytes.Buffer{})
	if err == nil || !strings.Contains(err.Error(), "changed while you were asked") || w.read(yesPath) != "" {
		t.Errorf("%v %s", err, w.read(yesPath))
	}
}
