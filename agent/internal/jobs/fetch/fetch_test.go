package fetch

import (
	"context"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"
)

// The bytes that Git has are the bytes on the disk, whatever the repository asks a checkout to change.
func TestTheFilesOfACommitWithItsSubmodules(t *testing.T) {
	g := newRig(t)
	main, module, public := newRepo(t, "main"), newRepo(t, "module"), newRepo(t, "public")
	inner := module.commit("", map[string]string{"stock/__init__.py": "stock"})
	open := public.commit("", map[string]string{"web/__init__.py": "web", ".gitmodules": section("unused", "x", "https://localhost/x")})
	ok(t, os.WriteFile(main.work+"/run.sh", []byte("#!/bin/sh\n"), 0o755))
	ok(t, os.Symlink("run.sh", main.work+"/link"))
	ok(t, os.MkdirAll(main.work+"/sale", 0o755))
	files := map[string]string{
		".gitattributes":   "*.txt eol=crlf\nhidden export-ignore\n*.py ident\n",
		".gitmodules":      section("one", "OCA/module", strings.Replace(module.ssh(), ".git", "", 1)) + section("two", "OCA/public", public.https()),
		"a.txt":            "one\ntwo\n",
		"hidden":           "still there",
		"sale/__init__.py": "# $Id$\n",
		"sale/größe\t.csv": "\x00\xff\r\n",
		"empty":            "",
	}
	for name, text := range files {
		ok(t, os.WriteFile(main.work+"/"+name, []byte(text), 0o644))
	}
	main.git("add", "-A", "-f")
	main.link("OCA/module", inner)
	main.link("OCA/public", open)
	commit := main.push("")
	g.allow(main.ssh(), module.ssh(), public.https())
	l := g.wantReady(g.all(commit))
	want := maps.Clone(files)
	want["run.sh"], want["link"] = "x:#!/bin/sh\n", "-> run.sh"
	want["OCA/module/stock/__init__.py"] = "stock"
	want["OCA/public/web/__init__.py"], want["OCA/public/.gitmodules"] = "web", section("unused", "x", "https://localhost/x")
	got := g.code(commit)
	if !maps.Equal(got, want) {
		t.Errorf("got  %q\nwant %q", got, want)
	}
	if l.Files != len(want) || l.Bytes == 0 {
		t.Errorf("it counted %d files and %d bytes", l.Files, l.Bytes)
	}
	g.noWork()

	// Asked again, it is there: no host is asked.
	before := len(asked(main.name))
	if l := g.run(g.all(commit)); l.Result != AlreadyThere || l.Files != len(want) {
		t.Errorf("got %+v", l)
	}
	if len(asked(main.name)) != before {
		t.Error("it was fetched twice")
	}
	// But not for somebody who may not have it any more.
	g.config.List.Submodules = []string{module.ssh()}
	if l := g.wantFailedReady(g.request(commit, main.ssh()), moduleNotAllowed); l.Folder != "OCA/public" {
		t.Errorf("it names %q", l.Folder)
	}
	if copies, _ := filepath.Glob(g.config.Store + "/copies/*"); len(copies) != 2 {
		t.Errorf("the copy of a repository that is not allowed any more stays: %v", copies)
	}
	r := g.request(commit, main.ssh())
	r.Branch = "other"
	g.wantFailedReady(r, branchGone)
}

// wantFailedReady is wantFailed where earlier files may stay.
func (g *rig) wantFailedReady(r Request, word string) Line {
	g.t.Helper()
	l := g.run(r)
	if l.Event != "failed" || l.Error != word {
		g.t.Fatalf("got %+v, want it to fail with %s", l, word)
	}
	return l
}

func TestASubmoduleInASubmoduleIsNamed(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	module.link("deep/web", strings.Repeat("a", 40))
	inner := module.push("")
	ok(t, os.WriteFile(main.work+"/.gitmodules", []byte(section("m", "OCA/module", module.ssh())), 0o644))
	main.git("add", ".gitmodules")
	main.link("OCA/module", inner)
	commit := main.push("")
	g.allow(main.ssh(), module.ssh())
	if l := g.wantFailed(g.all(commit), moduleInModule); l.Folder != "OCA/module" || l.Inner != "deep/web" {
		t.Errorf("it names %q and %q", l.Folder, l.Inner)
	}
}

// More than 16 keys take several runs: only the one with the main repository writes the files.
func TestSeveralRunsFetchOneCommit(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	inner := module.commit("", map[string]string{"a": "1"})
	ok(t, os.WriteFile(main.work+"/.gitmodules", []byte(section("m", "module", module.ssh())), 0o644))
	main.git("add", ".gitmodules")
	main.link("module", inner)
	commit := main.push("")
	g.allow(main.ssh(), module.ssh())
	if l := g.wantFailed(g.request(commit, main.ssh()), moduleNotFetched); l.Folder != "module" {
		t.Errorf("it names %q", l.Folder)
	}
	if l := g.run(g.request(commit, module.ssh())); l.Result != Fetched {
		t.Fatalf("got %+v", l)
	}
	g.nothingReady()
	g.wantReady(g.request(commit, main.ssh()))
	if got := g.code(commit)["module/a"]; got != "1" {
		t.Errorf("got %q", got)
	}
}

func TestOnlySoManyVersionsStay(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	g.allow(main.https())
	var last string
	for i := range mostVersions + 3 {
		last = main.commit("", map[string]string{"a": fmt.Sprint(i)})
		if i < mostVersions-1 { // as if they were there
			ok(t, os.MkdirAll(fmt.Sprintf("%s/ready/%040d/code", g.config.Store, i), 0o700))
			ok(t, os.WriteFile(fmt.Sprintf("%s/ready/%040d/%s", g.config.Store, i, recordFile), []byte(`{"repositories":["`+main.https()+`"]}`), 0o600))
			old := time.Now().Add(time.Duration(i-1000) * time.Hour)
			ok(t, os.Chtimes(fmt.Sprintf("%s/ready/%040d", g.config.Store, i), old, old))
		} else {
			g.wantReady(g.all(last))
		}
	}
	found, _ := filepath.Glob(g.config.Store + "/ready/*")
	if len(found) != mostVersions || !slices.Contains(found, g.config.Store+"/ready/"+last) {
		t.Errorf("%d versions: %v", len(found), found)
	}
	if _, err := os.Stat(fmt.Sprintf("%s/ready/%040d", g.config.Store, 0)); err == nil {
		t.Error("the oldest one is still there")
	}
}

// A tenth of the disk stays free. Here all of it has to, so there is never enough.
func TestAFullDisk(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	first := main.commit("", map[string]string{"a": "1"})
	g.allow(main.https())
	g.wantReady(g.all(first))
	for i := range mostVersions - 1 {
		ok(t, os.MkdirAll(fmt.Sprintf("%s/ready/%040d", g.config.Store, i), 0o700))
		ok(t, os.WriteFile(fmt.Sprintf("%s/ready/%040d/%s", g.config.Store, i, recordFile), []byte(`{"repositories":["`+main.https()+`"]}`), 0o600))
		old := time.Now().Add(-time.Hour)
		ok(t, os.Chtimes(fmt.Sprintf("%s/ready/%040d", g.config.Store, i), old, old))
	}
	g.config.Limits.Free = 100
	if l := g.run(g.all(first)); l.Result != AlreadyThere {
		t.Errorf("what is there needs no space: %+v", l)
	}
	g.wantFailedReady(g.all(main.commit("", map[string]string{"a": "2"})), diskFull)
	g.noWork()
	// The oldest version made room, or a full disk would stay full.
	if found, _ := filepath.Glob(g.config.Store + "/ready/*"); len(found) != mostVersions-1 || !slices.Contains(found, g.config.Store+"/ready/"+first) {
		t.Errorf("%d versions: %v", len(found), found)
	}
}

func TestAMissingProgramIsSaidBeforeAnythingElse(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	commit := main.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh())
	bin := g.folder + "/bin"
	ok(t, os.Mkdir(bin, 0o755))
	g.config.Limits.Programs = bin
	for _, name := range []string{"ssh", "ssh-agent", "git"} {
		g.wantFailed(g.all(commit), programsMissing)
		if g.given {
			t.Error("the job asked for its keys")
		}
		path, err := exec.LookPath(name)
		ok(t, err)
		ok(t, os.Symlink(path, bin+"/"+name))
	}
	g.wantReady(g.all(commit))
	if missing := Missing(bin, g.folder+"/none.crt"); !slices.Equal(missing, []string{"certificates"}) {
		t.Errorf("missing: %v", missing)
	}
}

func TestARunIsStopped(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "slow")
	commit := main.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh())
	g.during = func(pid int) {
		waitFor(t, "the host is asked", func() bool { return len(asked(main.name)) > 0 })
		ok(t, syscall.Kill(pid, syscall.SIGTERM))
	}
	g.wantFailed(g.all(commit), stopped)
}

func TestAFetchHasAnEnd(t *testing.T) {
	newRig(t)
	main := newRepo(t, "slow")
	main.commit("", map[string]string{"a": "1"})
	ctx, cancel := context.WithTimeoutCause(t.Context(), 300*time.Millisecond, fail(timeOver))
	defer cancel()
	start := time.Now()
	_, err := Repository{Address: main.ssh(), HostKeys: []string{hosts.hostKey}, Key: hosts.keys[0], Copy: t.TempDir() + "/c", Work: hosts.folder, Most: 1 << 30}.Fetch(ctx)
	if err == nil || err.Error() != timeOver || time.Since(start) > 10*time.Second {
		t.Errorf("got %v after %s", err, time.Since(start))
	}
}

// Another job, for a repository of its own, calls the same function with a filter and a depth.
func TestAFetchWithAFilterAndADepth(t *testing.T) {
	newRig(t)
	main := newRepo(t, "main")
	main.git("config", "--file", main.bare+"/config", "uploadpack.allowFilter", "true")
	old := main.commit("", map[string]string{"a": "1"})
	last := main.commit("", map[string]string{"a": "2"})
	r := Repository{Address: main.https(), Authority: hosts.folder + "/ca.pem", Copy: t.TempDir() + "/c", Most: 1 << 30, Filter: "blob:none", Depth: 1}
	for range 2 {
		r.Work = t.TempDir()
		refs, err := r.Fetch(t.Context())
		ok(t, err)
		if refs["refs/heads/main"] != last {
			t.Errorf("got %v", refs)
		}
	}
	objects := main.gitIn(r.Copy, nil, "cat-file", "--batch-all-objects", "--batch-check=%(objectname) %(objecttype)")
	if strings.Contains(objects, "blob") || strings.Contains(objects, old) || !strings.Contains(objects, last+" commit") {
		t.Errorf("the copy holds\n%s", objects)
	}
	if text, err := os.ReadFile(r.Copy + "/config"); err != nil || strings.Contains(string(text), "promisor") {
		t.Errorf("the copy can fetch by itself: %s %v", text, err)
	}
}

func TestPlaces(t *testing.T) {
	for text, want := range map[string]string{
		"git@git.example.com:OCA/web.git": "git.example.com/OCA/web", "https://Git.example.com/OCA/web": "git.example.com/OCA/web", "ssh://git@git.example.com:22/OCA//web/": "git.example.com/OCA/web",
		"https://github.com:443/OCA/we%62.git": "github.com/OCA/web", "ssh://git@h:2222/a": "h/a",
		"ssh://github.com/a": "", "http://github.com/a": "", "git://github.com/a": "", "file:///a": "", "/a": "", "../a": "", "https://a:b@example.com/a": "", "-x@h:a": "", "https://h:70000/a": "", "https://h/": "", "git@h:a\n": "",
	} {
		if a, good := parseAddress(text); good != (want != "") || good && a.place() != want {
			t.Errorf("%q: got %v %q", text, good, a.place())
		}
	}
}

func TestTheAgentReadsOnlyWhatTheJobWrites(t *testing.T) {
	for _, l := range []Line{{Event: "started", ID: strings.Repeat("a", 32)}, {Event: "done", Result: Ready, Files: 3, Bytes: 5}, {Event: "failed", Error: badTree, Folder: shown("a\nb\u202e<&>\xff" + strings.Repeat("é", 200)), Inner: shown(strings.Repeat("<", 400)), InnerName: strings.Repeat("a", maxName)}} {
		var b strings.Builder
		write(&b, l)
		l.V = 1
		if got, good := ParseLine(strings.TrimSuffix(b.String(), "\n")); !good || got != l || b.Len() > maxLine {
			t.Errorf("%s was not read", b.String())
		}
	}
	for _, text := range []string{"", "{}", `{"v":2,"event":"done","result":"ready"}`, `{"v":1,"event":"done"}`, `{"v":1,"event":"done","result":"yes"}`, `{"v":1,"event":"done","result":"ready","x":1}`,
		`{"v":1,"event":"done","result":"ready","error":"x"}`, `{"v":1,"event":"failed","error":"Not a word"}`, `{"v":1,"event":"failed","error":"key","folder":"a\nb"}`,
		`{"v":1,"event":"started","id":"x"}`, `{"v":1,"event":"done","result":"ready","bytes":-1}`, ` {"v":1,"event":"done","result":"ready"}`, `{"v":1,"event":"done","result":"ready"} x`} {
		if l, good := ParseLine(text); good {
			t.Errorf("%s was read as %+v", text, l)
		}
	}
}

// SHISO's own Git service and this job call Git the same way. Whoever changes one of them has to change the other, or
// say here why not.
func TestGitIsCalledAsSHISOsOwnServiceCallsIt(t *testing.T) {
	raw, err := os.ReadFile("../../../../platform/source/git_service/git.py")
	ok(t, err)
	python := string(raw)
	block := func(start, end string) string {
		_, rest, found := strings.Cut(python, start)
		text, _, ended := strings.Cut(rest, end)
		if !found || !ended {
			t.Fatalf("git.py has no %q any more", start)
		}
		return text
	}
	all := func(text, form string) (found []string) {
		for _, m := range regexp.MustCompile(form).FindAllStringSubmatch(text, -1) {
			found = append(found, strings.Join(m[1:], "="))
		}
		if len(found) < 3 {
			t.Fatalf("found only %v", found)
		}
		slices.Sort(found)
		return found
	}
	same := func(what string, theirs, ours []string) {
		slices.Sort(ours)
		if !slices.Equal(theirs, ours) {
			t.Errorf("%s:\ngit.py: %q\nhere:   %q", what, theirs, ours)
		}
	}
	without := func(list []string, names ...string) []string {
		return slices.DeleteFunc(slices.Clone(list), func(one string) bool {
			name, _, _ := strings.Cut(one, "=")
			return slices.Contains(names, name)
		})
	}
	same("settings", all(block("\nSETTINGS = (\n", "\n)\n"), `(?m)^    "([^"]+)"`), slices.Clone(settings))
	// Git knows GIT_CONFIG_GLOBAL from 2.32 on; an empty home folder does the same on older servers. Only the system's
	// own folders have programs for this job.
	theirs := all(block("\nENVIRONMENT = {\n", "\n}\n"), `(?m)^    "([^"]+)": "([^"]*)"`)
	if len(without(theirs, "GIT_CONFIG_GLOBAL", "PATH")) != len(theirs)-2 {
		t.Error("a difference that is allowed here is none any more")
	}
	same("environment", without(theirs, "GIT_CONFIG_GLOBAL", "PATH"), slices.Clone(environment))
	// The address on the list is the one that counts, so no IP address was looked up before.
	options := all(block("    options = {\n", "\n    }\n"), `(?m)^        "([^"]+)": (?:"([^"]*)")?`)
	same("ssh", without(options, "HostName", "HostKeyAlias"), func() (ours []string) {
		for _, o := range sshOptions("", "") {
			ours = append(ours, o[0]+"="+o[1])
		}
		return ours
	}())
	var ours []string
	for _, f := range failures {
		ours = append(ours, f.word)
	}
	reasons := regexp.MustCompile(`(?m)^            "([a-z0-9_]+)",$|", "([a-z0-9_]+)"\),$`).FindAllStringSubmatch(block("\nFAILURES = [", "\n]\n"), -1)
	var words []string
	for _, m := range reasons {
		words = append(words, m[1]+m[2])
	}
	if !slices.Equal(words, ours) {
		t.Errorf("reasons, in their order:\ngit.py: %q\nhere:   %q", words, ours)
	}
	for _, m := range regexp.MustCompile(`r"([^"]+)"`).FindAllStringSubmatch(block("\nFAILURES = [", "\n]\n"), -1) {
		if !slices.ContainsFunc(failures, func(f failure) bool { return strings.Contains(f.form.String(), m[1]) }) {
			t.Errorf("git.py knows %q, and this job does not", m[1])
		}
	}
}

func writeFrom(t *testing.T, bare, commit string, l Allowed, out string, most int64) error {
	t.Helper()
	_, _, err := writeCommit(t.Context(), gitIn(bare, t.TempDir(), 0), commit, l, func(string) *git { return gitIn(bare, t.TempDir(), 0) }, out, most)
	return err
}
