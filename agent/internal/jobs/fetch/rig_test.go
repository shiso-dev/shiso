package fetch

import (
	"bytes"
	"context"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/cgi"
	"net/http/httptest"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
)

// The job closes its own process and ends every program below it, so each test starts it as a program of its own.
func TestMain(m *testing.M) {
	if text := os.Getenv("FETCH_TEST_JOB"); text != "" {
		var c jobConfig
		if err := json.Unmarshal([]byte(text), &c); err != nil {
			panic(err)
		}
		os.Exit(Job{List: c, Request: c.Request, Agent: c.Agent, Store: c.Store, Out: os.Stdout, limits: c.Limits}.Run())
	}
	code := m.Run()
	if hosts.stop != nil {
		hosts.stop()
	}
	os.Exit(code)
}

type jobConfig struct {
	List                  Allowed
	Broken                string // the list cannot be read
	Request, Agent, Store string
	Limits                limits
}

func (c jobConfig) Allowed() (Allowed, error) {
	if c.Broken != "" {
		return c.List, errors.New(c.Broken)
	}
	return c.List, nil
}

// hosts are one Git host over SSH and one over HTTPS for all tests, on this machine.
var hosts struct {
	once    sync.Once
	stop    func()
	skip    string
	folder  string // repositories/, log
	port    int
	hostKey string
	keys    []string // private, as SHISO makes them
	https   *httptest.Server
	mu      sync.Mutex
	paths   []string // that were asked for over HTTPS
	user    string
}

func startHosts() {
	h := &hosts
	fatal := func(err error) {
		if err != nil {
			panic(err)
		}
	}
	dir, err := os.MkdirTemp("/tmp", "sf") // short: the name of a socket has room for 108 bytes
	fatal(err)
	h.folder = dir
	h.stop = func() { os.RemoveAll(dir) }
	me, err := user.Current()
	fatal(err)
	h.user = me.Username
	fatal(os.Mkdir(dir+"/repositories", 0o755))
	sshd := os.Getenv("SHISO_TEST_SSHD")
	if sshd == "" {
		if sshd, err = exec.LookPath("sshd"); err != nil {
			sshd = "/usr/sbin/sshd"
		}
	}
	if _, err := os.Stat(sshd); err != nil {
		h.skip = "there is no sshd here: install openssh-server, or name one in SHISO_TEST_SSHD"
		return
	}
	for _, name := range []string{"host", "key1", "key2", "stranger"} {
		out, err := exec.Command("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", dir+"/"+name).CombinedOutput()
		if err != nil {
			panic(string(out))
		}
	}
	read := func(name string) string { b, err := os.ReadFile(dir + "/" + name); fatal(err); return string(b) }
	h.keys = []string{read("key1"), read("key2")}
	// Each key says in the log what it was used for. "slow" waits, so that a test can look at a run.
	serve := `echo %s $SSH_ORIGINAL_COMMAND >> ` + dir + `/log; case $SSH_ORIGINAL_COMMAND in *slow*) sleep 60;; esac; exec sh -c \"$SSH_ORIGINAL_COMMAND\"`
	var auth strings.Builder
	for _, name := range []string{"key1", "key2"} {
		fmt.Fprintf(&auth, "command=\"%s\" %s\n", fmt.Sprintf(serve, name), strings.TrimSpace(read(name+".pub")))
	}
	fatal(os.WriteFile(dir+"/auth", []byte(auth.String()), 0o600))
	l, err := net.Listen("tcp", "127.0.0.1:0")
	fatal(err)
	h.port = l.Addr().(*net.TCPAddr).Port
	l.Close()
	h.hostKey = fmt.Sprintf("[localhost]:%d %s", h.port, strings.Join(strings.Fields(read("host.pub"))[:2], " "))
	cmd := exec.Command(sshd, "-D", "-e", "-f", "/dev/null", "-h", dir+"/host", "-p", strconv.Itoa(h.port), "-o", "ListenAddress=127.0.0.1",
		"-o", "AuthorizedKeysFile="+dir+"/auth", "-o", "StrictModes=no", "-o", "PidFile=none", "-o", "AcceptEnv=GIT_PROTOCOL", "-o", "MaxStartups=100")
	said, err := os.Create(dir + "/sshd.log")
	fatal(err)
	cmd.Stderr = said
	fatal(cmd.Start())
	h.stop = func() { cmd.Process.Kill(); cmd.Wait(); h.https.Close(); os.RemoveAll(dir) }
	for end := time.Now().Add(10 * time.Second); ; time.Sleep(20 * time.Millisecond) {
		if c, err := net.Dial("tcp", fmt.Sprintf("127.0.0.1:%d", h.port)); err == nil {
			c.Close()
			break
		} else if time.Now().After(end) {
			panic("sshd does not answer: " + read("sshd.log"))
		}
	}
	core, err := exec.Command("git", "--exec-path").Output()
	fatal(err)
	backend := &cgi.Handler{Path: strings.TrimSpace(string(core)) + "/git-http-backend", Env: []string{"GIT_PROJECT_ROOT=" + dir + "/repositories", "GIT_HTTP_EXPORT_ALL=1"}}
	h.https = httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h.mu.Lock()
		h.paths = append(h.paths, r.URL.Path)
		h.mu.Unlock()
		switch path, _ := strings.CutPrefix(r.URL.Path, "/plain"); {
		case path != r.URL.Path: // Git's old form of HTTPS: the files as they are
			http.ServeFile(w, r, dir+"/repositories"+path)
		case strings.HasPrefix(r.URL.Path, "/moved/"):
			http.Redirect(w, r, strings.TrimPrefix(r.URL.String(), "/moved"), http.StatusFound)
		default:
			backend.ServeHTTP(w, r)
		}
	}))
	fatal(os.WriteFile(dir+"/ca.pem", pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: h.https.Certificate().Raw}), 0o600))
}

// rig is one environment on a server.
type rig struct {
	t      *testing.T
	folder string
	config jobConfig
	keys   map[string]string // what SHISO would give
	during func(pid int)     // looks at the run while it goes on
	given  bool              // the job asked for its keys
	peak   int64             // KB of memory that the job took at most
	name   int
}

func newRig(t *testing.T) *rig {
	t.Helper()
	t.Parallel() // most of the time goes into starting Git
	hosts.once.Do(startHosts)
	if hosts.skip != "" {
		if os.Getenv("CI") != "" {
			t.Fatal(hosts.skip) // a security test that nobody runs must not look like one that passed
		}
		t.Skip(hosts.skip)
	}
	dir, err := os.MkdirTemp("/tmp", "se")
	ok(t, err)
	t.Cleanup(func() { os.RemoveAll(dir) })
	ok(t, os.Mkdir(dir+"/request", 0o750))
	ok(t, os.Mkdir(dir+"/store", 0o700))
	return &rig{t: t, folder: dir, keys: map[string]string{}, config: jobConfig{Request: dir + "/request", Store: dir + "/store", Agent: hosts.user,
		List: Allowed{Environment: 7, HostKeys: []string{hosts.hostKey}}, Limits: limits{Authority: hosts.folder + "/ca.pem"}}}
}

func ok(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// repo is a bare repository on the host, with a work tree beside it.
type repo struct {
	t          *testing.T
	name       string
	bare, work string
}

func newRepo(t *testing.T, name string) *repo {
	t.Helper()
	parent, err := os.MkdirTemp(hosts.folder+"/repositories", "r")
	ok(t, err)
	r := &repo{t: t, name: filepath.Base(parent) + "/" + name, bare: parent + "/" + name + ".git", work: parent + "/work"}
	ok(t, os.Mkdir(r.work, 0o755))
	r.gitIn(parent, nil, "init", "-q", "--bare", "-b", "main", r.bare)
	r.git("init", "-q", "-b", "main")
	return r
}

func (r *repo) gitIn(dir string, stdin []byte, args ...string) string {
	r.t.Helper()
	cmd := exec.Command("git", append([]string{"-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "protocol.file.allow=always"}, args...)...)
	cmd.Dir, cmd.Stdin = dir, bytes.NewReader(stdin)
	var said bytes.Buffer
	cmd.Stderr = &said
	out, err := cmd.Output()
	if err != nil {
		r.t.Fatalf("git %v: %v\n%s", args, err, said.String())
	}
	return strings.TrimSpace(string(out))
}

func (r *repo) git(args ...string) string { r.t.Helper(); return r.gitIn(r.work, nil, args...) }

// commit writes the files, commits them and pushes them to the ref; "" is main.
func (r *repo) commit(ref string, files map[string]string) string {
	r.t.Helper()
	for name, text := range files {
		ok(r.t, os.MkdirAll(filepath.Dir(r.work+"/"+name), 0o755))
		ok(r.t, os.WriteFile(r.work+"/"+name, []byte(text), 0o644))
	}
	r.git("add", "-A", "-f")
	return r.push(ref)
}

func (r *repo) push(ref string) string {
	r.t.Helper()
	if ref == "" {
		ref = "refs/heads/main"
	}
	r.git("commit", "-q", "--allow-empty", "-m", "x")
	r.git("push", "-q", "-f", r.bare, "HEAD:"+ref)
	return r.git("rev-parse", "HEAD")
}

// link puts a submodule into the index, as `git submodule add` does.
func (r *repo) link(folder, commit string) {
	r.t.Helper()
	r.git("update-index", "--add", "--cacheinfo", "160000,"+commit+","+folder)
}

// raw commits a tree that Git's own commands would not make: "MODE NAME" to the number of an object.
func (r *repo) raw(entries ...[2]string) string {
	r.t.Helper()
	return r.rawCommit(r.rawTree(entries...))
}

func (r *repo) rawTree(entries ...[2]string) string {
	r.t.Helper()
	var tree bytes.Buffer
	for _, e := range entries {
		number := make([]byte, 20)
		_, err := fmt.Sscanf(e[1], "%x", &number)
		ok(r.t, err)
		tree.WriteString(e[0] + "\x00")
		tree.Write(number)
	}
	return r.gitIn(r.bare, tree.Bytes(), "hash-object", "-t", "tree", "-w", "--literally", "--stdin")
}

func (r *repo) rawCommit(tree string) string {
	r.t.Helper()
	commit := r.gitIn(r.bare, nil, "commit-tree", "-m", "x", tree)
	r.gitIn(r.bare, nil, "update-ref", "refs/heads/main", commit)
	return commit
}

func (r *repo) blob(text string) string {
	r.t.Helper()
	return r.gitIn(r.bare, []byte(text), "hash-object", "-w", "--stdin")
}

func (r *repo) ssh() string {
	return fmt.Sprintf("ssh://%s@localhost:%d%s", hosts.user, hosts.port, r.bare)
}
func (r *repo) https() string { return hosts.https.URL + "/" + r.name + ".git" }

func section(name, folder, url string) string {
	return fmt.Sprintf("[submodule %q]\n\tpath = %s\n\turl = %s\n", name, folder, url)
}

// allow names the repositories on the server's list, the main one first.
func (g *rig) allow(main string, others ...string) {
	g.config.List.Repository, g.config.List.Submodules = main, others
}

func (g *rig) request(commit string, repositories ...string) Request {
	g.name++
	return Request{ID: fmt.Sprintf("%032x", g.name), Environment: 7, Repository: g.config.List.Repository, Branch: "main", Commit: commit, Repositories: repositories, Gigabytes: 1, Minutes: 5}
}

// all asks for everything on the list.
func (g *rig) all(commit string) Request {
	return g.request(commit, append([]string{g.config.List.Repository}, g.config.List.Submodules...)...)
}

func (g *rig) run(r Request) Line {
	g.t.Helper()
	return g.runText(r.Text(), KeyNames(r.Repositories))
}

// runText starts the job as the agent would, and answers with its last line. Every line has to be one the agent reads.
func (g *rig) runText(text string, names []string) Line {
	g.t.Helper()
	ok(g.t, os.WriteFile(g.config.Request+"/"+RequestFile, []byte(text), 0o644))
	config, err := json.Marshal(g.config)
	ok(g.t, err)
	self, err := os.Executable()
	ok(g.t, err)
	cmd := exec.Command(self)
	cmd.Env = append(os.Environ(), "FETCH_TEST_JOB="+string(config))
	out, err := cmd.StdoutPipe()
	ok(g.t, err)
	var said bytes.Buffer
	cmd.Stderr = &said
	values := map[string]string{}
	for i, name := range names {
		values[name] = hosts.keys[0]
		if v, there := g.keys[name]; there {
			values[name] = v
		} else if i > 0 {
			values[name] = hosts.keys[1]
		}
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	gave := make(chan error, 1)
	ready := make(chan error, 1)
	go func() {
		start := func(context.Context) error { err := cmd.Start(); ready <- err; return err }
		if len(values) == 0 {
			gave <- start(ctx)
			return
		}
		gave <- secrets.Give(ctx, g.config.Request, hosts.user, values, start)
	}()
	ok(g.t, <-ready)
	if g.during != nil {
		g.during(cmd.Process.Pid)
	}
	raw, err := io.ReadAll(out)
	ok(g.t, err)
	cmd.Wait()
	g.peak = cmd.ProcessState.SysUsage().(*syscall.Rusage).Maxrss
	cancel()
	g.given = <-gave == nil && len(values) > 0
	if said.Len() > 0 {
		g.t.Errorf("the job wrote to its error output: %s", said.String())
	}
	var last Line
	for _, line := range strings.Split(strings.TrimSuffix(string(raw), "\n"), "\n") {
		if line == "" { // it was killed
			return Line{}
		}
		l, good := ParseLine(line)
		if !good {
			g.t.Fatalf("the agent cannot read %q", line)
		}
		last = l
	}
	return last
}

func (g *rig) wantFailed(r Request, word string) Line {
	g.t.Helper()
	l := g.run(r)
	if l.Event != "failed" || l.Error != word {
		g.t.Fatalf("got %+v, want it to fail with %s", l, word)
	}
	g.nothingReady()
	return l
}

func (g *rig) wantReady(r Request) Line {
	g.t.Helper()
	l := g.run(r)
	if l.Event != "done" || l.Result != Ready {
		g.t.Fatalf("got %+v, want it to be ready", l)
	}
	return l
}

func (g *rig) nothingReady() {
	g.t.Helper()
	if found, _ := filepath.Glob(g.config.Store + "/ready/*"); len(found) > 0 {
		g.t.Errorf("there are files all the same: %v", found)
	}
	g.noWork()
}

func (g *rig) noWork() {
	g.t.Helper()
	if _, err := os.Lstat(g.config.Store + "/work"); !os.IsNotExist(err) {
		g.t.Errorf("the run left its work folder: %v", err)
	}
}

// code reads all files of a commit that is ready. A link is "-> target", a program begins with "x:".
func (g *rig) code(commit string) map[string]string {
	g.t.Helper()
	root := g.config.Store + "/ready/" + commit + "/code"
	files := map[string]string{}
	ok(g.t, filepath.WalkDir(root, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		name, _ := filepath.Rel(root, p)
		if d.Type() == os.ModeSymlink {
			target, err := os.Readlink(p)
			files[name] = "-> " + target
			return err
		}
		b, err := os.ReadFile(p)
		files[name] = string(b)
		if info, _ := d.Info(); info.Mode()&0o100 != 0 {
			files[name] = "x:" + files[name]
		}
		return err
	}))
	return files
}

func asked(repository string) (paths []string) {
	hosts.mu.Lock()
	defer hosts.mu.Unlock()
	for _, p := range hosts.paths {
		if strings.Contains(p, repository) {
			paths = append(paths, p)
		}
	}
	log, _ := os.ReadFile(hosts.folder + "/log")
	for _, l := range strings.Split(string(log), "\n") {
		if strings.Contains(l, repository) {
			paths = append(paths, l)
		}
	}
	return paths
}
