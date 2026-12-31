package deploy

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const none = `{"change":null,"current":null,"last_number":0,"version":1}` + "\n"

// server is one environment on a disk of its own: its folder, and the folder with its state.
type server struct{ env, records string }

func newServer(t *testing.T) server {
	t.Helper()
	s := server{t.TempDir(), t.TempDir()}
	os.WriteFile(s.records+"/state.json", []byte(none), 0o600)
	return s
}

// place makes a finished release and returns its content number.
func (s server) place(t *testing.T, name string) string {
	t.Helper()
	at := s.env + "/releases/" + name
	os.MkdirAll(at+"/code", 0o755)
	os.Mkdir(at+"/python", 0o755)
	os.WriteFile(at+"/code/file", []byte(name), 0o644)
	sum := sha256.Sum256([]byte(name))
	n, err := statement.ContentNumber([]statement.File{{Path: "file", Type: "file", SHA256: hex.EncodeToString(sum[:])}})
	if err != nil {
		t.Fatal(err)
	}
	r := releases.Record{Version: 1, Name: name, Commit: strings.Repeat("a", 40), ContentNumber: n, Packages: []statement.Package{}}
	if err := os.WriteFile(at+"/release.json", []byte(r.Text()), 0o600); err != nil {
		t.Fatal(err)
	}
	return n
}

// open reads the state from the disk, as every start of the job does.
func (s server) open(t *testing.T) *Environment {
	t.Helper()
	folder, err1 := os.OpenRoot(s.env)
	records, err2 := os.OpenRoot(s.records)
	raw, err3 := os.ReadFile(s.records + "/state.json")
	state, err4 := ParseState(raw)
	for _, err := range []error{err1, err2, err3, err4} {
		if err != nil {
			t.Fatal(err)
		}
	}
	t.Cleanup(func() { folder.Close(); records.Close() })
	return &Environment{Folder: folder, Records: records, UID: os.Getuid(), State: state}
}

// orderFor is a verified order for a release as place makes it.
func orderFor(e *Environment, name, number string) statement.Statement {
	return statement.Statement{Kind: "deploy", Number: e.State.LastNumber + 1, Deploy: &statement.Deploy{Direction: "deploy",
		Release: statement.Release{Name: name, Commit: strings.Repeat("a", 40), ContentNumber: number}, Packages: []statement.Package{}}}
}

// change is what a run does with an order.
func change(e *Environment, name, number string) error {
	o := orderFor(e, name, number)
	if err := e.Accept(o); err != nil {
		return err
	}
	return e.Apply(o)
}

// saved is the state on the disk but for the numbers of orders, which a refused change uses up too.
func (s server) saved() string {
	raw, _ := os.ReadFile(s.records + "/state.json")
	return regexp.MustCompile(`"last_number":[0-9]+|,"used":\[[0-9,]*\]`).ReplaceAllString(string(raw), "")
}

func (s server) link() string {
	target, _ := os.Readlink(s.env + "/current")
	return target
}

// left names what a change must not leave behind. A state that was cut off half-written is written over by the next
// one, and nobody reads it.
func (s server) left() (names []string) {
	for dir, want := range map[string][]string{s.env: {"releases", "current"}, s.records: {"state.json", "state.json.new"}} {
		entries, _ := os.ReadDir(dir)
		for _, e := range entries {
			if !strings.Contains(strings.Join(want, " ")+" ", e.Name()+" ") {
				names = append(names, e.Name())
			}
		}
	}
	return names
}

func (s server) deploy(t *testing.T, name string) {
	t.Helper()
	e := s.open(t)
	if err := change(e, name, s.place(t, name)); err != nil {
		t.Fatal(err)
	}
	if err := e.Finish(); err != nil {
		t.Fatal(err)
	}
}

func current(e *Environment) string {
	if e.State.Current == nil {
		return ""
	}
	return e.State.Current.Name
}

func TestALinkIsChangedAndFinished(t *testing.T) {
	s := newServer(t)
	for _, name := range []string{"r1", "r2"} {
		s.deploy(t, name)
		if s.link() != "releases/"+name { // relative, so it is right inside a container too
			t.Errorf("the link is %q", s.link())
		}
		if e := s.open(t); current(e) != name || e.State.Change != nil || len(s.left()) > 0 {
			t.Errorf("after %s: %+v %v", name, e.State, s.left())
		}
	}
}

// Rule 5.
func TestALinkOnlyToAFinishedReleaseWithTheSignedNumber(t *testing.T) {
	s := newServer(t)
	s.deploy(t, "r1")
	number := s.place(t, "r2")
	before := s.saved()
	refused := func(what, name, number, code string) {
		t.Helper()
		err := change(s.open(t), name, number)
		after := s.saved()
		if err == nil || release.CodeOf(err) != code || s.link() != "releases/r1" || after != before || len(s.left()) > 0 {
			t.Errorf("%s: %v, link %s, state %s, left %v", what, err, s.link(), after, s.left())
		}
	}
	for _, name := range []string{"", ".", "..", "../42/releases/r2", "/etc", "r2/code", "r3"} {
		refused("the release "+name, name, number, "bad_release")
	}
	refused("another number", "r2", strings.Repeat("0", 64), "bad_release")
	refused("no number", "r2", "", "bad_release")
	os.Chmod(s.env+"/releases/r2/code/file", 0o666)
	refused("others can write", "r2", number, "bad_release")
	os.Chmod(s.env+"/releases/r2/code/file", 0o644)

	for what, target := range map[string]string{"absolute": s.env + "/releases/r1", "another release": "releases/r2", "outside": "../x"} {
		os.Remove(s.env + "/current")
		os.Symlink(target, s.env+"/current")
		if err := change(s.open(t), "r2", number); release.CodeOf(err) != "link_changed" || s.link() != target {
			t.Errorf("somebody changed the link, %s: %v %s", what, err, s.link())
		}
	}
	os.Remove(s.env + "/current")
	if err := change(s.open(t), "r2", number); release.CodeOf(err) != "link_changed" {
		t.Errorf("somebody took the link away: %v", err)
	}
	os.Mkdir(s.env+"/current", 0o755)
	if err := change(s.open(t), "r2", number); release.CodeOf(err) != "link_changed" {
		t.Errorf("a folder in place of the link: %v", err)
	}
}

func TestOneChangeAtATime(t *testing.T) {
	s := newServer(t)
	s.deploy(t, "r1")
	e := s.open(t)
	if err := e.Finish(); release.CodeOf(err) != "no_change" {
		t.Errorf("finished without a change: %v", err)
	}
	n2, n3 := s.place(t, "r2"), s.place(t, "r3")
	if err := change(e, "r2", n2); err != nil {
		t.Fatal(err)
	}
	if err := change(s.open(t), "r3", n3); release.CodeOf(err) != "unfinished" || s.link() != "releases/r2" {
		t.Errorf("a second change: %v", err)
	}
	os.Remove(s.env + "/current")
	if err := s.open(t).Finish(); release.CodeOf(err) != "link_changed" {
		t.Errorf("finished, and the link is gone: %v", err)
	}
}

// An order counts once: its number is on the disk before anything is changed for it, and going back does not free it.
func TestAnOrderIsAcceptedOnce(t *testing.T) {
	s := newServer(t)
	s.deploy(t, "r1")
	e := s.open(t)
	o := orderFor(e, "r2", s.place(t, "r2"))
	if err := e.Apply(o); release.CodeOf(err) != "not_accepted" || s.link() != "releases/r1" {
		t.Errorf("changed before the number was written: %v", err)
	}
	if err := e.Accept(o); err != nil || s.open(t).State.LastNumber != o.Number {
		t.Fatalf("%v, on the disk %d", err, s.open(t).State.LastNumber)
	}
	for _, n := range []int64{o.Number, o.Number - 1, 0, -1} {
		old := o
		old.Number = n
		if err := s.open(t).Accept(old); release.CodeOf(err) != "old_number" {
			t.Errorf("number %d after %d: %v", n, o.Number, err)
		}
	}
	if err := s.open(t).Apply(o); err != nil {
		t.Fatal(err)
	}
	next := o
	next.Number++
	if err := s.open(t).Accept(next); release.CodeOf(err) != "unfinished" {
		t.Errorf("accepted during a change: %v", err)
	}
	if err := s.open(t).Restore(); err != nil || s.open(t).State.LastNumber != o.Number || s.link() != "releases/r1" {
		t.Errorf("%v %+v", err, s.open(t).State)
	}
	for _, other := range []statement.Statement{next, {}, {Number: o.Number}} {
		if err := s.open(t).Apply(other); release.CodeOf(err) != "not_accepted" || s.link() != "releases/r1" {
			t.Errorf("another order than the accepted one: %v", err)
		}
	}
}

// What the record of the release says becomes what runs here, and the next order by rule is measured by it.
func TestTheReleaseIsTheOneOfTheOrder(t *testing.T) {
	number, other := strings.Repeat("1", 64), strings.Repeat("2", 64)
	enterprise := func(commit, n, version string) *statement.Enterprise {
		return &statement.Enterprise{Commit: strings.Repeat(commit, 40), ContentNumber: n, OdooVersion: version}
	}
	packages := []statement.Package{{File: "requests-2.31.0-py3-none-any.whl", SHA256: number}}
	s := newServer(t)
	s.deploy(t, "r1")
	content := s.place(t, "r2")
	os.WriteFile(s.env+"/releases/r2/python/file", []byte("r2"), 0o644) // the same file as in code/, so the same number
	r := releases.Record{Version: 1, Name: "r2", Commit: strings.Repeat("a", 40), ContentNumber: content, PythonNumber: &content, Packages: packages,
		Enterprise: enterprise("b", number, "20.0-20261215")}
	os.WriteFile(s.env+"/releases/r2/release.json", []byte(r.Text()), 0o600)
	try := func(change func(*statement.Deploy)) error {
		e := s.open(t)
		o := orderFor(e, "r2", content)
		o.Deploy.Packages, o.Deploy.Enterprise = slices.Clone(packages), enterprise("b", number, "20.0-20261215")
		change(o.Deploy)
		if err := e.Accept(o); err != nil {
			t.Fatal(err)
		}
		return e.Apply(o)
	}
	for what, change := range map[string]func(*statement.Deploy){
		"another commit":            func(d *statement.Deploy) { d.Release.Commit = strings.Repeat("c", 40) },
		"another content number":    func(d *statement.Deploy) { d.Release.ContentNumber = other },
		"no packages":               func(d *statement.Deploy) { d.Packages = []statement.Package{} },
		"another package":           func(d *statement.Deploy) { d.Packages[0].File = "requests-2.32.0-py3-none-any.whl" },
		"another file of a package": func(d *statement.Deploy) { d.Packages[0].SHA256 = other },
		"one package more": func(d *statement.Deploy) {
			d.Packages = append(d.Packages, statement.Package{File: "z-1-py3-none-any.whl", SHA256: other})
		},
		"no Enterprise":                 func(d *statement.Deploy) { d.Enterprise = nil },
		"another commit of Enterprise":  func(d *statement.Deploy) { d.Enterprise.Commit = strings.Repeat("c", 40) },
		"another content of Enterprise": func(d *statement.Deploy) { d.Enterprise.ContentNumber = other },
	} {
		if err := try(change); release.CodeOf(err) != "bad_release" || s.link() != "releases/r1" || s.open(t).State.Change != nil {
			t.Errorf("%s: %v, link %s", what, err, s.link())
		}
	}
	// Odoo was renewed after the release was placed. That the order names the Odoo that runs, Verify has checked.
	if err := try(func(d *statement.Deploy) { d.Enterprise.OdooVersion = "20.0-20270101" }); err != nil || s.link() != "releases/r2" {
		t.Errorf("%v %s", err, s.link())
	}
	if err := s.open(t).Restore(); err != nil {
		t.Fatal(err)
	}
	r.Packages, r.PythonNumber, r.Enterprise = []statement.Package{}, nil, enterprise("b", number, "20.0-20261215")
	os.Remove(s.env + "/releases/r2/python/file")
	os.WriteFile(s.env+"/releases/r2/release.json", []byte(r.Text()), 0o600)
	if err := try(func(d *statement.Deploy) { d.Packages, d.Enterprise = []statement.Package{}, nil }); release.CodeOf(err) != "bad_release" {
		t.Errorf("an Enterprise that the order does not name: %v", err)
	}
}

// After a power cut the link never leads to files that were only in memory.
func TestTheFilesAreOnTheDiskBeforeTheLinkMoves(t *testing.T) {
	s := newServer(t)
	s.deploy(t, "r1")
	n := s.place(t, "r2")
	before := s.saved()
	e := s.open(t)
	called := false
	e.sync = func() error {
		called = true
		if s.link() != "releases/r1" || s.saved() != before {
			t.Error("the change began before the files were on the disk")
		}
		return unix.EIO
	}
	if err := change(e, "r2", n); release.CodeOf(err) != "cannot_write" || !called || s.link() != "releases/r1" || s.saved() != before {
		t.Errorf("%v, asked %t, link %s", err, called, s.link())
	}
}

func TestOneHoldsTheLock(t *testing.T) {
	s := newServer(t)
	records, _ := os.OpenRoot(s.records)
	defer records.Close()
	held, err := Lock(records, 0)
	if err != nil {
		t.Fatal(err)
	}
	began := time.Now()
	if _, err := Lock(records, 0); release.CodeOf(err) != "locked" || time.Since(began) > time.Second {
		t.Errorf("a second one: %v after %s", err, time.Since(began))
	}
	time.AfterFunc(100*time.Millisecond, func() { held.Close() })
	again, err := Lock(records, 30*time.Second)
	if err != nil {
		t.Fatalf("it does not wait: %v", err)
	}
	again.Close()
	os.Remove(s.records + "/lock")
	os.Symlink("state.json", s.records+"/lock") // the state is a new file after each write: that lock would hold nobody
	if _, err := Lock(records, 0); err == nil {
		t.Error("a link in place of the lock")
	}
}

// Rule 7. Nothing here knows of an order or a time: what is put back stands in the state.
func TestRestorePutsBackExactlyWhatWasReplaced(t *testing.T) {
	s := newServer(t)
	for _, was := range []string{"", "r1"} { // the first deploy replaces nothing: then no link stays
		if was != "" {
			s.deploy(t, was)
		}
		before, link := s.saved(), s.link()
		if err := change(s.open(t), "r2", s.place(t, "r2")); err != nil || s.link() != "releases/r2" {
			t.Fatal(err, s.link())
		}
		for range 2 { // the second time there is nothing left to do
			if err := s.open(t).Restore(); err != nil {
				t.Fatal(err)
			}
			after := s.saved()
			if _, err := os.Lstat(s.env + "/current"); s.link() != link || (err == nil) != (was != "") || after != before || len(s.left()) > 0 {
				t.Errorf("after %q: link %q, %s, %v", was, s.link(), after, s.left())
			}
		}
	}
	info, _ := os.Stat(s.records + "/state.json")
	if err := s.open(t).Restore(); err != nil {
		t.Fatal(err)
	}
	if now, _ := os.Stat(s.records + "/state.json"); !os.SameFile(info, now) {
		t.Error("nothing to repair, and the state was written")
	}
}

// Rule 6: the process ends, without a chance to clean up, at each step in turn; then the job starts again. Killed
// says at which step; the child is this test, told so by its environment.
func TestKilledAtEveryStep(t *testing.T) {
	if at := os.Getenv("DIE_AT"); at != "" {
		s := server{os.Getenv("ENV"), os.Getenv("RECORDS")}
		e := s.open(t)
		steps, _ := strconv.Atoi(at)
		e.step = func() {
			if steps--; steps == 0 {
				os.Exit(9)
			}
		}
		if os.Getenv("WHAT") == "restore" {
			e.Restore()
			return
		}
		if change(e, "r2", os.Getenv("NUMBER")) != nil || e.Finish() != nil {
			t.Fatal("not applied")
		}
		return
	}
	run := func(s server, what, number string, at int) (died bool) {
		cmd := exec.Command(os.Args[0], "-test.run=^TestKilledAtEveryStep$")
		cmd.Env = append(os.Environ(), "DIE_AT="+strconv.Itoa(at), "ENV="+s.env, "RECORDS="+s.records, "NUMBER="+number, "WHAT="+what)
		out, err := cmd.CombinedOutput()
		if err != nil && cmd.ProcessState.ExitCode() != 9 {
			t.Fatal(string(out))
		}
		return err != nil
	}
	whole := func(what string, s server, old string) string {
		t.Helper()
		e := s.open(t)
		if err := e.Restore(); err != nil {
			t.Fatalf("%s: %v", what, err)
		}
		now := current(s.open(t))
		target := ""
		if now != "" {
			target = "releases/" + now
		}
		if s.link() != target || now != old && now != "r2" || s.open(t).State.Change != nil || len(s.left()) > 0 {
			t.Errorf("%s: link %q, state %q, left %v", what, s.link(), now, s.left())
		}
		return now
	}
	for _, old := range []string{"", "r1"} {
		seen := map[string]bool{}
		steps := 1
		for ; ; steps++ {
			s := newServer(t)
			if old != "" {
				s.deploy(t, old)
			}
			died := run(s, "apply", s.place(t, "r2"), steps)
			seen[whole(fmt.Sprintf("from %q, killed at step %d", old, steps), s, old)] = true
			if !died {
				break
			}
		}
		if steps < 6 || !seen[old] || !seen["r2"] {
			t.Errorf("from %q: %d steps, ends %v", old, steps, seen)
		}
		for steps = 1; ; steps++ { // the repair itself is killed
			s := newServer(t)
			if old != "" {
				s.deploy(t, old)
			}
			if err := change(s.open(t), "r2", s.place(t, "r2")); err != nil {
				t.Fatal(err)
			}
			died := run(s, "restore", "", steps)
			if now := whole(fmt.Sprintf("the repair to %q, killed at step %d", old, steps), s, old); now != old {
				t.Errorf("repaired to %q", now)
			}
			if !died {
				break
			}
		}
	}
}

// Rule 8, with a folder that takes no new file in place of a full disk; the full disk is in the acceptance tests.
func TestNothingCanBeWritten(t *testing.T) {
	s := newServer(t)
	s.deploy(t, "r1")
	n := s.place(t, "r2")
	e := s.open(t)
	o := orderFor(e, "r2", n)
	e.write = func(text string) error { return unix.ENOSPC }
	before, _ := os.ReadFile(s.records + "/state.json")
	if err := e.Accept(o); release.CodeOf(err) != "disk_full" || e.State.LastNumber == o.Number {
		t.Errorf("accepted: %v %+v", err, e.State)
	}
	if after, _ := os.ReadFile(s.records + "/state.json"); string(after) != string(before) {
		t.Errorf("%s", after)
	}
	e.write = nil
	if err := e.Accept(o); err != nil {
		t.Fatal(err)
	}
	before, _ = os.ReadFile(s.records + "/state.json")
	e.write = func(text string) error { return unix.ENOSPC }
	if err := e.Apply(o); release.CodeOf(err) != "disk_full" || s.link() != "releases/r1" {
		t.Errorf("%v %s", err, s.link())
	}
	if after, _ := os.ReadFile(s.records + "/state.json"); string(after) != string(before) {
		t.Errorf("%s", after)
	}
	// Full only when the new state is written, after the link: the caller puts back what was there.
	e = s.open(t)
	if err := change(e, "r2", n); err != nil {
		t.Fatal(err)
	}
	e.write = func(text string) error { return unix.ENOSPC }
	if err := e.Finish(); release.CodeOf(err) != "disk_full" || current(e) != "r1" {
		t.Errorf("%v", err)
	}
	e.write = nil
	if err := e.Restore(); err != nil || s.link() != "releases/r1" || current(s.open(t)) != "r1" {
		t.Errorf("%v %s", err, s.link())
	}
}

// The release runs and the state says so: that something of the change cannot be taken away makes no failed deploy.
func TestWhatIsLeftOfAChangeFailsNothing(t *testing.T) {
	s := newServer(t)
	e := s.open(t)
	if err := change(e, "r1", s.place(t, "r1")); err != nil {
		t.Fatal(err)
	}
	left := s.records + "/" + savedFile
	os.MkdirAll(left+"/x", 0o755)
	if err := e.Finish(); err != nil || current(e) != "r1" || current(s.open(t)) != "r1" {
		t.Errorf("%v", err)
	}
	os.RemoveAll(left + "/x")
	if err := s.open(t).Restore(); err != nil { // the next start takes it away
		t.Error(err)
	}
	if _, err := os.Lstat(left); err == nil {
		t.Error("it is still there")
	}
}

// Rule 12: one form, every field written, "none yet" too.
func TestTheStateHasOneForm(t *testing.T) {
	s := newServer(t)
	s.deploy(t, "r1")
	if err := change(s.open(t), "r2", s.place(t, "r2")); err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(s.records + "/state.json")
	full := string(raw)
	if !strings.Contains(full, `"change":{`) || !strings.Contains(full, `"current":{`) {
		t.Fatal(full)
	}
	if NoState().Text() != none {
		t.Errorf("none yet: %s", NoState().Text())
	}
	for what, c := range map[string][3]string{
		"no change":          {none, `"change":null,`, ``},
		"no current":         {none, `"current":null,`, ``},
		"no last number":     {none, `"last_number":0,`, ``},
		"no version":         {none, `,"version":1`, ``},
		"unknown field":      {none, `{"change"`, `{"a":1,"change"`},
		"twice":              {none, `"last_number":0`, `"last_number":5,"last_number":0`},
		"a number in text":   {none, `"last_number":0`, `"last_number":"0"`},
		"a negative number":  {none, `"last_number":0`, `"last_number":-1`},
		"a fraction":         {none, `"last_number":0`, `"last_number":0.5`},
		"null":               {none, `"last_number":0`, `"last_number":null`},
		"another version":    {none, `"version":1`, `"version":2`},
		"cut off":            {none, `1}` + "\n", ``},
		"packages missing":   {full, `"packages":[],`, ``},
		"packages null":      {full, `"packages":[]`, `"packages":null`},
		"enterprise missing": {full, `,"enterprise":null`, ``},
		"a bad name":         {full, `"name":"r1"`, `"name":"../r1"`},
		"an unknown phase":   {full, `"phase":"link"`, `"phase":"x"`},
		"no phase":           {full, `,"phase":"link"`, ``},
	} {
		changed := strings.Replace(c[0], c[1], c[2], 1)
		if changed == c[0] {
			t.Fatalf("%s: there is no %s in %s", what, c[1], c[0])
		}
		if _, err := ParseState([]byte(changed)); err == nil {
			t.Errorf("%s: accepted", what)
		}
	}
	for _, text := range []string{"", "null", "{}", none + none} {
		if _, err := ParseState([]byte(text)); err == nil {
			t.Errorf("%q: accepted", text)
		}
	}
}

// Rule 11: nothing that SHISO or the agent can ask for reaches a change. The job's own repair, in run.go or
// closing.go, may call Restore, and Finish for a run that was opened.
func TestNothingReachesAChange(t *testing.T) {
	calls := map[string][]string{}
	files := 0
	const change, repair = "../../../internal/jobs/deploy/link.go", "../../../internal/jobs/run.go"
	filepath.Walk("../../..", func(path string, _ os.FileInfo, _ error) error {
		if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		files++
		text, _ := os.ReadFile(path)
		for _, call := range []string{".Accept(", ".Apply(", ".Finish(", ".Restore("} {
			for range strings.Count(string(text), call) {
				calls[call] = append(calls[call], filepath.ToSlash(path))
			}
		}
		return nil
	})
	if files < 100 {
		t.Fatalf("only %d files looked at", files)
	}
	const closing = "../../../internal/jobs/closing.go"
	repaired := func(path string) bool { return path == repair || path == closing }
	if !slices.ContainsFunc(calls[".Restore("], repaired) {
		t.Error("the repair puts nothing back")
	}
	for _, call := range []string{".Finish(", ".Restore("} {
		calls[call] = slices.DeleteFunc(calls[call], repaired)
	}
	// Two sockets and the journal of the tasks have an Accept, the program's own update an Apply, and the journal a Finish.
	// A run of a signed deploy order takes it (runorder.go). Every other call is a new way in.
	engine, run, update := "../../../internal/taskrun/engine.go", "../../../internal/jobs/runorder.go", "../../../internal/update/apply.go"
	want := map[string][]string{".Accept(": {"../../../internal/helper/server.go", run, "../../../internal/jobs/secrets/secrets.go", engine}, ".Apply(": {update, update}, ".Finish(": {engine, engine}, ".Restore(": {change}}
	if fmt.Sprint(calls) != fmt.Sprint(want) {
		t.Errorf("called in %v, want %v", calls, want)
	}
}
