package update

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// platform serves a release directory the way /agent/v1/dist/ does.
type platform struct {
	mu    sync.Mutex
	files map[string][]byte
	paths []string
	srv   *httptest.Server
}

func newPlatform(t *testing.T, r rel, key ed25519.PrivateKey) *platform {
	t.Helper()
	p := &platform{files: map[string][]byte{}}
	p.publish(r, key)
	p.srv = httptest.NewServer(http.HandlerFunc(func(rw http.ResponseWriter, req *http.Request) {
		p.mu.Lock()
		defer p.mu.Unlock()
		p.paths = append(p.paths, req.URL.Path)
		name := strings.TrimPrefix(req.URL.Path, "/agent/v1/dist/")
		if name == "redirect" {
			http.Redirect(rw, req, "/agent/v1/dist/manifest.json", http.StatusFound)
			return
		}
		data, ok := p.files[name]
		if !ok {
			http.NotFound(rw, req)
			return
		}
		rw.Write(data)
	}))
	t.Cleanup(p.srv.Close)
	return p
}

func (p *platform) publish(r rel, key ed25519.PrivateKey) {
	r.signWith = key
	if r.agent == nil {
		r.agent = []byte("new-good-agent")
	}
	if r.helper == nil {
		r.helper = []byte("new-helper")
	}
	m, s, a, h := r.bytes()
	p.mu.Lock()
	p.files = map[string][]byte{"manifest.json": m, "manifest.json.sig": s, "shiso-agent-linux-amd64": a, "shiso-agent-helper-linux-amd64": h}
	p.mu.Unlock()
}

func (w *world) stager(p *platform) *Stager {
	return &Stager{
		Layout: w.l, BaseURL: p.srv.URL, Key: w.pub, Version: "0.1.0", GOOS: "linux", GOARCH: "amd64",
		Log: slog.New(slog.NewTextHandler(w.logs, nil)),
	}
}

func (w *world) stagedNames() []string {
	entries, _ := os.ReadDir(filepath.Join(w.l.StateDir, "update", "staged"))
	var names []string
	for _, e := range entries {
		names = append(names, e.Name())
	}
	return names
}

func TestTheStagerStagesAVerifiedReleaseAndWritesTheRequestLast(t *testing.T) {
	w := newWorld(t)
	p := newPlatform(t, rel{}, w.priv)
	staged, err := w.stager(p).Check(context.Background())
	if err != nil || staged != "0.2.0" {
		t.Fatalf("%q %v\n%s", staged, err, w.logs)
	}
	dir := filepath.Join(w.l.StateDir, "update", "staged")
	for name, want := range p.files {
		if got := w.read(filepath.Join(dir, name)); got != string(want) {
			t.Errorf("%s is not byte-identical to what the platform served", name)
		}
	}
	if w.read(filepath.Join(dir, "request.json")) == "" {
		t.Fatal("no request")
	}
	// the root updater accepts exactly what the stager staged
	if res := w.run(w.applier()); res.Outcome != OutcomeCommitted {
		t.Fatalf("%+v\n%s", res, w.logs)
	}
}

func TestTheStagerStagesNothingForABadRelease(t *testing.T) {
	_, otherKey, _ := ed25519.GenerateKey(rand.Reader)
	cases := []struct {
		name string
		r    rel
		key  func(*world) ed25519.PrivateKey
		edit func(*platform)
	}{
		{"signed by another key", rel{}, func(*world) ed25519.PrivateKey { return otherKey }, nil},
		{"the manifest changed after signing", rel{manifest: func(m []byte) []byte { return bytes.Replace(m, []byte("0.2.0"), []byte("9.9.9"), 1) }}, nil, nil},
		{"a binary that is not the one in the manifest", rel{binary: func(b []byte) []byte { return append(b, 'x') }}, nil, nil},
		{"the same version", rel{version: "0.1.0"}, nil, nil},
		{"an older signed version", rel{version: "0.0.5"}, nil, nil},
		{"another architecture", rel{goarch: "arm64"}, nil, nil},
		{"no signature file", rel{}, nil, func(p *platform) { delete(p.files, "manifest.json.sig") }},
		{"the helper is missing", rel{}, nil, func(p *platform) { delete(p.files, "shiso-agent-helper-linux-amd64") }},
		{"a binary longer than its size", rel{}, nil, func(p *platform) {
			p.files["shiso-agent-linux-amd64"] = append(p.files["shiso-agent-linux-amd64"], make([]byte, 10)...)
		}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			w := newWorld(t)
			key := w.priv
			if c.key != nil {
				key = c.key(w)
			}
			p := newPlatform(t, c.r, key)
			if c.edit != nil {
				c.edit(p)
			}
			staged, _ := w.stager(p).Check(context.Background())
			if staged != "" {
				t.Fatalf("staged %q", staged)
			}
			if names := w.stagedNames(); len(names) != 0 {
				t.Fatalf("left behind: %v", names)
			}
		})
	}
}

func TestTheStagerDoesNotFollowARedirect(t *testing.T) {
	w := newWorld(t)
	p := newPlatform(t, rel{}, w.priv)
	s := w.stager(p)
	if _, err := s.getBytes(context.Background(), "redirect", 1<<20); err == nil {
		t.Fatal("a redirect must not be followed")
	}
}

func TestTheStagerWaitsWhenBusyHeldPendingOrRolledBack(t *testing.T) {
	w := newWorld(t)
	p := newPlatform(t, rel{}, w.priv)
	s := w.stager(p)
	s.Busy = func() bool { return true }
	if staged, _ := s.Check(context.Background()); staged != "" {
		t.Fatal("staged while a task was running")
	}
	s.Busy = nil
	s.Hold = func() bool { return true }
	before := len(p.paths)
	if staged, _ := s.Check(context.Background()); staged != "" || len(p.paths) != before {
		t.Fatal("checked during probation")
	}
	s.Hold = nil
	if staged, _ := s.Check(context.Background()); staged != "0.2.0" {
		t.Fatalf("staged %q", staged)
	}
	before = len(p.paths)
	if staged, _ := s.Check(context.Background()); staged != "" || len(p.paths) != before {
		t.Fatal("a request is waiting: it must not download again")
	}
	w.requestGone2()
	must(t, os.WriteFile(filepath.Join(w.l.StateDir, lastUpdateName), []byte(`{"outcome":"rolled_back","version":"0.2.0"}`), 0o644))
	if staged, _ := s.Check(context.Background()); staged != "" {
		t.Fatal("staged a release that was rolled back here")
	}
	p.publish(rel{version: "0.3.0"}, w.priv)
	if staged, _ := s.Check(context.Background()); staged != "0.3.0" {
		t.Fatalf("a newer release is staged again: %q", staged)
	}
}

func (w *world) requestGone2() {
	for _, n := range w.stagedNames() {
		os.Remove(filepath.Join(w.l.StateDir, "update", "staged", n))
	}
}

func TestTheLoopChecksAtStartThenOnTheCadenceAndStopsWithItsContext(t *testing.T) {
	w := newWorld(t)
	p := newPlatform(t, rel{version: "0.1.0"}, w.priv) // nothing newer
	s := w.stager(p)
	var sleeps []time.Duration
	ctx, cancel := context.WithCancel(context.Background())
	s.Sleep = func(ctx context.Context, d time.Duration) error {
		sleeps = append(sleeps, d)
		if len(sleeps) == 3 {
			cancel()
		}
		return ctx.Err()
	}
	done := make(chan struct{})
	go func() { s.Loop(ctx); close(done) }()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("the loop did not stop with its context")
	}
	for _, d := range sleeps {
		if d < 12*time.Minute || d > 18*time.Minute {
			t.Fatalf("interval %v is outside 15 minutes +-20 %%", d)
		}
	}
	if n := strings.Count(strings.Join(p.paths, " "), "manifest.json.sig"); n != 3 {
		t.Fatalf("%d checks, want one at start and one after each sleep", n)
	}
}

func TestACheckThatFailsLogsAndTheLoopCarriesOn(t *testing.T) {
	w := newWorld(t)
	p := newPlatform(t, rel{}, w.priv)
	p.srv.Close() // the platform is down
	s := w.stager(p)
	n := 0
	ctx, cancel := context.WithCancel(context.Background())
	s.Sleep = func(ctx context.Context, d time.Duration) error {
		if n++; n == 2 {
			cancel()
		}
		return ctx.Err()
	}
	s.Loop(ctx)
	if n != 2 || !strings.Contains(w.logs.String(), "release check failed") {
		t.Fatalf("%d sleeps, log:\n%s", n, w.logs)
	}
}

func TestAPlatformWithNoSignedReleaseIsNotAFault(t *testing.T) {
	w := newWorld(t)
	p := newPlatform(t, rel{}, w.priv)
	delete(p.files, "manifest.json.sig") // built unsigned: a development platform
	staged, err := w.stager(p).Check(context.Background())
	if staged != "" || err != nil {
		t.Fatalf("%q %v", staged, err)
	}
	delete(p.files, "manifest.json") // nothing built at all
	if staged, err = w.stager(p).Check(context.Background()); staged != "" || err != nil {
		t.Fatalf("%q %v", staged, err)
	}
	if strings.Contains(w.logs.String(), "level=WARN") {
		t.Fatalf("nothing to update to is not worth a warning:\n%s", w.logs)
	}
}
