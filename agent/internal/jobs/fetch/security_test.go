package fetch

import (
	"bytes"
	"encoding/base64"
	"encoding/pem"
	"fmt"
	"io/fs"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// Whatever SHISO or the agent sends, an address counts only when the server's own list has it, letter for letter, and
// as what the list has it. Nobody is asked, and no key leaves the agent.
func TestAnAddressThatIsNotOnTheListIsRefused(t *testing.T) {
	g := newRig(t)
	main, other, stranger := newRepo(t, "main"), newRepo(t, "module"), newRepo(t, "stranger")
	commit := main.commit("", map[string]string{"a": "a"})
	other.commit("", map[string]string{"a": "a"})
	theirs := stranger.commit("", map[string]string{"a": "a"})
	g.allow(main.ssh(), other.ssh())
	mainFor := func(address, commit string) Request {
		r := g.request(commit, address)
		r.Repository = address
		return r
	}
	for name, c := range map[string]struct {
		request Request
		at      int
	}{
		"another main repository":              {mainFor(stranger.ssh(), theirs), 0},
		"a submodule in place of the main one": {mainFor(other.ssh(), commit), 0},
		"one more to fetch":                    {g.request(commit, main.ssh(), stranger.ssh()), 2},
		"the same place over HTTPS":            {g.request(commit, main.https()), 1},
		"another spelling":                     {g.request(commit, main.ssh(), strings.TrimSuffix(other.ssh(), ".git")), 2},
	} {
		if l := g.wantFailed(c.request, notAllowed); l.Repository != c.at {
			t.Errorf("%s: it names repository %d, want %d", name, l.Repository, c.at)
		}
		if g.given {
			t.Errorf("%s: the job asked for its keys", name)
		}
	}
	for _, r := range []*repo{main, other, stranger} {
		if seen := asked(r.name); len(seen) > 0 {
			t.Errorf("the host was asked: %v", seen)
		}
	}
	r := g.all(commit)
	r.Environment = 8
	g.wantFailed(r, otherEnvironment)

	allowed := g.config.List
	g.config.List = Allowed{Environment: 7}
	g.wantFailed(g.request(commit, main.ssh()), badRequest) // the request has no main repository either
	r = g.request(commit, main.ssh())
	r.Repository = main.ssh()
	g.wantFailed(r, badList)
	g.config.List, g.config.Broken = allowed, "somebody else than root can write it"
	g.wantFailed(g.all(commit), badList)
	g.config.Broken = ""
	g.allow(main.ssh(), main.https()) // one place twice: nobody could say which one a submodule means
	g.config.List.Submodules = append(g.config.List.Submodules, strings.TrimSuffix(main.ssh(), ".git"))
	g.wantFailed(g.request(commit, main.ssh()), badList)
}

func TestOdoosOwnRepositoryIsNeverFetched(t *testing.T) {
	g := newRig(t)
	for _, address := range []string{"https://github.com/odoo/enterprise.git", "https://github.com/Odoo/Enterprise"} {
		g.allow(address)
		g.wantFailed(g.request(strings.Repeat("a", 40), address), enterprise)
	}
	main := newRepo(t, "main")
	main.link("ent", strings.Repeat("a", 40))
	ok(t, os.WriteFile(main.work+"/.gitmodules", []byte(section("e", "ent", "https://github.com/odoo/enterprise")), 0o644))
	main.git("add", ".gitmodules")
	commit := main.push("")
	g.allow(main.ssh())
	if l := g.wantFailed(g.all(commit), enterprise); l.Folder != "ent" {
		t.Errorf("it names %q", l.Folder)
	}
}

// A Git host hands out commits of strangers by number, so a number is not enough.
func TestAMainCommitThatIsNotOnTheNamedBranchIsRefused(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	main.git("config", "--file", main.bare+"/config", "uploadpack.allowAnySHA1InWant", "true")
	main.commit("", map[string]string{"a": "1"})
	first := main.git("rev-parse", "HEAD")
	fork := main.commit("refs/pull/1/head", map[string]string{"a": "2"})
	main.git("reset", "-q", "--hard", first)
	branch := main.commit("refs/heads/main2", map[string]string{"a": "3"})
	main.git("reset", "-q", "--hard", first)
	tagged := main.commit("refs/tags/v1", map[string]string{"a": "4"})
	main.git("reset", "-q", "--hard", first)
	main.git("tag", "-a", "-m", "x", "v2", first)
	main.git("push", "-q", main.bare, "v2")
	tag := main.git("rev-parse", "v2") // the number of the tag itself, which is no commit
	for _, address := range []string{main.ssh(), main.https()} {
		g.allow(address)
		for name, commit := range map[string]string{"a pull request": fork, "another branch": branch, "a tag": tagged, "a tag's own number": tag, "nothing": strings.Repeat("1", 40)} {
			t.Log(name)
			g.wantFailed(g.all(commit), notOnBranch)
		}
		r := g.all(first)
		r.Branch = "other"
		g.wantFailed(r, branchGone)
	}
}

// refs/heads/a also stands for refs/heads/a/b in a question to Git, and only a hostile host can have both.
func TestABranchBelowTheNamedOneIsNotTheNamedOne(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	first := main.commit("", map[string]string{"a": "1"})
	below := main.commit("refs/heads/other", map[string]string{"a": "2"})
	ok(t, os.RemoveAll(main.bare+"/refs/heads"))
	ok(t, os.Mkdir(main.bare+"/refs/heads", 0o755))
	ok(t, os.WriteFile(main.bare+"/packed-refs", []byte("# pack-refs with: sorted \n"+first+" refs/heads/main\n"+below+" refs/heads/main/sub\n"), 0o644))
	g.allow(main.ssh())
	g.wantFailed(g.all(below), notOnBranch)
}

func TestASubmoduleCommitThatOnlyAForkHasIsRefused(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	module.git("config", "--file", module.bare+"/config", "uploadpack.allowAnySHA1InWant", "true")
	module.commit("", map[string]string{"a": "1"})
	first := module.git("rev-parse", "HEAD")
	fork := module.commit("refs/pull/1/head", map[string]string{"a": "2"})
	module.git("reset", "-q", "--hard", first)
	tagged := module.commit("refs/tags/v1", map[string]string{"a": "3"})
	g.allow(main.ssh(), module.https())
	use := func(commit string) Request {
		main.git("rm", "-q", "--cached", "--ignore-unmatch", "OCA/module")
		ok(t, os.WriteFile(main.work+"/.gitmodules", []byte(section("m", "OCA/module", module.https())), 0o644))
		main.git("add", ".gitmodules")
		main.link("OCA/module", commit)
		return g.all(main.push(""))
	}
	if l := g.wantFailed(use(fork), moduleCommit); l.Folder != "OCA/module" {
		t.Errorf("it names %q", l.Folder)
	}
	g.wantReady(use(tagged)) // a tag of the repository itself is as good as a branch
}

func TestASubmoduleThatIsNotOnTheListIsRefused(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	inner := module.commit("", map[string]string{"a": "1"})
	main.link("web", inner)
	main.commit("", map[string]string{"a": "a"}) // `git add -A` takes the link away again
	for name, url := range map[string]string{"not on the list": module.ssh(), "relative": "../module.git", "a file": "file://" + module.bare, "a program": "ext::sh -c true", "a folder": module.bare} {
		ok(t, os.WriteFile(main.work+"/.gitmodules", []byte(section("m", "web", url)), 0o644))
		main.git("add", ".gitmodules")
		main.link("web", inner)
		g.allow(main.ssh())
		word := moduleNotAllowed
		if name != "not on the list" && name != "relative" {
			word = unclearAddress // no address of a repository at all
		}
		if l := g.wantFailed(g.all(main.push("")), word); l.Folder != "web" {
			t.Errorf("%s: it names %q", name, l.Folder)
		}
	}
	if seen := asked(module.name); len(seen) > 0 {
		t.Errorf("its host was asked: %v", seen)
	}
}

func TestABranchNameThatIsNoneIsRefused(t *testing.T) {
	for _, name := range []string{"", "refs/pull/1/head", "refs/heads/main", "../x", "a/../b", "-x", "--upload-pack=x", "a b", "a\nb", "a\r", "a\x00", "a:b", "+a", "a*", "a~1", "a^", "a@{1}", "@", "HEAD", "/a", "a/", "a//b", ".a", "a/.b", "a.lock", "a.", "a\\b", "a\u202eb", "a\xffb", strings.Repeat("a", 251)} {
		if isBranch(name) && name != "+a" { // Git allows a plus, and the refs/heads/ in front takes its meaning away
			t.Errorf("%q counts as a branch", name)
		}
	}
	for _, name := range []string{"main", "19.0", "feature/x-1", "größe", "a@b", "17.0-fix_#12"} {
		if !isBranch(name) {
			t.Errorf("%q does not count as a branch", name)
		}
	}
	g := newRig(t)
	main := newRepo(t, "main")
	commit := main.commit("", map[string]string{"a": "1"})
	main.commit("refs/pull/1/head", map[string]string{"a": "2"})
	g.allow(main.ssh())
	r := g.all(commit)
	for _, r.Branch = range []string{"refs/pull/1/head", "../x", "-x"} {
		g.wantFailed(r, badRequest)
	}
	if seen := asked(main.name); len(seen) > 0 {
		t.Errorf("the host was asked: %v", seen)
	}
}

func TestARequestInAnyOtherFormIsRefused(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	g.allow(main.ssh())
	good := g.all(main.commit("", map[string]string{"a": "1"}))
	text := good.Text()
	change := func(f func(*Request)) string {
		r := good
		f(&r)
		return r.Text()
	}
	many := make([]string, 17)
	for i := range many {
		many[i] = fmt.Sprintf("git@localhost:a/r%d.git", i)
	}
	for name, text := range map[string]string{
		"empty": "", "a field more": strings.Replace(text, "{", `{"x":1,`, 1), "a field twice": strings.Replace(text, "{", `{"id":"x",`, 1), "a line more": text + "\n", "too long": text + strings.Repeat(" ", maxRequest),
		"no list":          change(func(r *Request) { r.Repositories = nil }),
		"one twice":        change(func(r *Request) { r.Repositories = []string{main.ssh(), main.ssh()} }),
		"17 keys":          change(func(r *Request) { r.Repositories = many }),
		"a short commit":   change(func(r *Request) { r.Commit = "main" }),
		"an option":        change(func(r *Request) { r.Commit = "--output=/tmp/x" }),
		"no user":          change(func(r *Request) { r.Repository = "ssh://localhost/a.git" }),
		"a password":       change(func(r *Request) { r.Repository = "https://a:b@localhost/a.git" }),
		"a program":        change(func(r *Request) { r.Repository = "ext::sh -c true" }),
		"no limit":         change(func(r *Request) { r.Gigabytes = 0 }),
		"no end":           change(func(r *Request) { r.Minutes = 0 }),
		"another's number": change(func(r *Request) { r.ID = "../x" }),
	} {
		if l := g.runText(text, nil); l.Error != badRequest {
			t.Errorf("%s: got %+v", name, l)
		}
	}
	path := g.config.Request + "/" + RequestFile
	for name, put := range map[string]func() error{
		"a link":   func() error { return os.Symlink("/etc/passwd", path) },
		"a folder": func() error { return os.Mkdir(path, 0o755) },
		"a pipe":   func() error { return syscall.Mkfifo(path, 0o644) },
		"nothing":  func() error { return nil },
	} {
		ok(t, os.RemoveAll(path))
		ok(t, put())
		if _, err := readRequest(g.config.Request); err == nil {
			t.Errorf("%s: it was read", name)
		}
	}
}

// Trees that Git's own check of what comes from a host lets through, or could let through in another version: the reader
// has rules of its own, and they are tried here on a repository that nobody checked.
func TestATreeThatLeavesItsFolderIsRefused(t *testing.T) {
	newRig(t) // the hosts
	r := newRepo(t, "bad")
	file := r.blob("x")
	inner := r.rawTree([2]string{"100644 x", file})
	link := r.blob("/etc")
	gitlink := strings.Repeat("a", 40)
	modules := func(text string) [2]string { return [2]string{"100644 .gitmodules", r.blob(text)} }
	for name, c := range map[string]struct {
		word string
		tree string
	}{
		"..":                         {badTree, r.rawTree([2]string{"40000 ..", inner})},
		".":                          {badTree, r.rawTree([2]string{"40000 .", inner})},
		"a/b as one name":            {badTree, r.rawTree([2]string{"100644 ../x", file})},
		"a full path":                {badTree, r.rawTree([2]string{"100644 /x", file})},
		".git":                       {badTree, r.rawTree([2]string{"40000 .git", inner})},
		".GIT below":                 {badTree, r.rawTree([2]string{"40000 a", r.rawTree([2]string{"40000 .GiT", inner})})},
		"a link named .git":          {badTree, r.rawTree([2]string{"120000 .git", link})},
		"one name twice":             {badTree, r.rawTree([2]string{"120000 a", link}, [2]string{"40000 a", inner})},
		"a file twice":               {badTree, r.rawTree([2]string{"100644 a", file}, [2]string{"100644 a", file})},
		"a link below a link":        {badTree, r.rawTree([2]string{"120000 a", r.blob("b")}, [2]string{"40000 a", r.rawTree([2]string{"120000 x", link})}, [2]string{"40000 b", inner})},
		".gitmodules as a link":      {badModules, r.rawTree([2]string{"120000 .gitmodules", link})},
		"a submodule named ..":       {badTree, r.rawTree(modules(section("m", "..", "https://localhost/m")), [2]string{"160000 ..", gitlink})},
		"a submodule named .git":     {badTree, r.rawTree(modules(section("m", ".git", "https://localhost/m")), [2]string{"160000 .git", gitlink})},
		"a carriage return":          {badTree, r.rawTree(modules("[submodule \"m\"]\n\tpath = \"web\r\"\n\turl = https://localhost/m\n"), [2]string{"160000 web\r", gitlink})},
		"a submodule without a file": {moduleNoAddress, r.rawTree([2]string{"160000 web", gitlink})},
		"without its address":        {moduleNoAddress, r.rawTree(modules(section("m", "other", "https://localhost/m")), [2]string{"160000 web", gitlink})},
		"with two addresses":         {unclearAddress, r.rawTree(modules(section("m", "web", "https://localhost/m")+section("n", "web", "https://localhost/n")), [2]string{"160000 web", gitlink})},
		"no configuration":           {badModules, r.rawTree(modules("[submodule"), [2]string{"160000 web", gitlink})},
	} {
		out, _ := os.MkdirTemp("/tmp", "sw")
		defer os.RemoveAll(out)
		l := Allowed{Repository: "https://localhost/main", Submodules: []string{"https://localhost/m", "https://localhost/n"}}
		err := writeFrom(t, r.bare, r.rawCommit(c.tree), l, out, 1<<20)
		if f, _ := err.(*Failure); f == nil || f.Word != c.word {
			t.Errorf("%s: got %v, want %s", name, err, c.word)
		}
		if _, err := os.Lstat(filepath.Dir(out) + "/x"); err == nil {
			t.Fatalf("%s: a file lies outside the folder", name)
		}
	}
}

func TestAnIncludeInGitmodulesReadsNothing(t *testing.T) {
	newRig(t)
	r := newRepo(t, "include")
	secret := r.work + "/planted"
	ok(t, os.WriteFile(secret, []byte(section("m", "web", "https://localhost/m")), 0o644))
	tree := r.rawTree([2]string{"100644 .gitmodules", r.blob("[include]\n\tpath = " + secret + "\n")}, [2]string{"160000 web", strings.Repeat("a", 40)})
	err := writeFrom(t, r.bare, r.rawCommit(tree), Allowed{Repository: "https://localhost/main", Submodules: []string{"https://localhost/m"}}, t.TempDir(), 1<<20)
	if err == nil || err.Error() != moduleNoAddress {
		t.Errorf("got %v", err)
	}
}

// A few bytes in a pack can stand for more than any disk has.
func TestACommitThatUnpacksToMoreThanTheLimitIsRefused(t *testing.T) {
	g := newRig(t)
	g.config.Limits.Version = 8 << 20
	big := newRepo(t, "big")
	zeros := big.blob(strings.Repeat("\x00", 9<<20))
	g.allow(big.ssh())
	g.wantFailed(g.all(big.raw([2]string{"100644 zeros", zeros})), versionTooLarge)

	// 16 names for a folder with 16 names for a folder ...: 16^7 empty files in seven small trees
	empty := big.blob("")
	nested := func(mode, object string) string {
		var entries [][2]string
		for i := range 16 {
			entries = append(entries, [2]string{fmt.Sprintf("%s %x", mode, i), object})
		}
		return big.rawTree(entries...)
	}
	tree := nested("100644", empty)
	for range 6 {
		tree = nested("40000", tree)
	}
	start := time.Now()
	g.wantFailed(g.all(big.rawCommit(tree)), versionTooLarge)
	if took := time.Since(start); took > 30*time.Second {
		t.Errorf("it took %s", took)
	}
}

func TestARepositoryThatIsLargerThanTheLimitIsRefused(t *testing.T) {
	newRig(t)
	r := newRepo(t, "large")
	noise := make([]byte, 6<<20)
	for i, x := 0, uint32(1); i < len(noise); i++ {
		x ^= x << 13
		x ^= x >> 17
		x ^= x << 5
		noise[i] = byte(x)
	}
	r.commit("", map[string]string{"noise": string(noise)})
	copy, work := t.TempDir()+"/copy", t.TempDir()
	_, err := Repository{Address: r.https(), Authority: hosts.folder + "/ca.pem", Copy: copy, Work: work, Most: 1 << 20}.Fetch(t.Context())
	if err == nil || err.Error() != tooLarge {
		t.Fatalf("got %v", err)
	}
	size := int64(0)
	filepath.WalkDir(copy, func(p string, d fs.DirEntry, err error) error {
		if info, err := d.Info(); err == nil && !d.IsDir() {
			size += info.Size()
		}
		return nil
	})
	if size > 100<<10 {
		t.Errorf("%d bytes stay on the disk", size)
	}
}

// What somebody put into the copy, as a program started by a flaw in Git could.
func TestAPlantedCopyRunsNothing(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	commit := main.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh())
	g.wantReady(g.all(commit))
	copies, _ := filepath.Glob(g.config.Store + "/copies/*")
	if len(copies) != 1 {
		t.Fatalf("%d copies", len(copies))
	}
	mark := g.folder + "/ran"
	program := g.folder + "/program"
	ok(t, os.WriteFile(program, []byte("#!/bin/sh\ntouch "+mark+"\n"), 0o755))
	ok(t, os.MkdirAll(copies[0]+"/hooks", 0o755))
	for _, hook := range []string{"post-checkout", "reference-transaction", "post-fetch", "fsmonitor-watchman"} {
		ok(t, os.WriteFile(copies[0]+"/hooks/"+hook, []byte("#!/bin/sh\ntouch "+mark+"\n"), 0o755))
	}
	ok(t, os.WriteFile(copies[0]+"/config", []byte("[core]\n\tbare = true\n\tsshCommand = "+program+"\n\tfsmonitor = "+program+"\n\thooksPath = "+copies[0]+"/hooks\n[url \"ext::"+program+"\"]\n\tinsteadOf = ssh\n"), 0o644))
	ok(t, os.MkdirAll(copies[0]+"/objects/info", 0o755))
	ok(t, os.WriteFile(copies[0]+"/objects/info/alternates", []byte(main.bare+"/objects\n"), 0o644))
	next := main.commit("", map[string]string{"a": "2"})
	g.wantReady(g.all(next))
	if _, err := os.Stat(mark); err == nil {
		t.Error("a planted program ran")
	}
	if _, err := os.Stat(copies[0] + "/objects/info/alternates"); err == nil {
		t.Error("the copy still points to another one")
	}
}

// parts are the forms in which a key could lie somewhere.
func parts(t *testing.T, key string) (all [][]byte) {
	block, _ := pem.Decode([]byte(key))
	if block == nil {
		t.Fatal("no key")
	}
	secret := block.Bytes[len(block.Bytes)-64-16:][:32] // of the Ed25519 secret, near the end; the last bytes are padding
	all = append(all, secret, []byte(base64.StdEncoding.EncodeToString(secret)[2:40]))
	for _, line := range strings.Split(key, "\n")[2:4] {
		all = append(all, []byte(line))
	}
	return all
}

func (g *rig) noKeyIn(where string, text []byte, keys ...string) {
	g.t.Helper()
	for _, key := range keys {
		for _, part := range parts(g.t, key) {
			if bytes.Contains(text, part) {
				g.t.Errorf("a key is in %s", where)
			}
		}
	}
}

func (g *rig) noKeyInFiles(keys ...string) {
	g.t.Helper()
	ok(g.t, filepath.WalkDir(g.folder, func(p string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() {
			return err
		}
		b, err := os.ReadFile(p)
		g.noKeyIn(p, b, keys...)
		return err
	}))
}

// below are the processes that a process started, with their own.
func below(pid int) (pids []int) {
	stats, _ := filepath.Glob("/proc/[0-9]*/stat")
	children := map[int][]int{}
	for _, s := range stats {
		b, err := os.ReadFile(s)
		if err != nil {
			continue
		}
		f := strings.Fields(string(b[bytes.LastIndexByte(b, ')')+1:]))
		parent, _ := strconv.Atoi(f[1])
		child, _ := strconv.Atoi(filepath.Base(filepath.Dir(s)))
		children[parent] = append(children[parent], child)
	}
	for next := []int{pid}; len(next) > 0; next = next[1:] {
		pids = append(pids, next[0])
		next = append(next, children[next[0]]...)
	}
	return pids
}

func waitFor(t *testing.T, what string, there func() bool) {
	t.Helper()
	for end := time.Now().Add(20 * time.Second); !there(); time.Sleep(20 * time.Millisecond) {
		if time.Now().After(end) {
			t.Fatalf("waited in vain: %s", what)
		}
	}
}

// The host "slow" holds the run, so there is time to look at it. Then it is killed.
func TestAKeyIsNowhereWhileTheJobRunsAndAfterAKill(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "slow"), newRepo(t, "module")
	commit := main.commit("", map[string]string{"a": "1"})
	module.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh(), module.ssh())
	var all, own []int
	g.during = func(pid int) {
		waitFor(t, "the host is asked", func() bool { return len(asked(main.name)) > 0 })
		all = below(pid)
		if len(all) < 4 { // the job, ssh-agent, git, ssh
			t.Errorf("only %d processes: %v", len(all), all)
		}
		read := 0
		for _, p := range all {
			for _, name := range []string{"cmdline", "environ"} {
				b, err := os.ReadFile(fmt.Sprintf("/proc/%d/%s", p, name))
				if err == nil {
					read++
				}
				g.noKeyIn(fmt.Sprintf("%s of process %d", name, p), b, hosts.keys...)
			}
		}
		if read < 4 {
			t.Errorf("only %d of them could be read", read)
		}
		// The keys of the other repositories lie in the job's memory: nobody else of its user looks into that, nor
		// into the agent's.
		closed := 0
		for _, p := range all {
			if b, _ := os.ReadFile(fmt.Sprintf("/proc/%d/stat", p)); bytes.Contains(b, fmt.Appendf(nil, ") S %d ", pid)) {
				own = append(own, p)
			}
		}
		for _, p := range all {
			name, _ := os.ReadFile(fmt.Sprintf("/proc/%d/comm", p))
			if p == pid || strings.HasPrefix(string(name), "ssh-agent") {
				closed++
				if f, err := os.Open(fmt.Sprintf("/proc/%d/mem", p)); err == nil {
					f.Close()
					if os.Getuid() != 0 {
						t.Errorf("the memory of %s is open to its user", name)
					}
				}
			}
		}
		if closed != 2 {
			t.Errorf("found %d of the two that hold keys", closed)
		}
		if _, err := os.Lstat(g.config.Request + "/secrets"); err == nil {
			t.Error("the socket of the keys is still there")
		}
		g.noKeyInFiles(hosts.keys...)
		ok(t, syscall.Kill(pid, syscall.SIGKILL))
	}
	if l := g.run(g.all(commit)); l.Event != "started" {
		t.Fatalf("it said %+v", l)
	}
	// The kernel ends what the job itself started, so the agent with the key too. What those had started, such as ssh, is
	// for the unit to end.
	if len(own) != 2 {
		t.Errorf("the job itself started %d programs, want ssh-agent and git", len(own))
	}
	for _, p := range own {
		waitFor(t, "the programs of the run are gone", func() bool {
			b, err := os.ReadFile(fmt.Sprintf("/proc/%d/stat", p))
			return err != nil || strings.Contains(string(b), ") Z ")
		})
	}
	for _, p := range all {
		syscall.Kill(p, syscall.SIGKILL)
	}
	g.noKeyInFiles(hosts.keys...)
	if _, err := os.Lstat(g.config.Store + "/work"); err != nil {
		t.Fatal("the kill came too late to leave anything")
	}
	// The next run cleans up, whatever it is asked for.
	g.during = nil
	g.wantFailed(g.request(commit, "ssh://nobody@localhost/x.git"), notAllowed)
}

// The agent gives the keys to whoever asks first as the user of this job. What an earlier run left can hold code that
// Git would run as that user, so no Git starts before the keys are here.
func TestTheKeysAreTakenBeforeGitReadsAnything(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	commit := main.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh())
	g.wantReady(g.all(commit))

	bin, log := g.folder+"/bin", g.folder+"/started"
	ok(t, os.Mkdir(bin, 0o755))
	for _, name := range []string{"git", "ssh", "ssh-agent"} {
		path, err := exec.LookPath(name)
		ok(t, err)
		ok(t, os.WriteFile(bin+"/"+name, []byte("#!/bin/sh\necho "+name+" >> "+log+"\nexec "+path+" \"$@\"\n"), 0o755))
	}
	g.config.Limits.Programs = bin + ":" + SystemPrograms
	if l := g.runText(g.all(commit).Text(), nil); l.Error != noKeys { // nobody gives any
		t.Errorf("got %+v", l)
	}
	if b, err := os.ReadFile(log); err == nil {
		t.Errorf("started without the keys: %s", b)
	}
	if l := g.run(g.all(commit)); l.Result != AlreadyThere {
		t.Errorf("got %+v", l)
	}
	if b, _ := os.ReadFile(log); !strings.Contains(string(b), "git") {
		t.Error("this test does not see when Git starts")
	}
}

func TestAKeyIsNowhereAfterARun(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	commit := main.commit("", map[string]string{"a": "1"})
	module.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh(), module.ssh())
	g.wantReady(g.all(commit))
	if !g.given {
		t.Error("nobody took the keys")
	}
	g.noKeyInFiles(hosts.keys...)
	for i, r := range []*repo{main, module} { // each key is for its own repository
		for _, line := range asked(r.name) {
			if !strings.HasPrefix(line, fmt.Sprintf("key%d ", i+1)) {
				t.Errorf("%s was read with another key: %s", r.name, line)
			}
		}
	}
}

// Whoever else has the job's user, a program that came with an earlier repository for example, can put a socket of his
// own where the agent's should be.
func TestAKeyGoesOnlyToTheAgentThatThisRunStarted(t *testing.T) {
	dir, err := os.MkdirTemp("/tmp", "sa")
	ok(t, err)
	defer os.RemoveAll(dir)
	l, err := net.Listen("unix", dir+"/agent")
	ok(t, err)
	defer l.Close()
	got := make(chan int, 1)
	go func() {
		c, err := l.Accept()
		if err != nil {
			return
		}
		n, _ := c.Read(make([]byte, 100))
		got <- n
	}()
	if err := giveKey(t.Context(), dir+"/agent", os.Getpid()+1, []byte("a key")); err == nil {
		t.Error("the key was handed over")
	}
	select {
	case n := <-got:
		if n > 0 {
			t.Errorf("the stranger read %d bytes", n)
		}
	case <-time.After(5 * time.Second):
		t.Error("nobody looked who is there")
	}
}

func TestAWrongHostIsRefused(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	commit := main.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh())
	right := g.config.List.HostKeys
	stranger, err := os.ReadFile(hosts.folder + "/stranger.pub")
	ok(t, err)
	kind := strings.Join(strings.Fields(string(stranger))[:2], " ")
	g.config.List.HostKeys = []string{fmt.Sprintf("[localhost]:%d %s", hosts.port, kind)}
	if l := g.wantFailed(g.all(commit), "host_unknown"); l.Repository != 1 {
		t.Errorf("it names repository %d", l.Repository)
	}
	// The right key of another host or another port does not count, and without one nobody is asked.
	for _, line := range []string{strings.Replace(right[0], "localhost", "localhost.test", 1), "localhost " + strings.SplitN(right[0], " ", 2)[1]} {
		g.config.List.HostKeys = []string{line}
		if l := g.wantFailed(g.all(commit), noHostKey); l.Repository != 1 {
			t.Errorf("it names repository %d", l.Repository)
		}
	}
	g.config.List.HostKeys = right
	g.keys["KEY_1"] = func() string { b, err := os.ReadFile(hosts.folder + "/stranger"); ok(t, err); return string(b) }()
	g.wantFailed(g.all(commit), "key_refused")
	g.keys["KEY_1"] = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----\n"
	g.wantFailed(g.all(commit), badKey)
	if seen := asked(main.name); len(seen) > 0 {
		t.Errorf("the host let somebody in: %v", seen)
	}

	main.gitIn(main.bare, nil, "update-server-info")
	moved := hosts.https.URL + "/moved/" + main.name + ".git"
	g.allow(moved)
	g.wantFailed(g.all(commit), "redirect")
	plain := hosts.https.URL + "/plain/" + main.name + ".git"
	g.allow(plain)
	g.wantFailed(g.all(commit), oldForm)
	g.allow(main.https())
	g.config.Limits.Authority = "/etc/ssl/certs/ca-certificates.crt"
	g.wantFailed(g.all(commit), "host_unknown")
}

func TestTheStoreIsClosedToOthers(t *testing.T) {
	g := newRig(t)
	main := newRepo(t, "main")
	g.allow(main.ssh())
	g.wantReady(g.all(main.commit("", map[string]string{"a": "1"})))
	ok(t, filepath.WalkDir(g.config.Store, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if info, err := d.Info(); err == nil && d.IsDir() && info.Mode().Perm()&0o077 != 0 {
			t.Errorf("%s has the mode %o", p, info.Mode().Perm())
		}
		return nil
	}))
	if l := g.run(g.all(strings.Repeat("a", 40))); l.Error != notOnBranch {
		t.Errorf("got %+v", l)
	}
	ok(t, os.Chmod(g.config.Store, 0o750))
	if l := g.run(g.all(strings.Repeat("a", 40))); l.Error != cannotWrite { // somebody else could read a client's code
		t.Errorf("got %+v", l)
	}
}

// An address that begins at the main repository's counts when the repository that it means is on the list, and then as the
// list has it.
func TestARelativeSubmoduleAddress(t *testing.T) {
	g := newRig(t)
	main, module := newRepo(t, "main"), newRepo(t, "module")
	inner := module.commit("", map[string]string{"a": "1"})
	relative := "../.." + strings.TrimPrefix(module.bare, filepath.Dir(filepath.Dir(main.bare)))
	link := func(url string) string {
		ok(t, os.WriteFile(main.work+"/.gitmodules", []byte(section("m", "web", url)), 0o644))
		main.git("add", ".gitmodules")
		main.link("web", inner)
		return main.push("")
	}
	commit := link(relative)
	g.allow(main.ssh())
	g.wantFailed(g.all(commit), moduleNotAllowed)
	g.allow(main.ssh(), module.ssh())
	g.wantFailed(g.all(link(relative+"x")), moduleNotAllowed)
	for _, url := range []string{"../../../../../../../../.." + module.bare, "../%2e%2e/module.git"} {
		g.wantFailed(g.all(link(url)), unclearAddress)
	}
	g.wantReady(g.all(commit))
}

// Odoo's own repository is refused also when an address only begins at the main one's.
func TestARelativeAddressThatMeansOdooEnterprise(t *testing.T) {
	main, _ := parseAddress("https://github.com/odoo/addons.git")
	if !isEnterprise(modulePlace(main, "../Enterprise.git")) {
		t.Error("not seen")
	}
}
