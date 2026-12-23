package update

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	bolt "go.etcd.io/bbolt"

	"github.com/shiso-dev/shiso/agent/internal/journal"
)

// world is a host in a temporary directory: an installed agent and helper, a state directory
// with a real journal, a root directory, and a fake systemd. Nothing is executed; what a
// "started" agent does is decided by the bytes of its binary (see fakeSys.Start).
type world struct {
	t         *testing.T
	l         Layout
	pub       ed25519.PublicKey
	priv      ed25519.PrivateKey
	sys       *fakeSys
	logs      *bytes.Buffer
	outside   string // a directory outside the state directory, for the hostile-link tests
	timeout   time.Duration
	installed string
}

func newWorld(t *testing.T) *world {
	t.Helper()
	dir := t.TempDir()
	w := &world{t: t, logs: &bytes.Buffer{}, timeout: 400 * time.Millisecond, installed: "0.1.0"}
	w.pub, w.priv, _ = ed25519.GenerateKey(rand.Reader)
	w.l = Layout{
		StateDir: filepath.Join(dir, "state"), RootDir: filepath.Join(dir, "root"),
		AgentBin: filepath.Join(dir, "bin", "shiso-agent"), HelperBin: filepath.Join(dir, "bin", "shiso-agent-helper"),
	}
	w.outside = filepath.Join(dir, "outside")
	for _, d := range []string{filepath.Join(w.l.StateDir, "update", "staged"), filepath.Dir(w.l.AgentBin), w.outside} {
		must(t, os.MkdirAll(d, 0o755))
	}
	must(t, os.WriteFile(w.l.AgentBin, []byte("old-agent"), 0o755))
	must(t, os.WriteFile(w.l.HelperBin, []byte("old-helper"), 0o755))
	w.sys = &fakeSys{w: w, agent: UnitState{"active", 100}, helper: UnitState{"active", 200}}

	j, err := journal.Open(w.journal())
	must(t, err)
	for _, id := range []string{"task-a", "task-b"} {
		_, _, err := j.Accept(journal.New{TaskID: id, Type: "noop.marker", Resource: "host:1", ArgsSHA256: id, Generation: 1,
			Mutation: true, ExpiresAt: time.Now().Add(time.Hour), Envelope: []byte(`{}`)})
		must(t, err)
		_, err = j.Start(id, time.Now())
		must(t, err)
		_, err = j.Finish(id, journal.Succeeded, []byte(`{"marker":"x"}`), "")
		must(t, err)
	}
	must(t, j.Close())
	return w
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func (w *world) journal() string { return filepath.Join(w.l.StateDir, JournalName) }
func (w *world) read(path string) string {
	b, err := os.ReadFile(path)
	must(w.t, err)
	return string(b)
}
func (w *world) fileHash(path string) string {
	s := sha256.Sum256([]byte(w.read(path)))
	return hex.EncodeToString(s[:])
}

func (w *world) applier() *Applier {
	return &Applier{
		Layout: w.l, Key: w.pub, Version: w.installed, GOOS: "linux", GOARCH: "amd64", Sys: w.sys,
		HealthTimeout: w.timeout, Poll: 5 * time.Millisecond, Log: slog.New(slog.NewTextHandler(w.logs, nil)),
	}
}

// rel describes a release to stage; zero values mean a normal, correctly signed one.
type rel struct {
	version, goos, goarch string
	agent, helper         []byte
	signWith              ed25519.PrivateKey
	manifest              func([]byte) []byte // changes the manifest after it was signed
	binary                func([]byte) []byte // changes the agent binary after the manifest was made
}

func (r rel) bytes() (manifest, sig, agent, helper []byte) {
	if r.version == "" {
		r.version = "0.2.0"
	}
	if r.goos == "" {
		r.goos = "linux"
	}
	if r.goarch == "" {
		r.goarch = "amd64"
	}
	entry := func(b []byte) string {
		s := sha256.Sum256(b)
		return fmt.Sprintf(`{"sha256": "%x", "size": %d}`, s, len(b))
	}
	manifest = []byte(fmt.Sprintf("{\n  \"version\": %q,\n  \"os\": %q,\n  \"arch\": %q,\n  \"files\": {\n    %q: %s,\n    %q: %s\n  }\n}\n",
		r.version, r.goos, r.goarch, "shiso-agent-linux-amd64", entry(r.agent), "shiso-agent-helper-linux-amd64", entry(r.helper)))
	sig = []byte(base64.StdEncoding.EncodeToString(ed25519.Sign(r.signWith, manifest)) + "\n")
	if r.manifest != nil {
		manifest = r.manifest(manifest)
	}
	agent = r.agent
	if r.binary != nil {
		agent = r.binary(agent)
	}
	return manifest, sig, agent, r.helper
}

// stage writes the release the way the agent's Stager does, request file last.
func (w *world) stage(r rel) {
	w.t.Helper()
	if r.signWith == nil {
		r.signWith = w.priv
	}
	if r.agent == nil {
		r.agent = []byte("new-good-agent")
	}
	if r.helper == nil {
		r.helper = []byte("new-helper")
	}
	manifest, sig, agent, helper := r.bytes()
	dir := filepath.Join(w.l.StateDir, "update", "staged")
	must(w.t, os.MkdirAll(dir, 0o700)) // the updater removes it with the request
	for name, data := range map[string][]byte{
		"manifest.json": manifest, "manifest.json.sig": sig,
		"shiso-agent-linux-amd64": agent, "shiso-agent-helper-linux-amd64": helper,
		"request.json": []byte(`{"version":"` + r.version + `"}`),
	} {
		must(w.t, os.WriteFile(filepath.Join(dir, name), data, 0o600))
	}
}

func (w *world) entries() []journal.Entry {
	w.t.Helper()
	e, _, err := journal.ReadAll(w.journal())
	must(w.t, err)
	return e
}

func (w *world) lastUpdate() Last {
	last, ok := w.l.LastUpdate()
	if !ok {
		w.t.Fatal("no last-update.json")
	}
	return last
}

// state is everything an update must not change when it is refused.
type state struct{ agent, helper, journal string }

func (w *world) snapshotState() state {
	return state{w.read(w.l.AgentBin), w.read(w.l.HelperBin), w.fileHash(w.journal())}
}

func (w *world) assertUntouched(before state, why string) {
	w.t.Helper()
	if got := w.snapshotState(); got != before {
		w.t.Fatalf("%s: the host changed: before %+v after %+v", why, before, got)
	}
	for _, p := range []string{w.l.AgentBin + ".prev", w.l.HelperBin + ".prev", filepath.Join(w.l.RootDir, "pending.json"), filepath.Join(w.l.RootDir, "journal.snapshot")} {
		if _, err := os.Lstat(p); err == nil {
			w.t.Fatalf("%s: %s exists", why, p)
		}
	}
	w.sys.assertCalls(w.t)
}

// --- fake systemd -------------------------------------------------------------------------------

type fakeSys struct {
	w             *world
	mu            sync.Mutex
	calls         []string
	agent, helper UnitState
	probationMode os.FileMode // set by the "new-inspect" binary: the mode of probation.json when it started
}

func (f *fakeSys) log(c string) { f.mu.Lock(); f.calls = append(f.calls, c); f.mu.Unlock() }

func (f *fakeSys) callList() string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return strings.Join(f.calls, ",")
}

// assertCalls: with no arguments, systemd was never touched.
func (f *fakeSys) assertCalls(t *testing.T, want ...string) {
	t.Helper()
	if got := f.callList(); got != strings.Join(want, ",") {
		t.Fatalf("systemd calls %q, want %q", got, strings.Join(want, ","))
	}
}

func (f *fakeSys) Stop(unit string) error {
	f.log("stop:" + unit)
	f.mu.Lock()
	defer f.mu.Unlock()
	if unit == AgentUnit {
		f.agent.Active = "inactive"
	}
	return nil
}

func (f *fakeSys) Restart(unit string) error {
	f.log("restart:" + unit)
	return nil
}

func (f *fakeSys) State(unit string) (UnitState, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if unit == HelperUnit {
		return f.helper, nil
	}
	return f.agent, nil
}

// Start makes the agent run; what it then does depends on the bytes of the installed binary.
func (f *fakeSys) Start(unit string) error {
	f.log("start:" + unit)
	bin := f.w.read(f.w.l.AgentBin)
	f.mu.Lock()
	f.agent = UnitState{"active", f.agent.MainPID + 1}
	f.mu.Unlock()
	switch {
	case strings.HasPrefix(bin, "new-good"):
		go func() {
			time.Sleep(30 * time.Millisecond)
			var p Probation
			if f.w.l.readJSON(probationName, &p) {
				must(f.w.t, f.w.l.WriteHealth(p))
			}
		}()
	case strings.HasPrefix(bin, "new-wrong-token"):
		must(f.w.t, f.w.l.WriteHealth(Probation{Version: "0.2.0", Token: "not-the-token"}))
	case strings.HasPrefix(bin, "new-inspect"):
		fi, err := os.Stat(filepath.Join(f.w.l.StateDir, probationName))
		must(f.w.t, err)
		f.mu.Lock()
		f.probationMode = fi.Mode().Perm()
		f.mu.Unlock()
	case strings.HasPrefix(bin, "new-exit"):
		f.mu.Lock()
		f.agent.Active = "failed"
		f.mu.Unlock()
	case strings.HasPrefix(bin, "new-flap"): // exits and is restarted by systemd: a new process
		go func() {
			time.Sleep(30 * time.Millisecond)
			f.mu.Lock()
			f.agent.MainPID++
			f.mu.Unlock()
		}()
	case strings.HasPrefix(bin, "new-migrate-exit"): // migrates the journal forward, then dies
		db, err := bolt.Open(f.w.journal(), 0o600, nil)
		must(f.w.t, err)
		must(f.w.t, db.Update(func(tx *bolt.Tx) error {
			if _, err := tx.CreateBucketIfNotExists([]byte("a7test_v2")); err != nil {
				return err
			}
			return tx.Bucket([]byte("meta")).Put([]byte("journal_version"), []byte("2"))
		}))
		must(f.w.t, db.Close())
		f.mu.Lock()
		f.agent.Active = "failed"
		f.mu.Unlock()
	}
	return nil
}
