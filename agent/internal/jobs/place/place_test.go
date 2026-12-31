package place

// The environment is a folder of the test's own user, who stands for root and for the fetch user at once.

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	commit = "1111111111111111111111111111111111111111"
	id     = "0123456789abcdef0123456789abcdef"
)

type rig struct {
	t    *testing.T
	root string
	job  Job
}

func ok(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func newRig(t *testing.T) *rig {
	t.Helper()
	root := t.TempDir()
	t.Cleanup(func() { // the releases cannot be written
		filepath.WalkDir(root, func(p string, d fs.DirEntry, _ error) error {
			if d != nil && d.IsDir() {
				os.Chmod(p, 0o700)
			}
			return nil
		})
	})
	g := &rig{t: t, root: root}
	for _, dir := range []string{"request", "records", "env/releases", "store/ready"} {
		ok(t, os.MkdirAll(root+"/"+dir, 0o755))
		ok(t, os.Chmod(root+"/"+dir, 0o755))
	}
	ok(t, os.Chmod(root+"/env", 0o755))
	ok(t, os.Chmod(root+"/store", 0o700))
	open := func(dir string) *os.Root {
		r, err := os.OpenRoot(root + "/" + dir)
		ok(t, err)
		t.Cleanup(func() { r.Close() })
		return r
	}
	g.job = Job{Environment: 41, Request: open("request"), Records: open("records"), Folder: open("env"), Store: open("store"), UID: os.Getuid()}
	g.write("records/state.json", deploy.NoState().Text())
	g.write("records/lock", "")
	g.write("records/inuse.json", inUse(nil))
	return g
}

func (g *rig) write(path, text string) {
	g.t.Helper()
	ok(g.t, os.MkdirAll(filepath.Dir(g.root+"/"+path), 0o700))
	ok(g.t, os.WriteFile(g.root+"/"+path, []byte(text), 0o600))
}

func (g *rig) code(c, path string) string { return g.root + "/store/ready/" + c + "/code/" + path }

// fetched writes a version as the fetch job does: files of 0600, programs of 0700. "->x" is a link to x, a "!" in
// front of the text a program.
func (g *rig) fetched(c string, files map[string]string) string {
	g.t.Helper()
	var all []statement.File
	for path, text := range files {
		ok(g.t, os.MkdirAll(filepath.Dir(g.code(c, path)), 0o700))
		f := statement.File{Path: path, Type: "file"}
		if target, link := strings.CutPrefix(text, "->"); link {
			ok(g.t, os.Symlink(target, g.code(c, path)))
			f.Type, text = "link", target
		} else {
			mode := os.FileMode(0o600)
			if rest, program := strings.CutPrefix(text, "!"); program {
				f.Type, text, mode = "program", rest, 0o700
			}
			ok(g.t, os.WriteFile(g.code(c, path), []byte(text), mode))
		}
		f.SHA256 = fmt.Sprintf("%x", sha256.Sum256([]byte(text)))
		all = append(all, f)
	}
	g.write("store/ready/"+c+"/fetched.json", "{}")
	number, err := statement.ContentNumber(all)
	ok(g.t, err)
	return number
}

var plain = map[string]string{"sale_x/__manifest__.py": "{}", "sale_x/__init__.py": "", "sale_x/run.sh": "!#!/bin/sh\n"}

type answer struct {
	result, reason, folder string
	releases               []string
	exit                   int
}

func (g *rig) ask(r Request) answer {
	g.t.Helper()
	g.write("request/request.json", r.Text())
	return g.run()
}

func (g *rig) run() answer {
	g.t.Helper()
	var out bytes.Buffer
	job := g.job
	job.Out = &out
	a := answer{exit: job.Run(context.Background())}
	gather := deploy.Gather{ID: id}
	for line := range strings.Lines(out.String()) {
		ended, err := gather.Add(strings.TrimSuffix(line, "\n"))
		if err != nil {
			a.reason = err.Error()
			return a
		}
		if ended {
			one := func(k string) string { return strings.Join(gather.Result[k], ",") }
			a.result, a.reason, a.folder, a.releases = one("result"), one("reason"), one("folder"), gather.Result["releases"]
		}
	}
	return a
}

func request(name, c, number string, keep ...string) Request {
	return Request{ID: id, Environment: 41, Release: name, Commit: c, ContentNumber: number, Keep: append([]string{}, keep...)}
}

// place fetches and places a small version with a commit of its own.
func (g *rig) place(n int, keep ...string) (string, answer) {
	g.t.Helper()
	c := fmt.Sprintf("%040x", n)
	number := g.fetched(c, map[string]string{"a": fmt.Sprint(n)})
	return c, g.ask(request(c, c, number, keep...))
}

func (g *rig) there() []string {
	g.t.Helper()
	entries, err := os.ReadDir(g.root + "/env/releases")
	ok(g.t, err)
	names := []string{}
	for _, e := range entries {
		names = append(names, e.Name())
	}
	return names
}

// state is everything below the environment and its records, to see that nothing changed.
func (g *rig) state() string {
	var b strings.Builder
	for _, dir := range []string{"env", "records"} {
		filepath.WalkDir(g.root+"/"+dir, func(p string, d fs.DirEntry, _ error) error {
			info, _ := d.Info()
			fmt.Fprintln(&b, p, info.Mode(), info.Size(), info.ModTime().UnixNano())
			return nil
		})
	}
	return b.String()
}

func want(t *testing.T, a answer, result, reason string) {
	t.Helper()
	if a.result != result || a.reason != reason {
		t.Fatalf("got %q %q %q, want %q %q", a.result, a.reason, a.folder, result, reason)
	}
}

func Test8And11TheReleaseIsTheCommitByteForByteAndNobodyCanWriteIt(t *testing.T) {
	g := newRig(t)
	files := map[string]string{"sale_x/__manifest__.py": "{}", "sale_x/__init__.py": "", "sale_x/run.sh": "!#!/bin/sh\r\n",
		".gitattributes": "* text eol=crlf\n", "a/b/c.txt": "$Id$\n", "setup/sale_x/odoo/addons/sale_x": "->../../../../sale_x"}
	number := g.fetched(commit, files)
	a := g.ask(request(commit, commit, number))
	want(t, a, Placed, "")
	if !slices.Equal(a.releases, []string{commit}) || a.exit != 0 {
		t.Fatal(a)
	}
	env, err := os.OpenRoot(g.root + "/env")
	ok(t, err)
	defer env.Close()
	record, err := releases.Check(context.Background(), env, commit, os.Getuid()) // the deploy job's own look
	ok(t, err)
	if record.ContentNumber != number {
		t.Fatal(record)
	}
	release := g.root + "/env/releases/" + commit
	ok(t, filepath.WalkDir(release, func(p string, d fs.DirEntry, _ error) error {
		info, err := d.Info()
		ok(t, err)
		mode, wanted := info.Mode(), fs.FileMode(0o444)
		switch {
		case mode&fs.ModeSymlink != 0:
			return nil
		case d.IsDir():
			wanted = 0o555
		case strings.HasSuffix(p, "release.json"):
			wanted = 0o600
		case strings.HasSuffix(p, "run.sh"):
			wanted = 0o555
		}
		if mode.Perm() != wanted || mode&(fs.ModeSetuid|fs.ModeSetgid|fs.ModeSticky) != 0 {
			t.Error(p, mode)
		}
		return nil
	}))
	for path, text := range files {
		if strings.HasPrefix(text, "->") {
			continue
		}
		got, err := os.ReadFile(release + "/code/" + path)
		ok(t, err)
		if string(got) != strings.TrimPrefix(text, "!") {
			t.Error(path, string(got))
		}
	}
}

func Test8WhatIsNotTheCommitIsNotPlaced(t *testing.T) {
	for name, c := range map[string]struct {
		change func(g *rig)
		reason string
	}{
		"a changed byte":  {func(g *rig) { g.write("store/ready/"+commit+"/code/sale_x/__manifest__.py", "{ }") }, contentNumber},
		"an extra file":   {func(g *rig) { g.write("store/ready/"+commit+"/code/sale_x/more.py", "") }, contentNumber},
		"a program bit":   {func(g *rig) { ok(g.t, os.Chmod(g.code(commit, "sale_x/__init__.py"), 0o700)) }, contentNumber},
		"a .git folder":   {func(g *rig) { g.write("store/ready/"+commit+"/code/sale_x/.GIT/config", "x") }, badTree},
		"an empty folder": {func(g *rig) { ok(g.t, os.Mkdir(g.code(commit, "empty"), 0o700)) }, badTree},
		"a second name": {func(g *rig) {
			g.write("secret", "of somebody else")
			ok(g.t, os.Link(g.root+"/secret", g.code(commit, "sale_x/secret")))
		}, badTree},
		"a pipe":           {func(g *rig) { ok(g.t, syscall.Mkfifo(g.code(commit, "pipe"), 0o600)) }, badTree},
		"setuid":           {func(g *rig) { ok(g.t, os.Chmod(g.code(commit, "sale_x/run.sh"), 0o700|os.ModeSetuid)) }, badTree},
		"a link out":       {func(g *rig) { ok(g.t, os.Symlink("../../x", g.code(commit, "sale_x/out"))) }, badLink},
		"an absolute link": {func(g *rig) { ok(g.t, os.Symlink("/etc/shadow", g.code(commit, "out"))) }, badLink},
		"a loop":           {func(g *rig) { ok(g.t, os.Symlink("loop", g.code(commit, "loop"))) }, badLink},
		"a link out by a link": {func(g *rig) {
			ok(g.t, os.MkdirAll(g.code(commit, "deep/a/b"), 0o700))
			ok(g.t, os.Symlink("../../..", g.code(commit, "deep/a/b/s")))
			ok(g.t, os.Symlink("deep/a/b/s/..", g.code(commit, "t")))
		}, badLink},
		"a folder that is a link": {func(g *rig) {
			ok(g.t, os.RemoveAll(g.root+"/store/ready/"+commit+"/code"))
			ok(g.t, os.Symlink(g.root+"/records", g.root+"/store/ready/"+commit+"/code"))
		}, notFetched},
		"no record": {func(g *rig) { ok(g.t, os.Remove(g.root+"/store/ready/"+commit+"/fetched.json")) }, notFetched},
		"a module too deep": {func(g *rig) {
			g.write("store/ready/"+commit+"/code/a/b/c/mod/__manifest__.py", "{}")
			g.write("store/ready/"+commit+"/code/a/b/c/mod/__init__.py", "")
		}, moduleTooDeep},
	} {
		t.Run(name, func(t *testing.T) {
			g := newRig(t)
			number := g.fetched(commit, plain)
			c.change(g)
			a := g.ask(request(commit, commit, number))
			want(t, a, Refused, c.reason)
			if got := g.there(); len(got) != 0 {
				t.Fatal("left", got)
			}
		})
	}
}

func Test8WhatLiesInsideAModuleMayBeDeep(t *testing.T) {
	g := newRig(t)
	number := g.fetched(commit, map[string]string{"o/r/mod/__manifest__.py": "{}", "o/r/mod/__init__.py": "",
		"o/r/mod/tests/data/inner/__manifest__.py": "{}", "o/r/mod/tests/data/inner/__init__.py": ""})
	want(t, g.ask(request(commit, commit, number)), Placed, "")
}

func Test8AFileThatChangesWhileItIsCopied(t *testing.T) {
	g := newRig(t)
	number := g.fetched(commit, plain)
	g.job.step = func(at string) {
		if at == "copy sale_x/__manifest__.py" {
			g.write("store/ready/"+commit+"/code/sale_x/__manifest__.py", "{'x': 1}")
		}
	}
	want(t, g.ask(request(commit, commit, number)), Refused, badTree) // it grew
	if len(g.there()) != 0 {
		t.Fatal(g.there())
	}
}

func Test8TheFetchJobDropsTheVersionWhileItIsCopied(t *testing.T) {
	g := newRig(t)
	number := g.fetched(commit, plain)
	g.job.step = func(at string) {
		if strings.HasPrefix(at, "copy ") {
			os.RemoveAll(g.root + "/store/ready/" + commit)
		}
	}
	if a := g.ask(request(commit, commit, number)); a.result != Refused || len(g.there()) != 0 {
		t.Fatal(a, g.there())
	}
}

func Test26ALockedEnvironmentOrAnUnfinishedRunIsRefusedAndNothingChanges(t *testing.T) {
	g := newRig(t)
	number := g.fetched(commit, plain)
	g.write("env/releases/.placing/left", "")
	g.write("env/releases/old/release.json", "")
	other := func(name string) (undo func()) {
		switch name {
		case locked:
			held, err := deploy.Lock(g.job.Records, 0)
			ok(t, err)
			return func() { held.Close() }
		case unfinished:
			s := deploy.NoState()
			s.Change = &deploy.Change{New: releases.Record{Version: 1, Name: "n", Commit: commit, ContentNumber: number, Packages: []statement.Package{}}, Phase: "link"}
			g.write("records/state.json", s.Text())
			return func() { g.write("records/state.json", deploy.NoState().Text()) }
		case badState:
			ok(t, os.Remove(g.root+"/records/lock"))
			ok(t, os.Symlink("state.json", g.root+"/records/lock"))
			return func() { ok(t, os.Remove(g.root+"/records/lock")); g.write("records/lock", "") }
		}
		return nil
	}
	for _, reason := range []string{locked, unfinished, badState} {
		undo := other(reason)
		before := g.state()
		a := g.ask(request(commit, commit, number))
		want(t, a, Refused, reason)
		if a.releases != nil || g.state() != before {
			t.Fatal(reason, a.releases, g.state())
		}
		undo()
	}
}

func Test26TwoAtOnceOneRuns(t *testing.T) {
	g := newRig(t)
	number := g.fetched(commit, plain)
	inside, release := make(chan struct{}), make(chan struct{})
	var once sync.Once
	g.job.step = func(string) {
		once.Do(func() {
			close(inside)
			<-release
		})
	}
	first := make(chan answer)
	g.write("request/request.json", request(commit, commit, number).Text())
	go func() { first <- g.run() }()
	<-inside
	g.job.step = nil
	want(t, g.run(), Refused, locked)
	close(release)
	want(t, <-first, Placed, "")
}

func Test13AKillAtEachStepLeavesNoHalfReleaseAndTheNextRunCleans(t *testing.T) {
	for _, at := range []string{"copy sale_x/__init__.py", "copy sale_x/run.sh", "rename", "removing"} {
		g := newRig(t)
		old, a := g.place(1)
		want(t, a, Placed, "")
		number := g.fetched(commit, plain)
		keep := []string{old}
		if at == "removing" { // there is something to remove only when it is not held
			keep = nil
		}
		g.job.step = func(where string) {
			if where == at {
				panic("killed")
			}
		}
		func() {
			defer func() {
				if recover() == nil {
					t.Fatal("not killed at", at)
				}
			}()
			g.ask(request(commit, commit, number, keep...))
		}()
		if slices.Contains(g.there(), commit) {
			t.Fatal(at, "left the release")
		}
		g.job.step = nil
		want(t, g.ask(request(commit, commit, number)), Placed, "")
		if got := g.there(); !slices.Equal(got, []string{commit}) {
			t.Fatal(at, got)
		}
	}
}

func Test18WhatIsHeldOrRunsStaysAndTheRestGoes(t *testing.T) {
	g := newRig(t)
	var names []string
	for n := range 4 {
		c, a := g.place(n+1, names...)
		want(t, a, Placed, "")
		names = append(names, c)
	}
	linked, running, held, released := names[0], names[1], names[2], names[3]
	ok(t, os.Symlink("releases/"+linked, g.root+"/env/current"))
	s := deploy.NoState()
	s.Current = &releases.Record{Version: 1, Name: running, Commit: running, ContentNumber: strings.Repeat("a", 64), Packages: []statement.Package{}}
	g.write("records/state.json", s.Text())
	c, a := g.place(5, held)
	want(t, a, Placed, "")
	wanted := []string{linked, running, held, c}
	slices.Sort(wanted)
	if !slices.Equal(a.releases, wanted) || !slices.Equal(g.there(), wanted) {
		t.Fatal(released, a.releases, g.there())
	}
}

func Test18ALinkThatNoDeployMadeRemovesNothing(t *testing.T) {
	g := newRig(t)
	old, _ := g.place(1)
	ok(t, os.Symlink("/somewhere", g.root+"/env/current"))
	_, a := g.place(2)
	want(t, a, Refused, linkChanged)
	if !slices.Equal(g.there(), []string{old}) {
		t.Fatal(g.there())
	}
}

func Test25AReleaseThatIsThereIsNotTouchedAndNothingGoes(t *testing.T) {
	g := newRig(t)
	first, _ := g.place(1)
	number := g.fetched(commit, plain)
	want(t, g.ask(request(commit, commit, number, first)), Placed, "")
	before := g.state()
	want(t, g.ask(request(commit, commit, number)), AlreadyThere, "")
	want(t, g.ask(request(commit, commit, strings.Repeat("a", 64))), Refused, nameTaken)
	if g.state() != before {
		t.Fatal(g.state())
	}
}

func Test23ManyRequestsHoldTheLimitsAndTheReserve(t *testing.T) {
	g := newRig(t)
	var names []string
	for n := range 1000 {
		c, a := g.place(n+1, names...)
		if n < releases.Most {
			want(t, a, Placed, "")
			names = append(names, c)
		} else {
			want(t, a, Refused, tooManyReleases)
		}
	}
	if len(g.there()) != releases.Most {
		t.Fatal(len(g.there()))
	}
	_, a := g.place(2000) // nothing held: all of them make room
	want(t, a, Placed, "")
	if len(g.there()) != 1 {
		t.Fatal(g.there())
	}
}

func Test23TheSizeAndTheFreeSpace(t *testing.T) {
	g := newRig(t)
	number := g.fetched(commit, map[string]string{"big": strings.Repeat("x", 100_000)})
	g.job.most = 50_000
	want(t, g.ask(request(commit, commit, number)), Refused, versionSize)
	g.job.most, g.job.free = 0, 100
	want(t, g.ask(request(commit, commit, number)), Refused, diskFull)
	if len(g.there()) != 0 {
		t.Fatal(g.there())
	}
}

func TestARequestThatIsNoRequest(t *testing.T) {
	g := newRig(t)
	number := g.fetched(commit, plain)
	good := request(commit, commit, number)
	for name, text := range map[string]string{
		"another field": strings.Replace(good.Text(), `"keep"`, `"more":1,"keep"`, 1),
		"a path":        request("../x", commit, number).Text(),
		"a dot":         request(".placing", commit, number).Text(),
		"another name":  request("current", commit, number).Text(),
		"a kept path":   request(commit, commit, number, "a/b").Text(),
		"too long":      good.Text() + strings.Repeat(" ", 128<<10),
	} {
		g.write("request/request.json", text)
		if a := g.run(); a.exit != 1 || a.result != "" || len(g.there()) != 0 {
			t.Fatal(name, a)
		}
	}
	other := good
	other.Environment = 42
	want(t, g.ask(other), Refused, badRequest)
	ok(t, os.Remove(g.root+"/request/request.json"))
	g.write("secret", good.Text())
	ok(t, os.Symlink("../secret", g.root+"/request/request.json"))
	if a := g.run(); a.result != "" {
		t.Fatal(a)
	}
}

// The links of one version cost the check a bounded number of steps together: each of these sets is under the limits for
// links, and without that budget it takes hours. Ordinary links, as many as may be, pass.
func TestLinksThatCostTooMuchAreRefusedInSeconds(t *testing.T) {
	chain := func(part string, hops int) map[string]string {
		links := map[string]string{}
		for i := range hops {
			links[fmt.Sprintf("c%d", i)] = strings.Repeat(part, 4000/len(part)) + fmt.Sprintf("c%d", i+1)
		}
		for i := range releases.MostLinks - hops {
			links[fmt.Sprintf("l%d", i)] = "c0"
		}
		return links
	}
	ordinary := map[string]string{}
	for i := range releases.MostLinks {
		ordinary[fmt.Sprintf("addons/group/module_%d/link", i)] = "../../../lib/python/shared/static/src/js/widgets/file.js"
	}
	for name, c := range map[string]struct {
		links map[string]string
		want  error
	}{
		"there and back": {chain(strings.Repeat("a/", 400)+strings.Repeat("../", 400), 38), errTangled},
		"ever deeper":    {chain("a/", 38), errTangled},
		"ordinary":       {ordinary, nil},
	} {
		start := time.Now()
		err := checkLinks(c.links)
		if took := time.Since(start); took > 10*time.Second {
			t.Errorf("%s: %s", name, took)
		}
		if !errors.Is(err, c.want) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// A run that is ended from outside takes its half copy away and says nothing: systemd then says why it ended.
func TestAnEndFromOutsideLeavesNoAnswerAndNoHalfRelease(t *testing.T) {
	g := newRig(t)
	number := g.fetched(commit, plain)
	ctx, stop := context.WithCancel(context.Background())
	g.job.step = func(string) { stop() }
	var out bytes.Buffer
	g.job.Out = &out
	g.write("request/request.json", request(commit, commit, number).Text())
	if exit := g.job.Run(ctx); exit != 1 || strings.Contains(out.String(), Refused) || len(g.there()) != 0 {
		t.Errorf("exit %d, %v, %s", exit, g.there(), out.String())
	}
}
