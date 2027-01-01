package jobs

// What the deploy job does when it is started: `job run deploy`, against the server of deploy_test.go.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	requests  = "/var/lib/shiso-jobs/shiso-job-deploy-acme-prod"
	requestID = "0123456789abcdef0123456789abcdef"
	checkText = `{"id":"` + requestID + `","request":"check","version":1}`
)

func (w *world) ask(text string) { w.write(requests+"/"+deploy.RequestFile, text) }

func (w *world) start() (code int, lines []string) {
	var out bytes.Buffer
	code = w.s.runDeploy([]string{"--name", "acme-prod"}, &out)
	return code, strings.Split(strings.TrimSuffix(out.String(), "\n"), "\n")
}

// checked asks for a check and reads the answer as the agent does.
func (w *world) checked() deploy.Result {
	w.t.Helper()
	w.ask(checkText)
	_, lines := w.start()
	if strings.Contains(strings.Join(lines, "\n"), "planted-secret") {
		w.t.Errorf("a password in the answer: %q", lines)
	}
	g := deploy.Gather{ID: requestID}
	for _, l := range lines {
		if ended, err := g.Add(l); err != nil {
			w.t.Fatalf("%v: %q", err, lines)
		} else if ended {
			return g.Result
		}
	}
	w.t.Fatalf("no end: %q", lines)
	return nil
}

// whole is the server without its request folder: content, mode, owner and time of every file.
func (w *world) whole() string {
	var b strings.Builder
	filepath.Walk(w.s.root, func(p string, info os.FileInfo, _ error) error {
		if strings.HasPrefix(p, w.s.at(requests)) {
			return nil
		}
		st := info.Sys().(*syscall.Stat_t)
		text := ""
		if info.Mode().IsRegular() {
			raw, _ := os.ReadFile(p)
			text = string(raw)
		}
		fmt.Fprintf(&b, "%s %v %d:%d %d %d %q\n", p, info.Mode(), st.Uid, st.Gid, info.ModTime().UnixNano(), st.Ino, text)
		return nil
	})
	return b.String()
}

func (w *world) requestsLeft() []string {
	entries, err := os.ReadDir(w.s.at(requests))
	if err != nil {
		w.t.Fatal(err)
	}
	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	return names
}

func allowed(t *testing.T) *world {
	w := newWorld(t)
	w.mustAllow(argsOf())
	return w
}

// Rule 1: whatever is asked, and that is not a check, changes nothing and is used up.
func TestRunTakesNoRequestButACheck(t *testing.T) {
	w := allowed(t)
	before := w.whole()
	if code, lines := w.start(); code != 0 || !slices.Equal(lines, []string{`{"v":1,"event":"done"}`}) || w.whole() != before {
		t.Errorf("no request: %d %q", code, lines)
	}
	for what, text := range map[string]string{
		"empty":           "",
		"broken":          `{"id":`,
		"not a request":   `[]`,
		"a run":           `{"id":"` + requestID + `","request":"run","version":1}`,
		"restore":         `{"id":"` + requestID + `","request":"restore","version":1}`,
		"apply":           `{"id":"` + requestID + `","request":"apply","version":1}`,
		"an order":        `{"id":"` + requestID + `","request":"run","signature":"x","statement":"{}","version":1}`,
		"more than asked": `{"id":"` + requestID + `","release":"r2","request":"check","version":1}`,
		"twice":           `{"id":"` + requestID + `","request":"run","request":"check","version":1}`,
		"another version": `{"id":"` + requestID + `","request":"check","version":2}`,
		"no version":      `{"id":"` + requestID + `","request":"check"}`,
		"no id":           `{"request":"check","version":1}`,
		"a bad id":        `{"id":"../../x","request":"check","version":1}`,
		"more after it":   checkText + checkText,
	} {
		w.ask(text)
		code, lines := w.start()
		if code == 0 || lines[len(lines)-1] != `{"v":1,"event":"failed","error":"bad_request"}` || w.whole() != before || len(w.requestsLeft()) > 0 {
			t.Errorf("%s: %d %q, left %v", what, code, lines, w.requestsLeft())
		}
		if text := strings.Join(lines, ""); strings.Contains(text, "..") || strings.Contains(text, "signature") {
			t.Errorf("%s: the answer repeats the request: %s", what, text)
		}
	}
	// An order that SHISO really signed is no request either.
	raw, err := os.ReadFile("../../../docs/protocol/vectors/statements.json")
	if err != nil {
		t.Fatal(err)
	}
	var file struct {
		Cases []struct {
			Text, Signature string
			Error           *string
		}
	}
	if err := json.Unmarshal(raw, &file); err != nil || file.Cases[0].Error != nil {
		t.Fatal("no genuine order in the vectors", err)
	}
	signed, _ := json.Marshal(map[string]any{"id": requestID, "request": "run", "signature": file.Cases[0].Signature, "statement": file.Cases[0].Text, "version": 1})
	for _, text := range []string{string(signed), file.Cases[0].Text} {
		w.ask(text)
		if code, lines := w.start(); code == 0 || !strings.Contains(lines[len(lines)-1], "bad_request") || w.whole() != before || len(w.requestsLeft()) > 0 {
			t.Errorf("a signed order: %d %q", code, lines)
		}
	}
	// It is used up when the job cannot even read its own list, or it would wait for the next start.
	w.ask(checkText)
	os.Chmod(w.s.at(list41), 0o666)
	if code, lines := w.start(); code == 0 || !strings.Contains(lines[len(lines)-1], "bad_list") || len(w.requestsLeft()) > 0 {
		t.Errorf("with a bad list: %q, left %v", lines, w.requestsLeft())
	}
}

// Rule 2: the folder is the agent's, so what lies there can be anything.
func TestRunTakesOnlyAPlainFileOfTheAgents(t *testing.T) {
	for what, plant := range map[string]func(at string){
		"a link to a request": func(at string) { os.WriteFile(at+"x", []byte(checkText), 0o644); os.Symlink(at+"x", at) },
		"a link to a secret":  func(at string) { os.Symlink("/etc/shadow", at) },
		"a link to nothing":   func(at string) { os.Symlink("nothing", at) },
		"a pipe":              func(at string) { unix.Mkfifo(at, 0o666) },
		"a folder":            func(at string) { os.MkdirAll(at+"/a/b", 0o755); os.WriteFile(at+"/a/c", nil, 0o644) },
		"a socket":            func(at string) { unix.Mknod(at, unix.S_IFSOCK|0o666, 0) },
		"a file of 1 GB":      func(at string) { os.WriteFile(at, nil, 0o644); os.Truncate(at, 1<<30) },
		"one byte too large": func(at string) {
			os.WriteFile(at, []byte(checkText+strings.Repeat(" ", 128<<10+1-len(checkText))), 0o644)
		},
		"a second hard link":    func(at string) { os.WriteFile(at, []byte(checkText), 0o644); os.Link(at, at+"x") },
		"a name with a newline": func(at string) { os.WriteFile(at, []byte(checkText+"\n"), 0o644) },
	} {
		w := allowed(t)
		at := w.s.at(requests + "/" + deploy.RequestFile)
		plant(at)
		before := w.whole()
		began := time.Now()
		code, lines := w.start()
		if code == 0 || lines[len(lines)-1] != `{"v":1,"event":"failed","error":"bad_request"}` || w.whole() != before || time.Since(began) > 5*time.Second {
			t.Errorf("%s: %d %q after %s", what, code, lines, time.Since(began))
		}
		if _, err := os.Lstat(at); err == nil {
			t.Errorf("%s: still there", what)
		}
	}
	// The folder's owner is the agent's user, as the command made it; the file is somebody else's.
	if os.Getuid() == 0 {
		w := allowed(t)
		w.ask(checkText)
		os.Chown(w.s.at(requests+"/"+deploy.RequestFile), 4042, 4042)
		if code, lines := w.start(); code == 0 {
			t.Errorf("a file of another user: %q", lines)
		}
	}
}

// Rule 3.
func TestCheckChangesNothingAndSaysWhatRuns(t *testing.T) {
	w := allowed(t)
	before := w.whole()
	got := w.checked()
	want := deploy.Result{"result": {"checked"}, "environment": {"41"}, "environment_kind": {"production"}, "service": {"systemd:" + odoo}, "release": {""}, "addons_path_reason": got["addons_path_reason"]} // this odoo.conf has no such line
	if fmt.Sprint(got) != fmt.Sprint(want) {
		t.Errorf("%v, want %v", got, want)
	}
	if w.whole() != before {
		t.Error("the check changed something")
	}
	if left := w.requestsLeft(); len(left) > 0 {
		t.Errorf("left: %v", left)
	}
	for _, call := range w.calls {
		if f := strings.Fields(call); f[0] == "systemctl" && slices.Contains([]string{"start", "stop", "restart", "enable", "daemon-reload"}, f[1]) && !strings.HasPrefix(f[len(f)-1], "shiso-") && f[1] != "daemon-reload" {
			t.Errorf("%s", call)
		}
	}
}

// Rule 4: things change after the command ran.
func TestCheckLooksAtTheSeparationAgain(t *testing.T) {
	for what, c := range map[string]struct {
		change func(*world)
		key    string
		want   string
	}{
		"another user": {func(w *world) { w.units[odoo]["User"] = "other" }, "changed", "user"},
		"another role": {func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\ndb_user = other\n")
		}, "changed", "role"},
		"another database": {func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = else\n")
		}, "changed", "databases"},
		"another settings file": {func(w *world) {
			w.write("/etc/odoo/new.conf", "[options]\ndb_name = prod\n")
			w.service(odoo, "odoo", "/usr/bin/odoo -c /etc/odoo/new.conf")
		}, "changed", "odoo_conf"},
		"a second service of the user": {func(w *world) { w.service("odoo-dev.service", "odoo", "/usr/bin/odoo") }, "shared", "service:odoo-dev.service"},
		"the role reaches more": {func(w *world) {
			w.pg = `{"found":true,"strong":false,"databases":[["else",true,true],["prod",true,true]]}`
		}, "shared", "database:else"},
		"a named database of another owner": {func(w *world) {
			w.pg = `{"found":true,"strong":false,"databases":[["prod",true,false]]}`
		}, "shared", "database:prod"},
		"no db_name and two databases": {func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\n")
			w.pg = `{"found":true,"strong":false,"databases":[["else",true,true],["prod",true,true]]}`
		}, "shared", "unknown"},
		"another Odoo with the role": {func(w *world) {
			w.write("/etc/odoo/b.conf", "[options]\ndb_user = odoo\ndb_name = b\n")
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
		}, "shared", "service:b.service"},
		"another Odoo with unknown settings": {func(w *world) { w.service("b.service", "other", "/usr/bin/odoo") }, "shared", "service:b.service"},
		"nobody can say as whom it runs": {func(w *world) {
			w.service("b.service", "other", "/usr/bin/b")
			w.write("/proc/"+w.units["b.service"]["MainPID"]+"/status", "Name: b\n")
		}, "shared", "service:b.service"},
	} {
		w := allowed(t)
		c.change(w)
		if got := w.checked(); got["result"][0] != "checked" || !slices.Contains(got[c.key], c.want) || c.key == "shared" && len(got["shared"]) != len(got["shared_text"]) {
			t.Errorf("%s: %v, want %s in %s", what, got, c.want, c.key)
		}
	}
	for what, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"in the group docker":  {func(w *world) { w.users["odoo"] = "4041 odoo docker" }, "docker"},
		"runs as root":         {func(w *world) { w.units[odoo]["User"] = "root" }, "root"},
		"sudo":                 {func(w *world) { w.sudo = "User odoo may run the following commands on h:\n (ALL) NOPASSWD: ALL" }, "sudo"},
		"PYTHONPATH":           {func(w *world) { w.write("/etc/systemd/system/"+odoo, "[Service]\nEnvironment=PYTHONPATH=/x\n") }, "PYTHONPATH"},
		"it does not run":      {func(w *world) { w.stop(odoo) }, "not running"},
		"the link was changed": {func(w *world) { os.Symlink("/etc", w.s.at("/opt/shiso/envs/41/current")) }, "/opt/shiso/envs/41/current"},
	} {
		w := allowed(t)
		c.change(w)
		if got := w.checked(); got["result"][0] != "refused" || len(got["reason"]) != 1 || !strings.Contains(got["reason"][0], c.want) {
			t.Errorf("%s: %v, want %q", what, got, c.want)
		}
	}
}

// What --also names was no Odoo when the administrator said yes.
func TestCheckLooksAtTheOtherServicesAgain(t *testing.T) {
	for want, change := range map[string]func(*world){
		"is an Odoo":            func(w *world) { w.service("web.service", "other", "/usr/bin/odoo") },
		"not running":           func(w *world) { w.stop("web.service") },
		"another environment":   func(w *world) { w.other("z", 7, "web.service", "client_z") },
		"not a service of this": func(w *world) { delete(w.units, "web.service") },
	} {
		w := newWorld(t)
		w.service("web.service", "other", "/usr/sbin/webserver")
		w.mustAllow(append(argsOf(), "--also", "web.service"))
		if got := w.checked(); got["result"][0] != "checked" {
			t.Fatalf("%v", got)
		}
		change(w)
		if got := w.checked(); got["result"][0] != "refused" || !strings.Contains(got["reason"][0], want) {
			t.Errorf("%s: %v", want, got)
		}
	}
}

// A disk of another server, or a program, may never answer. A context does not end that.
func TestTheLookAtTheRulesHasATimeLimit(t *testing.T) {
	stuck := func(w *world) {
		goOn := make(chan bool)
		t.Cleanup(func() { close(goOn) })
		run := w.s.run
		w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
			if name == "sudo" {
				<-goOn
				return "", errors.New("the test is over") // it never touches w again
			}
			return run(ctx, uid, name, args...)
		}
		w.s.limit = 200 * time.Millisecond
	}
	w := allowed(t)
	stuck(w)
	began := time.Now()
	if got := w.checked(); got["result"][0] != "refused" || !strings.Contains(got["reason"][0], "too long") || time.Since(began) > 5*time.Second {
		t.Errorf("%v after %s", got, time.Since(began))
	}
	w = newWorld(t)
	stuck(w)
	if out, err := w.allow("yes", argsOf()); err == nil || !strings.Contains(err.Error(), "too long") || w.read(list41) != "" {
		t.Errorf("the command: %v %s", err, out)
	}
	if limit := lookLimit; limit > time.Minute || here.limit != limit {
		t.Errorf("the limit is %s here and %s in the command, and the task ends after 90 s", limit, here.limit)
	}
}

// Rule 12: a state that cannot be read is an error, whoever asks.
func TestRunNeedsItsState(t *testing.T) {
	for what, change := range map[string]func(at string){
		"gone":               func(at string) { os.Rename(at, at+"x") },
		"empty":              func(at string) { os.WriteFile(at, nil, 0o600) },
		"others can write":   func(at string) { os.Chmod(at, 0o666) },
		"a link":             func(at string) { os.Rename(at, at+"x"); os.Symlink("state.jsonx", at) },
		"a field is missing": func(at string) { os.WriteFile(at, []byte(`{"current":null,"last_number":0,"version":1}`+"\n"), 0o600) },
	} {
		w := allowed(t)
		change(w.s.at(state41))
		w.ask(checkText)
		if code, lines := w.start(); code == 0 || lines[len(lines)-1] != `{"v":1,"event":"failed","error":"bad_state"}` || len(w.requestsLeft()) > 0 {
			t.Errorf("%s: %d %q", what, code, lines)
		}
	}
}

// Rule 6: a start repairs before it looks at a request, and needs no running Odoo for it.
func TestAStartRepairsAnUnfinishedChange(t *testing.T) {
	w := allowed(t)
	env := w.s.at("/opt/shiso/envs/41")
	script := `mkdir -p releases/r2/code releases/r2/python && ln -s releases/r2 current && ln -s releases/r2 current.new`
	cmd := exec.Command("sh", "-c", script)
	cmd.Dir = env
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatal(string(out))
	}
	record := recordOf("r2")
	os.WriteFile(w.s.at(state41), []byte(`{"change":{"new":`+record+`,"phase":"link"},"current":null,"last_number":7,"version":1}`+"\n"), 0o600)
	w.stop(odoo)
	if code, lines := w.start(); code != 0 {
		t.Fatalf("%d %q", code, lines)
	}
	if _, err := os.Lstat(env + "/current"); err == nil {
		t.Error("the link is still there")
	}
	if _, err := os.Lstat(env + "/current.new"); err == nil {
		t.Error("the half-made link is still there")
	}
	if got := w.read(state41); got != `{"change":null,"current":null,"last_number":7,"version":1}`+"\n" {
		t.Errorf("state: %s", got)
	}
	// The agent's folder cannot hold the repair up: it comes first.
	os.Symlink("releases/r2", env+"/current")
	os.WriteFile(w.s.at(state41), []byte(`{"change":{"new":`+record+`,"phase":"link"},"current":null,"last_number":7,"version":1}`+"\n"), 0o600)
	os.Rename(w.s.at(requests), w.s.at(requests)+"x")
	if code, lines := w.start(); code == 0 || lines[0] != `{"v":1,"event":"failed","error":"bad_request"}` || strings.Contains(w.read(state41), `"phase"`) {
		t.Errorf("no request folder: %d %q %s", code, lines, w.read(state41))
	}
	os.Rename(w.s.at(requests)+"x", w.s.at(requests))
	// What cannot be repaired is said, and nothing else is done.
	os.WriteFile(w.s.at(state41), []byte(`{"change":{"new":`+record+`,"phase":"link"},"current":null,"last_number":7,"version":1}`+"\n"), 0o600)
	os.MkdirAll(env+"/current/x", 0o755)
	w.ask(checkText)
	if code, lines := w.start(); code == 0 || !strings.HasPrefix(lines[len(lines)-1], `{"v":1,"event":"failed","error":"not_repaired","why":"`) || !strings.Contains(lines[len(lines)-1], "current") {
		t.Errorf("%d %q", code, lines)
	}
}

// What the unit may do: no more than the look at the rules, the request, the link, odoo.conf, the mark that keeps Odoo
// closed and the question whether Odoo answers need.
func TestTheRightsOfTheDeployUnit(t *testing.T) {
	w := allowed(t)
	unit := w.read(unit41)
	for _, line := range []string{"ReadOnlyPaths=-/opt/shiso/envs/41/releases", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6", "IPAddressDeny=any", "IPAddressAllow=localhost",
		"MemoryMax=512M", "MemorySwapMax=0", "TasksMax=64", "ProtectHome=read-only", "InaccessiblePaths=-/run/docker.sock", "NoNewPrivileges=yes", "AmbientCapabilities=",
		"CapabilityBoundingSet=CAP_DAC_OVERRIDE CAP_CHOWN CAP_SETUID CAP_SETGID CAP_SYS_PTRACE", "TimeoutStopSec=60", "ProtectSystem=strict", "WantedBy=multi-user.target"} {
		if !strings.Contains(unit, "\n"+line+"\n") {
			t.Errorf("the unit does not say %s", line)
		}
	}
	var writable []string
	for _, p := range regexp.MustCompile(`(?m)^ReadWritePaths=(.*)$`).FindAllStringSubmatch(unit, -1) {
		writable = append(writable, strings.Fields(p[1])...)
	}
	want := []string{"-/etc/odoo", "/opt/shiso/envs/41", "/var/lib/shiso-closed", "/var/lib/shiso-deploy/41", requests}
	slices.Sort(writable)
	slices.Sort(want)
	if !slices.Equal(writable, want) {
		t.Errorf("the unit can write %q, want %q", writable, want)
	}
	if strings.Count(unit, "IPAddressAllow") != 1 {
		t.Error("the unit reaches more than this server itself")
	}
	if strings.Contains(unit, "\nUser=") { // systemd 255 then takes CAP_SETUID away, and PostgreSQL cannot be asked
		t.Error("the unit names a user")
	}
}

// part is what a unit says in one of its sections.
func part(unit, section string) string {
	_, after, _ := strings.Cut(unit, "\n["+section+"]\n")
	body, _, _ := strings.Cut(after, "\n[")
	return "\n" + body + "\n"
}

// The job that cannot put a change back ends with 75 and is started again each minute, without a last time.
func TestTheDeployUnitTriesAgainUntilOdooIsOpen(t *testing.T) {
	unit := allowed(t).read(unit41)
	for section, lines := range map[string][]string{
		"Unit":    {"StartLimitIntervalSec=0"},
		"Service": {"Restart=on-abnormal", "RestartForceExitStatus=2 75 226", "RestartSec=1min"},
	} {
		for _, line := range lines {
			if !strings.Contains(part(unit, section), "\n"+line+"\n") {
				t.Errorf("[%s] does not say %s", section, line)
			}
		}
	}
}

// 45 minutes and 15 for each database, written at the setup.
func TestTheDeployUnitHasTimeForEachDatabase(t *testing.T) {
	for n, names := range map[int][]string{1: {"prod"}, 3: {"aa", "bb", "cc"}} {
		d := deployable(t, databases(names...))
		m := regexp.MustCompile(`(?m)^RuntimeMaxSec=(.+)$`).FindStringSubmatch(d.read(unit41))
		if m == nil {
			t.Fatal("no RuntimeMaxSec")
		}
		text := strings.NewReplacer("min", "m", "sec", "s", " ", "").Replace(m[1])
		if _, err := strconv.Atoi(text); err == nil {
			text += "s"
		}
		got, err := time.ParseDuration(text)
		if want := time.Duration(45+15*n) * time.Minute; err != nil || got != want {
			t.Errorf("%d databases: RuntimeMaxSec=%s, want %s", n, m[1], want)
		}
	}
}

// What the server's files do not say about an order, the caller has to fill in, and until then every order is refused.
func TestTheFactsForAnOrder(t *testing.T) {
	w := allowed(t)
	l := w.list()
	os.WriteFile(w.s.at(state41), []byte(`{"change":null,"current":`+recordOf("r1")+`,"last_number":7,"version":1}`+"\n"), 0o600)
	e, err := w.s.openEnvironment(l)
	if err != nil {
		t.Fatal(err)
	}
	f, err := w.s.orderFacts(context.Background(), l, l, e.State)
	if err != nil || f.Keys != signerA || f.Environment != 41 || f.EnvironmentKind != "production" || f.Service != "systemd:"+odoo || !slices.Equal(f.Databases, []string{"prod"}) ||
		f.Takes != statement.KindDeploy || f.LastNumber != 7 || f.Current == nil || f.Current.Name != "r1" || f.Current.Packages == nil || f.AcceptsRules {
		t.Errorf("%+v", f)
	}
	if f.AgentID != "" || f.MachineID != "" || f.Separate {
		t.Errorf("filled in by itself: %+v", f)
	}
	// The administrator said yes to something else than what is there now.
	now := l
	now.Role = "other"
	if f, err := w.s.orderFacts(context.Background(), l, now, e.State); err == nil || !strings.Contains(err.Error(), "role") || f.Keys != "" {
		t.Errorf("another role: %v %+v", err, f)
	}
}

// One at a time: a run, the command, and later the job that places releases.
func TestTheLockOfAnEnvironment(t *testing.T) {
	w := allowed(t)
	w.s.patience = 0
	hold := func() *os.File {
		records, err := os.OpenRoot(filepath.Dir(w.s.at(state41)))
		if err != nil {
			t.Fatal(err)
		}
		defer records.Close()
		held, err := deploy.Lock(records, 0)
		if err != nil {
			t.Fatal(err)
		}
		return held
	}
	held := hold()
	before := w.whole()
	w.ask(checkText)
	if code, lines := w.start(); code == 0 || lines[len(lines)-1] != `{"v":1,"event":"failed","error":"locked"}` || len(w.requestsLeft()) > 0 || w.whole() != before {
		t.Errorf("%d %q, left %v", code, lines, w.requestsLeft())
	}
	if out, err := w.allow("yes", argsOf("--submodule", "git@git.example.com:a/b")); err == nil || !strings.Contains(err.Error(), "works on this environment") || w.whole() != before {
		t.Errorf("job allow: %v %s", err, out)
	}
	if out, err := w.remove("yes"); err == nil || !strings.Contains(err.Error(), "works on this environment") || w.whole() != before {
		t.Errorf("job remove: %v %s", err, out)
	}
	// The job waits a moment, or a repair at the start of the server would be lost to somebody who is nearly done. It
	// then reads the list that is there by then.
	w.s.patience = 30 * time.Second
	os.WriteFile(w.s.at(state41), []byte(`{"change":{"new":`+recordOf("r2")+`,"phase":"link"},"current":null,"last_number":7,"version":1}`+"\n"), 0o600)
	list := w.s.at(list41)
	time.AfterFunc(200*time.Millisecond, func() { os.Chmod(list, 0o666); held.Close() })
	if code, lines := w.start(); code == 0 || !strings.Contains(lines[len(lines)-1], "bad_list") {
		t.Errorf("a list that changed meanwhile: %d %q", code, lines)
	}
	os.Chmod(list, 0o644)
	if code, lines := w.start(); code != 0 || strings.Contains(w.read(state41), `"phase"`) {
		t.Errorf("%d %q %s", code, lines, w.read(state41))
	}
	// Nobody keeps it: not the command, and not a check while it looks at the rules.
	run := w.s.run
	w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		if name == "sudo" {
			hold().Close()
		}
		return run(ctx, uid, name, args...)
	}
	if got := w.checked(); got["result"][0] != "checked" {
		t.Errorf("%v", got)
	}
	w.s.run = run
	w.mustAllow(argsOf("--submodule", "git@git.example.com:a/b"))
	if _, err := w.remove("yes"); err != nil {
		t.Error(err)
	}
	hold().Close()
}

// tries takes the lock at every line that the job writes.
type tries struct {
	take  func() (*os.File, error)
	wrong []string
}

func (t *tries) Write(b []byte) (int, error) {
	if lock, err := t.take(); err != nil {
		t.wrong = append(t.wrong, fmt.Sprintf("%v: %s", err, b))
	} else {
		lock.Close()
	}
	return len(b), nil
}

// What the agent left in its folder can take long to delete, and nobody has to wait for that.
func TestNoRequestIsTakenWithTheLock(t *testing.T) {
	w := allowed(t)
	records, err := os.OpenRoot(filepath.Dir(w.s.at(state41)))
	if err != nil {
		t.Fatal(err)
	}
	defer records.Close()
	take := func() (*os.File, error) { return deploy.Lock(records, 0) }
	for _, text := range []string{checkText, "no request"} {
		w.ask(text)
		out := &tries{take: take}
		if w.s.runDeploy([]string{"--name", "acme-prod"}, out); len(out.wrong) > 0 {
			t.Errorf("%s: %q", text, out.wrong)
		}
	}
	// While it is deleted: some of its files are gone, and it is still there.
	at := w.s.at(requests + "/" + deploy.RequestFile)
	for files, seen := 4000, false; !seen && files < 100_000; files *= 2 { // a very fast disk is never seen at it
		os.MkdirAll(at, 0o755)
		for i := range files {
			os.WriteFile(fmt.Sprintf("%s/%d", at, i), nil, 0o644)
		}
		done := make(chan int)
		go func() { done <- w.s.runDeploy([]string{"--name", "acme-prod"}, io.Discard) }()
		for ended := false; !ended && !seen; {
			select {
			case <-done:
				ended = true
			default:
				if left, err := os.ReadDir(at); err != nil || len(left) == 0 || len(left) == files {
					continue
				}
				lock, err := take()
				if left, gone := os.ReadDir(at); gone != nil || len(left) == 0 {
					lock.Close()
					continue // it can have been freed after the deletion
				}
				if seen = true; err != nil {
					t.Errorf("while a request is deleted: %v", err)
				}
				lock.Close()
				<-done
			}
		}
	}
}

// Another client's user decides how many processes he has, and how long their command lines and variables are. Root
// keeps little of it, and what is left out counts as shared.
func TestTheLookKeepsLittle(t *testing.T) {
	const each = maxSmall - 100
	largeConf := "[options]\ndb_user = b\ndb_name = b\n# " + strings.Repeat("a", each-100) + "\n"
	for what, plant := range map[string]func(w *world, pid string){
		"command lines": func(w *world, pid string) {
			w.write("/proc/"+pid+"/cmdline", "/usr/bin/b\x00"+strings.Repeat("a", each))
		},
		"variables": func(w *world, pid string) {
			w.write("/proc/"+pid+"/cmdline", "/usr/bin/odoo\x00-c\x00/etc/odoo/b.conf\x00")
			w.write("/proc/"+pid+"/environ", "A="+strings.Repeat("a", each))
		},
		"settings": func(w *world, pid string) {
			w.write("/proc/"+pid+"/cmdline", "/usr/bin/odoo\x00-c\x00/etc/odoo/b.conf\x00")
			w.write("/etc/odoo/b.conf", largeConf)
		},
	} {
		w := allowed(t)
		w.write("/etc/odoo/b.conf", "[options]\ndb_user = b\ndb_name = b\n")
		w.service("b.service", "other", "/usr/bin/b")
		var pids []string
		for i := range 3 * keptMax / maxSmall {
			pid := fmt.Sprint(5000 + i)
			pids = append(pids, pid)
			w.runsAs(pid, "4042")
			w.write("/proc/"+pid+"/environ", "A=b\x00")
			plant(w, pid)
		}
		w.units["b.service"]["MainPID"] = "5000"
		w.write("/sys/fs/cgroup/system.slice/b.service/cgroup.procs", strings.Join(pids, "\n")+"\n")
		got := w.checked()
		if got["result"][0] != "checked" || !slices.Equal(got["shared"], []string{"service:b.service"}) || !strings.Contains(got["shared_text"][0], "more than") {
			t.Errorf("%s: %.600v", what, got)
		}
	}
}

// A stopped service can name as many settings files as systemd takes lines: what is kept of them is counted too.
func TestTheLookAtManyStartLinesHasAnEnd(t *testing.T) {
	w := allowed(t)
	w.service("b.service", "other", "/usr/bin/b")
	var lines []string
	for i := range 3 * keptMax / maxSmall {
		conf := fmt.Sprintf("/etc/odoo/b%d.conf", i)
		w.write(conf, "[options]\ndb_user = b\ndb_name = b\n# "+strings.Repeat("a", maxSmall-200)+"\n")
		lines = append(lines, execLine("/usr/bin/odoo -c "+conf, ""))
	}
	w.units["b.service"]["ExecStartEx"] = strings.Join(lines, "\n")
	w.stop("b.service")
	got := w.checked()
	if !slices.Equal(got["shared"], []string{"service:b.service"}) || !strings.Contains(got["shared_text"][0], "more than 4 MB") {
		t.Errorf("%.600v", got)
	}
}

// What is counted as too much is not kept either.
func TestTheLookKeepsNothingOfWhatIsTooMuch(t *testing.T) {
	const processes = 3 * keptMax / maxSmall
	large := strings.Repeat("a", maxSmall-200)
	for what, c := range map[string]struct{ conf, environ string }{
		"variables": {"[options]\ndb_user = b\n", "A=" + large},
		"settings":  {"[options]\ndb_user = b\n# " + large + "\n", "A=b\x00"},
	} {
		w := newWorld(t)
		w.write("/etc/odoo/b.conf", c.conf)
		var running []process
		for i := range processes {
			pid := fmt.Sprint(5000 + i)
			w.write("/proc/"+pid+"/environ", c.environ)
			running = append(running, process{pid, []string{"4042", "4042", "4042", "4042"}, []string{"/usr/bin/odoo", "-c", "/etc/odoo/b.conf"}, nil})
		}
		used := func() uint64 {
			var m runtime.MemStats
			runtime.GC()
			runtime.ReadMemStats(&m)
			return m.HeapAlloc
		}
		before := used()
		all := w.s.odoosOf(t.Context(), properties{}, running, "")
		if after := used(); after > before+keptMax+maxSmall {
			t.Errorf("%s: %d MB are kept of %d processes", what, (after-before)>>20, processes)
		}
		if why := w.s.reachedAsOdoo(List{Environment: 41, Role: "odoo"}, all); !strings.Contains(why, "more than 4 MB") {
			t.Errorf("%s: %.300q", what, why)
		}
		runtime.KeepAlive(all)
	}
}

func TestAProgramThatSaysTooMuch(t *testing.T) {
	if out, err := run(t.Context(), 0, "head", "-c", fmt.Sprint(maxOutput), "/dev/zero"); err != nil || len(out) != maxOutput {
		t.Errorf("%d bytes, %v", len(out), err)
	}
	if out, err := run(t.Context(), 0, "head", "-c", fmt.Sprint(2*maxOutput), "/dev/zero"); err == nil || out != "" {
		t.Errorf("%d bytes, %v", len(out), err)
	}
}

// Odoo's user names the socket folder in his settings, and can own one with a friend's account. That folder is not
// asked, and nobody becomes its owner, until the administrator said yes to it.
func TestCheckAsksOnlyThePostgreSQLOfTheList(t *testing.T) {
	for what, c := range map[string]struct{ conf, changed string }{
		"another folder":    {"db_host = /srv/friend\ndb_name = prod\n", "[database_server]"},
		"and no db_name":    {"db_host = /srv/friend\n", "[database_server]"},
		"another port":      {"db_port = 5433\ndb_name = prod\n", "[database_port]"},
		"another server":    {"db_host = db.example.com\ndb_name = prod\n", "[database_server]"},
		"and another store": {"db_host = /srv/friend\ndb_name = else\n", "[databases database_server]"},
	} {
		w := allowed(t)
		for _, socket := range []string{"/srv/friend/.s.PGSQL.5432", "/run/postgresql/.s.PGSQL.5433"} {
			os.MkdirAll(filepath.Dir(w.s.at(socket)), 0o755)
			unix.Mknod(w.s.at(socket), unix.S_IFSOCK|0o777, 0)
		}
		w.write("/etc/odoo/odoo.conf", "[options]\n"+c.conf)
		w.calls = nil
		got := w.checked()
		if got["result"][0] != "checked" || fmt.Sprint(got["changed"]) != c.changed || !slices.Equal(got["shared"], []string{"unknown"}) {
			t.Errorf("%s: %v", what, got)
		}
		if strings.Contains(strings.Join(w.calls, "\n"), "psql") {
			t.Errorf("%s: asked: %q", what, w.calls)
		}
	}
}

// What the server cannot find out is said in words that Odoo's user or another client's wrote: short, on one line,
// and never with a password. w.checked looks for the password in every answer of this file.
func TestTheAnswerHoldsNoPassword(t *testing.T) {
	const long = "a very long name "
	for what, change := range map[string]func(*world){
		"an address with a password": func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\ndb_host = postgres://odoo:planted-secret@db/"+strings.Repeat(long, 200)+"\n")
		},
		"what psql says": func(w *world) {
			run := w.s.run
			w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
				if name == "psql" {
					return "", failedRun{errors.New("exit status 2"), "psql: password=planted-secret is wrong " + strings.Repeat(long, 200)}
				}
				return run(ctx, uid, name, args...)
			}
		},
		"the port of another Odoo": func(w *world) {
			w.write("/etc/odoo/b.conf", "[options]\ndb_password = planted-secret\ndb_port = "+strings.Repeat(long, 200)+"\n")
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf -w planted-secret")
		},
		"a line of its settings": func(w *world) {
			w.write("/etc/odoo/b.conf", "[options]\ndb_password: planted-secret\n")
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf -w planted-secret")
		},
	} {
		w := allowed(t)
		change(w)
		got := w.checked()
		if what == "what psql says" { // nobody can look: refused, in a short line too
			got["shared_text"] = got["reason"]
		}
		if len(got["shared_text"]) != 1 || len(got["shared_text"][0]) > 900 || strings.ContainsAny(got["shared_text"][0], "\n\r") {
			t.Errorf("%s: %.900v", what, got)
		}
	}
	// The command says it too, and has no list yet that says which server may be asked.
	address := "postgres://odoo:planted-secret@db/" + strings.Repeat(long, 200)
	w := newWorld(t)
	_, err := w.s.databasesOf(t.Context(), odooSettings{Socket: address, Role: "odoo", Port: 5432}, accountOf{name: "odoo", uid: "4041"})
	if err == nil || len(err.Error()) > 500 || strings.Contains(err.Error(), "planted-secret") || !strings.Contains(err.Error(), "is not this server") {
		t.Errorf("%.900v", err)
	}
	for _, names := range []string{"", "db_name = prod\n"} {
		w.write("/etc/odoo/odoo.conf", "[options]\n"+names+"db_host = "+address+"\n")
		if _, err := w.allow("yes", argsOf()); err == nil || len(err.Error()) > 600 || strings.Contains(err.Error(), "planted-secret") {
			t.Errorf("%q: %.900v", names, err)
		}
	}
	w = allowed(t)
	w.write("/proc/"+w.units[odoo]["MainPID"]+"/environ", "PGPASSWORD=planted-secret\x00PGUSER=planted-secret\x00")
	if got := w.checked(); got["result"][0] != "refused" {
		t.Errorf("%v", got)
	}
}
