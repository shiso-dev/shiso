// Package fetch is the job that brings one commit with its submodules to a client's server and writes its files, as a
// user that only this environment has. Both sides of it can be hostile: a Git host and whoever may push, because Git has
// had flaws that run code from a repository, and SHISO's own request. So an address counts only when it is on the list
// that lies on the server, and nothing here is root's. What it writes is no release yet: the place job copies the
// files, looks at each and counts them itself.
package fetch

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"os"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
	"github.com/shiso-dev/shiso/agent/internal/releases"
)

const (
	mostVersions = releases.Most     // that lie ready; the oldest goes first
	longest      = 115 * time.Minute // whatever SHISO says: the unit ends after two hours
	recordFile   = "fetched.json"
)

// RecordFile lies beside the files of a version that is whole: ready/<commit>/fetched.json.
const RecordFile = recordFile

// Allowed is what this server lets the environment have.
type Allowed struct {
	Environment int64
	Repository  string   // the main one
	Submodules  []string // the others
	HostKeys    []string // HOST TYPE KEY, as in a known_hosts file
}

// List is the server's own list. It is read from a file in which only root can write, and any doubt is an error.
type List interface {
	Allowed() (Allowed, error)
}

// Job is one run.
type Job struct {
	List    List
	Request string // the folder where the agent leaves the request and hands over the keys
	Agent   string // the user of the agent
	Store   string // only this environment's fetch user can enter it
	Out     io.Writer

	limits limits
}

// limits are what the tests change.
type limits struct {
	Version   int64  // bytes of the files of one version, 0: 5 GB
	Authority string // the certificates that a Git host over HTTPS may have, "" for the system's
	Programs  string // the folders with Git and ssh, "" for the system's
	Free      uint64 // percent of the disk that stays free; a tenth always does
}

// Run does what the request says and writes the answer. It is the whole life of its process, which it closes to others.
func (j Job) Run() int {
	ctx, cancel := context.WithCancelCause(context.Background())
	defer cancel(nil)
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGTERM, syscall.SIGINT)
	go func() {
		<-signals
		cancel(fail(stopped))
	}()
	l, err := j.run(ctx)
	if err != nil {
		known := &Failure{Word: failed}
		errors.As(err, &known)
		write(j.Out, Line{Event: "failed", Error: known.Word, Repository: known.Repository, Folder: shown(known.Folder), Inner: shown(known.Inner), InnerName: shown(known.InnerName)})
		return 1
	}
	write(j.Out, l)
	return 0
}

func (j Job) run(ctx context.Context) (Line, error) {
	if err := protect(); err != nil {
		return Line{}, err
	}
	info, err := os.Lstat(j.Store)
	if err != nil || !info.IsDir() || info.Mode().Perm()&0o077 != 0 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Getuid() {
		return Line{}, fail(cannotWrite)
	}
	if err := os.RemoveAll(j.work()); err != nil { // of a run that was killed
		return Line{}, written(err)
	}
	r, err := readRequest(j.Request)
	if err != nil {
		return Line{}, fail(badRequest)
	}
	write(j.Out, Line{Event: "started", ID: r.ID})
	l, err := j.List.Allowed()
	if err != nil {
		return Line{}, fail(badList)
	}
	if err := l.covers(r); err != nil {
		return Line{}, err
	}
	if len(Missing(j.programs(), SystemCertificates)) > 0 {
		return Line{}, fail(programsMissing)
	}
	// Before any Git: the agent gives the keys to the first of this user that asks, and what lies in the store could make
	// Git run code as this user.
	keys, err := j.keys(r)
	if err != nil {
		return Line{}, err
	}
	if err := j.forget(l); err != nil {
		return Line{}, written(err)
	}
	if err := os.Mkdir(j.work(), 0o700); err != nil {
		return Line{}, written(err)
	}
	defer os.RemoveAll(j.work())
	ctx, cancel := context.WithTimeoutCause(ctx, min(time.Duration(r.Minutes)*time.Minute, longest), fail(timeOver))
	defer cancel()

	last := slices.Contains(r.Repositories, l.Repository)
	if last {
		if done, there := j.ready(ctx, r); there {
			return Line{Event: "done", Result: AlreadyThere, Files: done.Files, Bytes: done.Bytes}, nil
		}
	}
	if err := j.makeRoom(); err != nil { // before the fetch, or a disk that is full of old versions stays full
		return Line{}, written(err)
	}
	if err := j.fetch(ctx, r, l, keys); err != nil || !last {
		return Line{Event: "done", Result: Fetched}, err
	}
	done, err := j.write(ctx, r, l)
	return Line{Event: "done", Result: Ready, Files: done.Files, Bytes: done.Bytes}, err
}

// covers says whether the server allows everything that the request names.
func (l Allowed) covers(r Request) error {
	if !Places(append([]string{l.Repository}, l.Submodules...)) {
		return fail(badList)
	}
	if r.Environment != l.Environment {
		return fail(otherEnvironment)
	}
	if r.Repository != l.Repository {
		return fail(notAllowed)
	}
	for i, address := range r.Repositories {
		if a, _ := parseAddress(address); isEnterprise(a.place()) {
			return &Failure{Word: enterprise, Repository: i + 1}
		}
		if address != l.Repository && !slices.Contains(l.Submodules, address) {
			return &Failure{Word: notAllowed, Repository: i + 1}
		}
	}
	return nil
}

func (j Job) work() string { return j.Store + "/work" }

func (j Job) programs() string {
	if j.limits.Programs != "" {
		return j.limits.Programs
	}
	return SystemPrograms
}

func (j Job) copyOf(address string) string {
	sum := sha256.Sum256([]byte(address))
	return j.Store + "/copies/" + hex.EncodeToString(sum[:])
}

// git opens the copy of a repository; nil when nobody has fetched it.
func (j Job) git(address string) *git {
	copy := j.copyOf(address)
	if _, err := os.Lstat(copy + "/packed-refs"); err != nil || prepare(copy) != nil {
		return nil
	}
	g := gitIn(copy, j.work(), j.limits.Free)
	g.programs = j.programs()
	return g
}

// record lies beside the files of a version.
type record struct {
	Repositories []string `json:"repositories"` // the main one, and those on the list when it was written
	Files        int      `json:"files"`
	Bytes        int64    `json:"bytes"`
}

func (j Job) read(commit string) (r record, there bool) {
	raw, err := os.ReadFile(filepath.Join(j.Store, "ready", commit, recordFile))
	return r, err == nil && json.Unmarshal(raw, &r) == nil && len(r.Repositories) > 0
}

// forget deletes the code of repositories that this environment may not have any more.
func (j Job) forget(l Allowed) error {
	addresses := append([]string{l.Repository}, l.Submodules...)
	var kept []string
	for _, address := range addresses {
		kept = append(kept, j.copyOf(address))
	}
	copies, _ := filepath.Glob(j.Store + "/copies/*")
	for _, copy := range copies {
		if !slices.Contains(kept, copy) {
			if err := os.RemoveAll(copy); err != nil {
				return err
			}
		}
	}
	versions, _ := filepath.Glob(j.Store + "/ready/*")
	for _, version := range versions {
		r, there := j.read(filepath.Base(version))
		if !there || r.Repositories[0] != l.Repository || slices.ContainsFunc(r.Repositories, func(a string) bool { return !slices.Contains(addresses, a) }) {
			if err := drop(version); err != nil {
				return err
			}
		}
	}
	return nil
}

// ready says whether the files are there from an earlier run, and the commit is on the named branch.
func (j Job) ready(ctx context.Context, r Request) (record, bool) {
	done, there := j.read(r.Commit)
	if !there {
		return done, false
	}
	g := j.git(r.Repository)
	if g == nil {
		return done, false
	}
	g.over = func() error { return nil } // reading needs no space
	on, err := g.has(ctx, r.Commit, r.Branch)
	return done, on && err == nil
}

func (j Job) keys(r Request) (map[string]string, error) {
	names := KeyNames(r.Repositories)
	if len(names) == 0 {
		return nil, nil
	}
	keys, err := secrets.Take(j.Request, j.Agent, names...)
	if err != nil {
		return nil, fail(noKeys)
	}
	return keys, nil
}

func (j Job) fetch(ctx context.Context, r Request, l Allowed, keys map[string]string) error {
	names := KeyNames(r.Repositories)
	for i, address := range r.Repositories {
		work := j.work() + "/" + strconv.Itoa(i+1)
		if err := os.Mkdir(work, 0o700); err != nil {
			return written(err)
		}
		one := Repository{Address: address, HostKeys: l.HostKeys, Copy: j.copyOf(address), Work: work, Most: r.Gigabytes << 30, Authority: j.limits.Authority, Programs: j.programs(), Free: j.limits.Free}
		if a, _ := parseAddress(address); a.ssh {
			one.Key, names = keys[names[0]], names[1:]
		}
		refs, err := one.Fetch(ctx)
		if err == nil && address == r.Repository && refs[heads+r.Branch] == "" {
			err = fail(branchGone)
		}
		if err != nil {
			known := &Failure{Word: failed}
			errors.As(err, &known)
			known.Repository = i + 1
			return known
		}
		if err := os.RemoveAll(work); err != nil {
			return written(err)
		}
	}
	return nil
}

// write makes the files of the version in the work folder, and gives them their name when all of them are there.
func (j Job) write(ctx context.Context, r Request, l Allowed) (done record, err error) {
	main := j.git(r.Repository)
	if main == nil {
		return done, fail(failed)
	}
	if on, err := main.has(ctx, r.Commit, r.Branch); err != nil {
		return done, err
	} else if !on {
		return done, fail(notOnBranch)
	}
	most := int64(mostVersion)
	if j.limits.Version != 0 {
		most = j.limits.Version
	}
	version := j.work() + "/version"
	if err := os.MkdirAll(version+"/code", 0o700); err != nil {
		return done, written(err)
	}
	done.Repositories = append([]string{l.Repository}, l.Submodules...)
	if done.Files, done.Bytes, err = writeCommit(ctx, main, r.Commit, l, j.git, version+"/code", most); err != nil {
		return done, err
	}
	text, _ := json.Marshal(done) // strings and numbers always marshal
	target := filepath.Join(j.Store, "ready", r.Commit)
	return done, written(errors.Join(os.WriteFile(version+"/"+recordFile, text, 0o600), synced(version), drop(target), os.Rename(version, target)))
}

// drop removes a version, its record first: what has a record is whole, also when the removal is cut off.
func drop(version string) error {
	if err := os.Remove(filepath.Join(version, recordFile)); err != nil && !errors.Is(err, fs.ErrNotExist) && !errors.Is(err, unix.ENOTDIR) {
		return err
	}
	return os.RemoveAll(version)
}

// synced: after a power cut a version that has its name has its files too.
func synced(folder string) error {
	f, err := os.Open(folder)
	if err != nil {
		return err
	}
	return errors.Join(unix.Syncfs(int(f.Fd())), f.Close())
}

// makeRoom deletes the oldest versions, so that one more can lie ready.
func (j Job) makeRoom() error {
	ready := j.Store + "/ready"
	if err := os.MkdirAll(ready, 0o700); err != nil {
		return err
	}
	entries, err := os.ReadDir(ready)
	if err != nil {
		return err
	}
	at := func(e os.DirEntry) time.Time {
		info, err := e.Info()
		if err != nil {
			return time.Time{}
		}
		return info.ModTime()
	}
	slices.SortFunc(entries, func(a, b os.DirEntry) int { return at(a).Compare(at(b)) })
	for len(entries) >= mostVersions {
		if err := drop(filepath.Join(ready, entries[0].Name())); err != nil {
			return err
		}
		entries = entries[1:]
	}
	return nil
}
