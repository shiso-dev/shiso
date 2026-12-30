package fetch

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// sibling is a repository beside another, so that a relative address can name it.
func sibling(t *testing.T, parent, name string) *repo {
	t.Helper()
	r := &repo{t: t, name: filepath.Base(parent) + "/" + name, bare: parent + "/" + name + ".git", work: parent + "/" + name}
	ok(t, os.Mkdir(r.work, 0o755))
	r.gitIn(parent, nil, "init", "-q", "--bare", "-b", "main", r.bare)
	r.git("init", "-q", "-b", "main")
	return r
}

// The place job counts the files with releases.Read, which knows no empty folder.
func TestAVersionWithAnAcceptedNestedSubmoduleCanBePlaced(t *testing.T) {
	raw, err := os.ReadFile("../../../../docs/protocol/vectors/submodule-addresses.json")
	ok(t, err)
	var vectors struct {
		Placed struct {
			Repositories map[string]struct {
				Files, Submodules map[string]string
			}
			Files         map[string]string
			ContentNumber string `json:"content_number"`
		}
	}
	ok(t, json.Unmarshal(raw, &vectors))
	g := newRig(t)
	parent, err := os.MkdirTemp(hosts.folder+"/repositories", "r")
	ok(t, err)
	made, repos := map[string]string{}, map[string]*repo{}
	var build func(name string) string
	build = func(name string) string {
		if at, there := made[name]; there {
			return at
		}
		one, r := vectors.Placed.Repositories[name], sibling(t, parent, name)
		repos[name] = r
		for folder, of := range one.Submodules {
			r.link(folder, build(of))
		}
		for path, text := range one.Files {
			ok(t, os.MkdirAll(filepath.Dir(r.work+"/"+path), 0o755))
			ok(t, os.WriteFile(r.work+"/"+path, []byte(text), 0o644))
			r.git("add", path)
		}
		made[name] = r.push("")
		return made[name]
	}
	commit := build("main")
	var others []string
	for name, r := range repos {
		if name != "main" {
			others = append(others, r.ssh())
		}
	}
	slices.Sort(others)
	g.allow(repos["main"].ssh(), others...)
	g.wantReady(g.all(commit))
	root, err := os.OpenRoot(g.config.Store + "/ready/" + commit + "/code")
	ok(t, err)
	defer root.Close()
	files, err := releases.Read(root, os.Getuid())
	ok(t, err)
	number, err := statement.ContentNumber(files)
	ok(t, err)
	if number != vectors.Placed.ContentNumber || len(files) != len(vectors.Placed.Files) {
		t.Errorf("%d files with %s, want %d with %s", len(files), number, len(vectors.Placed.Files), vectors.Placed.ContentNumber)
	}
}

// Two addresses for one submodule say nothing, however they are written.
func TestASubmoduleWithoutOneClearAddress(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	at := module.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh(), module.ssh())
	whole := section("m", "web", module.ssh())
	commit := func(modules string) string {
		main.gitmodules(modules)
		main.link("web", at)
		return main.push("")
	}
	for what, text := range map[string]string{
		"two addresses":               whole + "\turl = " + module.ssh() + "\n",
		"two folders":                 whole + "\tpath = other\n",
		"two sections for one folder": whole + section("n", "web", module.ssh()),
		"a part of a path that is ..": section("m", "web", "https://localhost/x/../module"),
	} {
		t.Log(what)
		if l := g.wantFailed(g.all(commit(text)), unclearAddress); l.Folder != "web" {
			t.Errorf("%s: it names %q", what, l.Folder)
		}
	}
	// A section for a folder that the commit does not have says nothing about the commit.
	g.wantReady(g.all(commit(whole + section("a", "gone", "https://localhost/a") + section("b", "gone", "https://localhost/b"))))
}

// many commits a tree of `count` entries of one kind and object, with names of `length` letters.
func (r *repo) many(mode, object string, count, length int) string {
	entries := make([][2]string, count)
	for i := range entries {
		entries[i] = [2]string{fmt.Sprintf("%s %0*d", mode, length, i), object}
	}
	return r.rawTree(entries...)
}

// modulesOf is a repository with `count` gitlinks to one commit, each with its section.
func modulesOf(r *repo, count int, url, at string) string {
	var text strings.Builder
	entries := make([][2]string, 1, count+1)
	for i := range count {
		text.WriteString(section(fmt.Sprint(i), fmt.Sprintf("s%03d", i), url))
		entries = append(entries, [2]string{fmt.Sprintf("160000 s%03d", i), at})
	}
	entries[0] = [2]string{"100644 .gitmodules", r.blob(text.String())}
	return r.raw(entries...)
}

func TestACommitHasAtMost200Submodules(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	at := module.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh(), module.ssh())
	start := time.Now()
	g.wantReady(g.all(modulesOf(main, mostSubmodules, module.ssh(), at)))
	took := time.Since(start)
	t.Logf("%d submodules: %s, at most %d KB", mostSubmodules, took, g.peak)
	if took > 4*time.Minute || g.peak > mostPeak {
		t.Errorf("%d submodules took %s and %d KB", mostSubmodules, took, g.peak)
	}
	ok(t, os.RemoveAll(g.config.Store+"/ready"))
	g.wantFailed(g.all(modulesOf(main, mostSubmodules+1, module.ssh(), at)), tooManySubmodules)
}

func TestASubmoduleHasAtMost200Submodules(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	inner := modulesOf(module, mostSubmodules+1, module.ssh(), strings.Repeat("a", 40))
	main.gitmodules(section("m", "web", module.ssh()))
	main.link("web", inner)
	g.allow(main.ssh(), module.ssh())
	if l := g.wantFailed(g.all(main.push("")), tooManySubmodules); l.Folder != "web" {
		t.Errorf("it names %q", l.Folder)
	}
}

// The unit has 2 GB. A commit that needs far more names than a project has ends long before.
const mostPeak = 512 << 10 // KB

func TestACommitWithTooManyLinksOrNames(t *testing.T) {
	g := newRig(t)
	r := newRepo(t, "main")
	g.allow(r.ssh())
	links := r.many("120000", r.blob("x"), 1000, 4)
	g.wantFailed(g.all(r.rawCommit(r.many("40000", links, mostLinks/1000+1, 3))), tooManyLinks)
	if g.peak > mostPeak {
		t.Errorf("links: %d KB", g.peak)
	}
	// The same folder at many places: little to fetch, and a long list of files.
	names := r.many("100644", r.blob(""), 1000, 200)
	g.wantFailed(g.all(r.rawCommit(r.many("40000", names, 400, 3))), tooManyFiles)
	if g.peak > mostPeak {
		t.Errorf("names: %d KB", g.peak)
	}
	t.Logf("peak %d KB", g.peak)
}

// A list of files over several repositories is one list.
func TestTheNamesOfAllSubmodulesCountTogether(t *testing.T) {
	r := &room{left: mostVersion}
	e := entry{mode: modeFile, path: strings.Repeat("a", 1000)}
	var err error
	n := 0
	for ; err == nil && n < 100_000; n++ {
		err = r.take(e, "")
	}
	if err == nil || err.Error() != tooManyFiles || n*len(e.path) > maxListed {
		t.Errorf("%d names: %v", n, err)
	}
}

func TestADiskWithoutRoomForMoreFiles(t *testing.T) {
	full := func(free, inodes, freeInodes uint64) bool {
		return short(unix.Statfs_t{Blocks: 1000, Bavail: free, Files: inodes, Ffree: freeInodes}, 0)
	}
	if full(500, 1000, 500) || !full(99, 1000, 500) || !full(500, 1000, 99) || full(500, 0, 0) {
		t.Error("a tenth of the blocks and of the files stays free")
	}
}

// Every line that the job writes, the agent reads: also with the longest names that JSON has to write in another form.
func TestTheAnswerWithTheLongestNamesFits(t *testing.T) {
	for _, letter := range []string{"<", "\"", "\\", "&"} {
		name := shown(strings.Repeat(letter, 400))
		var out strings.Builder
		write(&out, Line{Event: "failed", Error: moduleInModule, Repository: 200, Folder: name, Inner: name, InnerName: name})
		if _, good := ParseLine(strings.TrimSuffix(out.String(), "\n")); !good {
			t.Errorf("%q: %d bytes are not read", letter, out.Len())
		}
	}
}

// A run that was cut off leaves nothing that a later one takes for whole.
func TestWhatACutOffRunLeavesDoesNotCount(t *testing.T) {
	copy := t.TempDir()
	ok(t, prepare(copy))
	pack := copy + "/objects/pack/pack-" + strings.Repeat("a", 40)
	whole := copy + "/objects/pack/pack-" + strings.Repeat("b", 40)
	for _, name := range []string{pack + ".pack", whole + ".pack", whole + ".idx"} {
		ok(t, os.WriteFile(name, []byte("x"), 0o600))
	}
	ok(t, prepare(copy))
	if _, err := os.Lstat(pack + ".pack"); !os.IsNotExist(err) {
		t.Error("a pack without its index stays")
	}
	if _, err := os.Lstat(whole + ".pack"); err != nil {
		t.Error(err)
	}
	// A version loses its record before its files.
	if os.Getuid() == 0 {
		return // root removes what it may not
	}
	version := t.TempDir()
	ok(t, os.MkdirAll(version+"/code/held", 0o700))
	ok(t, os.WriteFile(version+"/code/held/file", nil, 0o600))
	ok(t, os.WriteFile(version+"/"+recordFile, []byte("{}"), 0o600))
	ok(t, os.Chmod(version+"/code/held", 0o500))
	defer os.Chmod(version+"/code/held", 0o700)
	if drop(version) == nil {
		t.Skip("the folder could be removed")
	}
	if _, err := os.Lstat(version + "/" + recordFile); !os.IsNotExist(err) {
		t.Error("the record stays with files that are not whole")
	}
}

// Links are written after the files, and a stop or a full disk ends that too.
func TestNoLinkIsWrittenAfterAStop(t *testing.T) {
	folder := t.TempDir()
	root, err := os.OpenRoot(folder)
	ok(t, err)
	defer root.Close()
	links := map[string]string{"a": "x", "b/c": "y"}
	stoppedRun, cancel := context.WithCancelCause(context.Background())
	cancel(fail(stopped))
	free := func() error { return nil }
	for word, err := range map[string]error{
		stopped:  writeLinks(stoppedRun, root, links, free),
		diskFull: writeLinks(context.Background(), root, links, func() error { return fail(diskFull) }),
	} {
		if err == nil || err.Error() != word {
			t.Errorf("%v, want %s", err, word)
		}
	}
	if found, _ := os.ReadDir(folder); len(found) != 0 {
		t.Errorf("written: %v", found)
	}
	ok(t, writeLinks(context.Background(), root, links, free))
}

// The paths and targets of the links lie in memory until the end.
func TestTheTargetsOfAllLinksCountTogether(t *testing.T) {
	r := &room{left: mostVersion}
	e := entry{mode: modeLink, path: "link", size: 4000}
	var err error
	n := 0
	for ; err == nil && n < mostLinks; n++ {
		err = r.take(e, "")
	}
	if err == nil || err.Error() != linksTooLong || n >= mostLinks || n*int(e.size) > maxKept+int(e.size) {
		t.Errorf("%d links: %v", n, err)
	}
}

// Without a submodule, .gitmodules says nothing about the commit.
func TestGitmodulesWithoutASubmoduleIsNotRead(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	g.allow(main.ssh())
	g.wantReady(g.all(main.raw([2]string{"100644 .gitmodules", main.blob("[submodule")})))
}
