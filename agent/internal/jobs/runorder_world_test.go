package jobs

// A server on which one signed deploy order can be run: `job run deploy` with the request "run".

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"os"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	deployUnit41  = "shiso-job-deploy-acme-prod.service"
	pendingUnit   = "shiso-job-facts-pending-e41.service"
	pendingFile   = "/etc/systemd/system/" + pendingUnit
	currentCode   = env41 + "/current/code"
	odooFolder    = "/opt/odoo/addons"
	theCommit     = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	clockFormat   = "2006-01-02T15:04:05Z"
	moduleIsThere = `[["sale_x","installed","19.0.1.0"]]`
)

type deploying struct {
	*world
	databases []string
	content   map[string]string // the content number of each release that was placed
	python    string            // the folder of the service's Python, a stand-in

	journal    string              // what the journal holds of the last run of the question
	mangle     func(string) string // what becomes of those lines
	startFails bool                // systemd says that the question's unit did not end well
	during     func()              // at every program that the job starts
	asks       int                 // how often the question was put
}

type worldOption func(*deploying, *[]string)

func databases(names ...string) worldOption {
	return func(d *deploying, _ *[]string) { d.databases = names }
}

func setUpWith(args ...string) worldOption {
	return func(_ *deploying, a *[]string) { *a = append(*a, args...) }
}

// deployable is a server whose deploys are set up, with the release r2 placed, odoo.conf naming "current", and no
// module waiting.
func deployable(t *testing.T, options ...worldOption) *deploying {
	t.Helper()
	w := newWorld(t)
	d := &deploying{world: w, databases: []string{"prod"}, content: map[string]string{}}
	args := argsOf()
	var more []string
	for _, o := range options {
		o(d, &more)
	}
	for i := 0; i < len(more); i++ {
		if more[i] == "--kind" {
			args[slices.Index(args, "--kind")+1] = more[i+1]
			i++
		} else {
			args = append(args, more[i])
		}
	}
	w.write(enrolledPath, `{"agent_id":"`+agentID+`","machine_id":"`+machineID+`"}`+"\n")
	w.write(machineFile, machineID+"\n")
	folder, err := os.MkdirTemp("", "standin")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(folder) })
	d.python = folder
	script := "#!/bin/sh\ncat >/dev/null\n[ -e " + folder + "/fails ] && exit 1\ncat " + folder + "/said.json\n"
	if err := errors.Join(os.Chmod(folder, 0o755), os.WriteFile(folder+"/python3", []byte(script), 0o755)); err != nil {
		t.Fatal(err)
	}
	d.says()
	// The same process as before, started with the stand-in.
	command := folder + "/python3 /opt/odoo/odoo-bin -c " + odooConf
	w.units[odoo]["ExecStartEx"] = execLine(command, "")
	w.write("/etc/systemd/system/"+odoo, "[Service]\nUser=odoo\nExecStart="+command+"\n")
	w.write("/proc/"+w.units[odoo]["MainPID"]+"/cmdline", strings.ReplaceAll(command, " ", "\x00")+"\x00")
	if len(d.databases) > 1 {
		var found []string
		for _, name := range d.databases {
			found = append(found, `["`+name+`",true,true]`)
		}
		w.pg = `{"found":true,"strong":false,"databases":[` + strings.Join(found, ",") + `]}`
	}
	d.folders(odooFolder, currentCode)
	w.mustAllow(args)
	d.releaseIs("r2")
	d.checked() // what a start of the job writes down is written
	d.wire()
	w.calls = nil
	return d
}

// folders writes odoo.conf with this addons_path and the databases.
func (d *deploying) folders(folders ...string) {
	name := "db_name = " + strings.Join(d.databases, ",") + "\n"
	d.write(odooConf, "[options]\nadmin_passwd = planted-secret\ndb_password = planted-secret\n"+name+"addons_path = "+strings.Join(folders, ",")+"\n")
}

// says makes the stand-in answer with these modules, one list for each database; with none, every database is calm.
func (d *deploying) says(modules ...string) {
	if len(modules) == 0 {
		for range d.databases {
			modules = append(modules, moduleIsThere)
		}
	}
	d.write0(d.python+"/said.json", `{"version":"19.0","own":[],"folders":[],"databases":[`+strings.Join(modules, ",")+`],"may_copy":true}`)
}

func (d *deploying) write0(path, text string) {
	d.t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		d.t.Fatal(err)
	}
}

// releaseIs places a release with one module, and a record that has the number of its files.
func (d *deploying) releaseIs(name string) {
	d.t.Helper()
	at := env41 + "/releases/" + name
	d.write(at+"/code/sale_x/__init__.py", "# "+name+"\n")
	d.write(at+"/code/sale_x/__manifest__.py", "{}\n")
	if err := os.MkdirAll(d.s.at(at+"/python"), 0o755); err != nil {
		d.t.Fatal(err)
	}
	code, err := os.OpenRoot(d.s.at(at + "/code"))
	if err != nil {
		d.t.Fatal(err)
	}
	defer code.Close()
	files, err := releases.Read(code, d.s.uid)
	if err != nil {
		d.t.Fatal(err)
	}
	number, err := statement.ContentNumber(files)
	if err != nil {
		d.t.Fatal(err)
	}
	d.content[name] = number
	d.write(at+"/release.json", releases.Record{Version: 1, Name: name, Commit: theCommit, ContentNumber: number, Packages: []statement.Package{}}.Text())
}

// runsNow: the release r1 was deployed here, and runs.
func (d *deploying) runsNow() {
	d.t.Helper()
	d.releaseIs("r1")
	record := releases.Record{Version: 1, Name: "r1", Commit: theCommit, ContentNumber: d.content["r1"], Packages: []statement.Package{}}
	state := deploy.NoState()
	state.Current = &record
	if err := errors.Join(os.WriteFile(d.s.at(state41), []byte(state.Text()), 0o600), os.Symlink("releases/r1", d.s.at(env41+"/current"))); err != nil {
		d.t.Fatal(err)
	}
}

// wire answers what the world of the setup tests does not: the journal, whether a unit is active, and the start of
// the question about the modules, whose body runs with the start line of the unit that the setup wrote.
func (d *deploying) wire() {
	run := d.s.run
	d.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		if d.during != nil {
			d.during()
		}
		last := args[len(args)-1]
		switch {
		case name == "journalctl":
			d.calls = append(d.calls, name+" "+strings.Join(args, " "))
			if slices.Contains(args, "--show-cursor") {
				return "older\n-- cursor: c1\n", nil
			}
			if slices.ContainsFunc(args, func(a string) bool { return strings.HasPrefix(a, "--after-cursor") }) {
				return d.journal, nil
			}
			return "", nil
		case name == "systemctl" && args[0] == "is-active" && last == odoo:
			if state := d.units[last]["ActiveState"]; state != "active" {
				return state + "\n", errors.New("exit status 3")
			}
			return "active\n", nil
		case name == "systemctl" && args[0] == "start" && last == pendingUnit:
			d.calls = append(d.calls, name+" "+strings.Join(args, " "))
			d.body()
			if d.startFails {
				return "", errors.New("the unit failed")
			}
			return "", nil
		}
		return run(ctx, uid, name, args...)
	}
}

// body is what systemd would do on the start of the question's unit.
func (d *deploying) body() {
	d.asks++
	d.journal = ""
	var line []string
	for _, l := range strings.Split(d.read(pendingFile), "\n") {
		if command, ok := strings.CutPrefix(l, "ExecStart="); ok {
			line = strings.Fields(command)
		}
	}
	if len(line) < 4 || line[0] != "/usr/local/bin/shiso-agent" || line[1] != "job" || line[2] != "run" {
		d.t.Errorf("the start line of %s: %q", pendingUnit, line)
		return
	}
	unit, ok := any(d.s).(interface{ runPending([]string, io.Writer) int })
	if !ok {
		d.t.Error("the unit has no body: func (s server) runPending(args []string, out io.Writer) int")
		return
	}
	var out bytes.Buffer
	unit.runPending(line[4:], &out)
	if strings.Contains(out.String(), "planted-secret") {
		d.t.Errorf("a password in the journal: %s", out.String())
	}
	d.journal = out.String()
	if d.mangle != nil {
		d.journal = d.mangle(d.journal)
	}
}

// number is that of an order that SHISO signs now.
func (d *deploying) number() int64 { return d.s.now().UnixMilli() }

// order is a whole order for r2, as SHISO would sign it for this server. change gets the order and its deploy.
func (d *deploying) order(change ...func(o, deploy map[string]any)) *setup.Order {
	d.t.Helper()
	var replaces any
	if d.read(env41+"/releases/r1/release.json") != "" {
		replaces = "r1"
	}
	dep := map[string]any{"direction": "deploy", "release": map[string]any{"name": "r2", "commit": theCommit, "content_number": d.content["r2"], "replaces": replaces},
		"enterprise": nil, "packages": []any{}, "modules": []any{}, "update_minutes": 0, "databases": d.databases, "addons_path": nil, "backups": []any{}}
	o := map[string]any{"version": 1, "kind": "deploy", "number": d.number(), "agent_id": agentID, "machine_id": machineID, "environment": 41, "environment_kind": "production",
		"service": "systemd:" + odoo, "authority": "person_with_code", "approved_by": "user:7", "operation_id": agentID, "plan_digest": strings.Repeat("a", 64),
		"expires_at": d.s.now().Add(time.Hour).UTC().Format(clockFormat), "deploy": dep}
	for _, c := range change {
		c(o, dep)
	}
	return signedOrder(d.t, o, signerKey)
}

func canonical(t *testing.T, v any) string {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	text, err := canonicaljson.Canonicalize(b)
	if err != nil {
		t.Fatal(err)
	}
	return string(text)
}

func signedText(text string, key ed25519.PrivateKey) *setup.Order {
	return &setup.Order{Statement: text, Signature: base64.StdEncoding.EncodeToString(ed25519.Sign(key, []byte(statement.Prefix+text)))}
}

func signedOrder(t *testing.T, o map[string]any, key ed25519.PrivateKey) *setup.Order {
	t.Helper()
	return signedText(canonical(t, o), key)
}

func hashOf(o *setup.Order) string {
	sum := sha256.Sum256([]byte(o.Statement))
	return hex.EncodeToString(sum[:])
}

// runRequest is the request, letter for letter.
func runRequest(o *setup.Order) string {
	b, _ := json.Marshal(struct {
		ID      string       `json:"id"`
		Order   *setup.Order `json:"order"`
		Request string       `json:"request"`
		Version int          `json:"version"`
	}{requestID, o, "run", 1})
	return string(b)
}

// sends writes the request, starts the job and reads the answer as SHISO's side does: "result:reason", or
// "job:word" when the job failed.
func (d *deploying) sends(text string) (string, deploy.Result) {
	d.t.Helper()
	d.ask(text)
	_, lines := d.start()
	if all := strings.Join(lines, "\n"); strings.Contains(all, "planted-secret") {
		d.t.Errorf("a password in the answer: %q", lines)
	}
	if len(d.requestsLeft()) > 0 {
		d.t.Errorf("the request is still there: %v", d.requestsLeft())
	}
	g := deploy.Gather{ID: requestID}
	for _, l := range lines {
		ended, err := g.Add(l)
		var word deploy.Failed
		switch {
		case errors.As(err, &word):
			return "job:" + string(word), nil
		case err != nil:
			d.t.Fatalf("%v: %q", err, lines)
		case ended:
			return strings.Join(append(slices.Clone(g.Result["result"]), g.Result["reason"]...), ":"), g.Result
		}
	}
	d.t.Fatalf("no end: %q", lines)
	return "", nil
}

func (d *deploying) runs(o *setup.Order) string {
	d.t.Helper()
	said, _ := d.sends(runRequest(o))
	return said
}

// runRecord is run.json; false when there is none.
func (d *deploying) runRecord() (deploy.Run, bool) {
	d.t.Helper()
	text := d.read(run41)
	if text == "" {
		return deploy.Run{}, false
	}
	r, err := deploy.ParseRun([]byte(text))
	if err != nil {
		d.t.Fatalf("run.json: %v: %q", err, text)
	}
	return r, true
}

func (d *deploying) lastNumber() int64 {
	d.t.Helper()
	state, err := deploy.ParseState([]byte(d.read(state41)))
	if err != nil {
		d.t.Fatal(err)
	}
	return state.LastNumber
}

// asItWas is what every refusal keeps: Odoo was never stopped, and "current" and odoo.conf are byte for byte as
// before. It is called before the run; what it returns after it.
func (d *deploying) asItWas() func() {
	conf := d.read(odooConf)
	link, linkErr := os.Readlink(d.s.at(env41 + "/current"))
	from := len(d.calls)
	return func() {
		d.t.Helper()
		for _, call := range d.calls[from:] {
			f := strings.Fields(call)
			if f[0] == "systemctl" && slices.Contains([]string{"stop", "restart", "try-restart", "reload", "kill"}, f[1]) && slices.Contains(f, odoo) {
				d.t.Errorf("Odoo was touched: %s", call)
			}
		}
		if now := d.read(odooConf); now != conf {
			d.t.Errorf("odoo.conf changed: %q", now)
		}
		now, err := os.Readlink(d.s.at(env41 + "/current"))
		if now != link || (err == nil) != (linkErr == nil) {
			d.t.Errorf("current: %q %v, was %q %v", now, err, link, linkErr)
		}
	}
}

// refusedAtOnce: the order fails before it is taken. Nothing changes, run.json and its number neither.
func (d *deploying) refusedAtOnce(o *setup.Order, word string) {
	d.t.Helper()
	before, same := d.whole(), d.asItWas()
	if said := d.runs(o); said != "refused:"+word {
		d.t.Errorf("%q, want refused:%s", said, word)
	}
	same()
	if d.whole() != before {
		d.t.Error("something changed")
	}
	if d.asks != 0 {
		d.t.Error("the databases were asked for an order that does not count")
	}
}

// refusedAfter: the order is taken, and its number with it; its end is written down.
func (d *deploying) refusedAfter(o *setup.Order, word string) deploy.Result {
	d.t.Helper()
	var signed struct {
		Number      int64  `json:"number"`
		OperationID string `json:"operation_id"`
	}
	if err := json.Unmarshal([]byte(o.Statement), &signed); err != nil {
		d.t.Fatal(err)
	}
	same := d.asItWas()
	said, result := d.sends(runRequest(o))
	if said != "refused:"+word {
		d.t.Errorf("%q, want refused:%s", said, word)
	}
	same()
	r, there := d.runRecord()
	if !there || r.Phase != deploy.RunDone || r.Outcome != "refused" || r.Reason != word || r.Order != hashOf(o) || r.Operation != signed.OperationID || r.AcceptedAt == "" || r.ClosedAt != "" || r.OpenedAt != "" {
		d.t.Errorf("run.json: %v %+v", there, r)
	}
	if d.lastNumber() != signed.Number {
		d.t.Errorf("the number of the order is not used: %d", d.lastNumber())
	}
	return result
}
