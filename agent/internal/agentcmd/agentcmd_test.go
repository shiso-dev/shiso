package agentcmd

import (
	"bytes"
	"cmp"
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/config"
	"github.com/shiso-dev/shiso/agent/internal/signing/signingtest"
	"github.com/shiso-dev/shiso/agent/internal/state"
)

const (
	token     = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
	agentID   = "00000000-0000-4000-8000-00000000000a"
	machineID = "0123456789abcdef0123456789abcdef"
	otherID   = "fedcba9876543210fedcba9876543210"
)

// stub is a platform that verifies every request with the test verifier and implements just
// enrolment, heartbeat and key rotation.
type stub struct {
	mu           sync.Mutex
	now          func() time.Time // the agent's clock, see newBox
	st           *signingtest.State
	url          string
	tokenUsed    bool
	paths        []string            // every request path, in order
	verdicts     []string            // the verifier's verdict for each
	rotateStatus int                 // when set, answer a rotation with this status ...
	rotateApply  bool                // ... and apply it anyway (a lost response)
	rotateCode   string              // the error code of rotateStatus; "" is internal_error
	bare         bool                // answer rotateStatus as a proxy does, without the contract's error body
	noProof      bool                // an older platform: it knows no `proof` and refuses the body
	rotations    []map[string]string // the body of every accepted-for-reading rotation request
	bodies       [][]byte            // every request body
	onRotate     func()              // runs when a rotation request arrives, before it is judged
	heartbeat    func() (int, string)
	tasks        [][]byte          // served by tasks/next, oldest first
	results      []string          // "<task id>/<state>" of every result post
	dist         map[string][]byte // served unsigned under /agent/v1/dist/
}

func newStub(t *testing.T) *stub {
	t.Helper()
	s := &stub{now: time.Now, st: &signingtest.State{
		Keys: map[string]string{}, SeenNonces: map[string]bool{}, Revoked: map[string]bool{},
		Min: 1, Max: 1, RecordNonces: true,
	}}
	srv := httptest.NewServer(http.HandlerFunc(s.serve))
	t.Cleanup(srv.Close)
	s.url = srv.URL
	return s
}

func reply(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func (s *stub) apiError(w http.ResponseWriter, status int, code string) {
	reply(w, status, map[string]any{"error": map[string]any{"code": code, "message": "test", "server_time_ms": s.now().UnixMilli()}})
}

func (s *stub) serve(w http.ResponseWriter, r *http.Request) {
	body, _ := io.ReadAll(r.Body)
	s.mu.Lock()
	defer s.mu.Unlock()
	if name, ok := strings.CutPrefix(r.URL.Path, "/agent/v1/dist/"); ok { // public files, not signed
		s.paths = append(s.paths, r.URL.Path)
		if data, found := s.dist[name]; found {
			w.Write(data)
		} else {
			http.NotFound(w, r)
		}
		return
	}
	s.st.Now = s.now().Unix()
	s.st.KeyFromBody = r.URL.Path == "/agent/v1/enroll"
	verdict := signingtest.Verify(signingtest.Request{Method: r.Method, Target: r.URL.RequestURI(), Header: r.Header, Body: body}, s.st)
	s.paths, s.verdicts = append(s.paths, r.URL.Path), append(s.verdicts, verdict)
	s.bodies = append(s.bodies, body)
	if verdict != "" {
		s.apiError(w, 401, verdict)
		return
	}
	now := map[string]any{"server_time_ms": s.now().UnixMilli(), "protocol": client.Range{Min: 1, Max: 1}}
	var doc map[string]string
	_ = json.Unmarshal(body, &doc)
	switch r.URL.Path {
	case "/agent/v1/enroll":
		if doc["token"] != token || s.tokenUsed {
			s.apiError(w, 401, "invalid_enrollment_token")
			return
		}
		s.tokenUsed = true
		s.st.Keys[agentID] = doc["public_key"]
		now["agent_id"] = agentID
		reply(w, 200, now)
	case "/agent/v1/heartbeat":
		if s.heartbeat != nil {
			if status, code := s.heartbeat(); status != 200 {
				s.apiError(w, status, code)
				return
			}
		}
		reply(w, 200, now)
	case "/agent/v1/keys/rotate":
		s.rotations = append(s.rotations, doc)
		if s.onRotate != nil {
			s.onRotate()
		}
		if s.noProof {
			if len(doc) != 1 {
				s.apiError(w, 400, "schema_invalid")
				return
			}
		} else if !provesTheNewKey(doc, s.st.Keys[agentID]) {
			s.apiError(w, 400, "bad_request")
			return
		}
		if s.rotateStatus == 0 || s.rotateApply {
			s.st.Keys[agentID] = doc["new_public_key"]
		}
		if s.rotateStatus != 0 && s.bare {
			http.Error(w, "refused by a proxy", s.rotateStatus)
			return
		}
		if s.rotateStatus != 0 {
			s.apiError(w, s.rotateStatus, cmp.Or(s.rotateCode, "internal_error"))
			return
		}
		now["agent_id"] = agentID
		reply(w, 200, now)
	case "/agent/v1/tasks/next":
		if len(s.tasks) == 0 {
			w.WriteHeader(204)
			return
		}
		task := s.tasks[0]
		s.tasks = s.tasks[1:]
		w.Header().Set("Content-Type", "application/json")
		w.Write(task)
	default:
		if parts := strings.Split(r.URL.Path, "/"); len(parts) == 6 && parts[3] == "tasks" && parts[5] == "result" {
			var result struct {
				State string `json:"state"`
			}
			_ = json.Unmarshal(body, &result)
			s.results = append(s.results, parts[4]+"/"+result.State)
			reply(w, 200, map[string]string{"status": "recorded", "fence": "current"})
			return
		}
		s.apiError(w, 404, "bad_request")
	}
}

// provesTheNewKey is the platform's check of section 6.5, written from the text.
func provesTheNewKey(doc map[string]string, old string) bool {
	pub, _ := base64.StdEncoding.DecodeString(doc["new_public_key"])
	proof, _ := base64.StdEncoding.DecodeString(doc["proof"])
	text := "shiso-agent-key-rotation-v1\n" + agentID + "\n" + old + "\n" + doc["new_public_key"]
	return len(doc) == 2 && doc["new_public_key"] != old && len(pub) == ed25519.PublicKeySize && ed25519.Verify(pub, []byte(text), proof)
}

func (s *stub) platformKey() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.st.Keys[agentID]
}

// seen is a copy: the server may still write to the list.
func (s *stub) seen() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return slices.Clone(s.paths)
}

func (s *stub) count(path string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	n := 0
	for _, p := range s.paths {
		if p == path {
			n++
		}
	}
	return n
}

type box struct {
	t       *testing.T
	stub    *stub
	env     Env
	cfg     config.Config
	machine string
	logs    *bytes.Buffer
}

func newBox(t *testing.T) *box {
	t.Helper()
	dir := t.TempDir()
	b := &box{t: t, stub: newStub(t), machine: filepath.Join(dir, "machine-id"), logs: &bytes.Buffer{}}
	b.setMachineID(machineID)
	b.env = Env{
		Version: "0.1.0", Protocol: client.Range{Min: 1, Max: 1}, MachineIDPath: b.machine,
		Log: slog.New(slog.NewTextHandler(b.logs, nil)),
	}
	b.stub.now = func() time.Time { // one clock for both: with two, fastClock leaves the signature's time window
		if b.env.Clock != nil {
			return b.env.Clock.Now()
		}
		return time.Now()
	}
	b.cfg = config.Config{PlatformURL: b.stub.url, StateDir: filepath.Join(dir, "state"), KeyPath: filepath.Join(dir, "state", "agent.key")}
	return b
}

func (b *box) setMachineID(id string) {
	b.t.Helper()
	if err := os.WriteFile(b.machine, []byte(id+"\n"), 0o644); err != nil {
		b.t.Fatal(err)
	}
}

func (b *box) enroll() {
	b.t.Helper()
	if err := Enroll(context.Background(), b.env, b.cfg, token); err != nil {
		b.t.Fatal(err)
	}
}

func (b *box) key() ed25519.PrivateKey {
	b.t.Helper()
	k, err := state.LoadKey(b.cfg.KeyPath)
	if err != nil {
		b.t.Fatal(err)
	}
	return k
}

func TestEnrollStoresTheIdentityAndTheKeyNeverLeavesTheHost(t *testing.T) {
	b := newBox(t)
	b.enroll()
	e, err := state.LoadEnrolment(b.cfg.StateDir)
	if err != nil || e.AgentID != agentID || e.MachineID != machineID {
		t.Fatalf("enrolment record %+v %v", e, err)
	}
	if got, want := b.stub.platformKey(), state.PublicKey(b.key()); got != want {
		t.Fatalf("platform registered %q, the host's key is %q", got, want)
	}
	if runtime.GOOS != "windows" {
		if fi, _ := os.Stat(b.cfg.KeyPath); fi.Mode().Perm() != 0o600 {
			t.Fatalf("key mode %v, want 0600", fi.Mode().Perm())
		}
	}
	if strings.Contains(b.logs.String(), token) {
		t.Fatal("the token must never be logged")
	}
	// Repeating the command after a lost response: same key, token already spent, so the stub
	// refuses; the stored record stays as it was.
	if err := Enroll(context.Background(), b.env, b.cfg, token); err == nil || !strings.Contains(err.Error(), "enrolment token") {
		t.Fatalf("second use of the token: %v", err)
	}
	if again, _ := state.LoadEnrolment(b.cfg.StateDir); again != e {
		t.Fatalf("a refused enrolment changed the record: %+v", again)
	}
}

func TestEnrollRefusesAMalformedTokenBeforeTouchingTheDisk(t *testing.T) {
	b := newBox(t)
	err := Enroll(context.Background(), b.env, b.cfg, "short")
	if Code(err) != ExitUsage {
		t.Fatalf("got %v (code %d)", err, Code(err))
	}
	if _, statErr := os.Stat(b.cfg.KeyPath); statErr == nil {
		t.Fatal("a key was generated for a request that could not succeed")
	}
	if len(b.stub.seen()) != 0 {
		t.Fatal("a malformed token must not reach the platform")
	}
}

func TestEnrollWithAWrongTokenKeepsTheKeyButWritesNoRecord(t *testing.T) {
	b := newBox(t)
	err := Enroll(context.Background(), b.env, b.cfg, strings.Replace(token, "B", "C", -1))
	if err == nil {
		t.Fatal("wrong token must fail")
	}
	if _, err := state.LoadEnrolment(b.cfg.StateDir); !errors.Is(err, state.ErrNotEnrolled) {
		t.Fatalf("record exists after a refused enrolment: %v", err)
	}
	// The key is on disk before the first attempt, so a retry with the right token reuses it.
	first := b.key()
	b.enroll()
	if !first.Equal(b.key()) {
		t.Fatal("the key changed between attempts")
	}
}

func TestEnrollUsesAGeneratedMachineIDWhenTheSystemHasNone(t *testing.T) {
	b := newBox(t)
	b.env.MachineIDPath = filepath.Join(t.TempDir(), "missing")
	b.enroll()
	e, _ := state.LoadEnrolment(b.cfg.StateDir)
	stored, err := os.ReadFile(filepath.Join(b.cfg.StateDir, "machine-id"))
	if err != nil || strings.TrimSpace(string(stored)) != e.MachineID || len(e.MachineID) != 32 {
		t.Fatalf("record %+v, stored fallback %q (%v)", e, stored, err)
	}
	// And run accepts it: the same fallback is read again.
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	if err := Run(ctx, b.env, b.cfg); err != nil {
		t.Fatalf("run with the fallback machine id: %v", err)
	}
}

func TestRunRefusesToStartWhenTheMachineIDChanged(t *testing.T) {
	b := newBox(t)
	b.enroll()
	before := len(b.stub.seen())
	b.setMachineID(otherID)
	err := Run(context.Background(), b.env, b.cfg)
	if Code(err) != ExitWrongHost {
		t.Fatalf("got %v (code %d), want exit code %d", err, Code(err), ExitWrongHost)
	}
	if len(b.stub.seen()) != before {
		t.Fatal("the agent talked to the platform from the wrong host")
	}
	logs := b.logs.String()
	if !strings.Contains(logs, "wrong_host") || !strings.Contains(logs, otherID) || !strings.Contains(logs, machineID) {
		t.Fatalf("the log must say what happened and name both IDs:\n%s", logs)
	}
	if _, err := os.Stat(b.cfg.KeyPath); err != nil {
		t.Fatalf("the state must be left intact: %v", err)
	}
}

func TestRunRefusesWhenNotEnrolled(t *testing.T) {
	b := newBox(t)
	if err := Run(context.Background(), b.env, b.cfg); !errors.Is(err, state.ErrNotEnrolled) {
		t.Fatalf("got %v", err)
	}
}

func TestRunStopsForGoodWhenTheAgentIsRevoked(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.stub.mu.Lock()
	b.stub.st.Revoked[agentID] = true
	b.stub.mu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	start := time.Now()
	err := Run(ctx, b.env, b.cfg)
	if Code(err) != ExitRevoked {
		t.Fatalf("got %v (code %d), want exit code %d", err, Code(err), ExitRevoked)
	}
	if time.Since(start) > 5*time.Second {
		t.Fatal("a revoked agent must stop at its first refused request, not keep retrying")
	}
	if got := b.stub.count("/agent/v1/heartbeat"); got != 1 || b.stub.count("/agent/v1/tasks/next") != 0 {
		t.Fatalf("expected exactly one heartbeat and no polling, got %v", b.stub.seen()[1:])
	}
	if !strings.Contains(b.logs.String(), "agent_revoked") {
		t.Fatalf("the log must say why the agent stopped:\n%s", b.logs.String())
	}
	if _, err := os.Stat(b.cfg.KeyPath); err != nil {
		t.Fatalf("the state must be left intact: %v", err)
	}
}

func TestRunStopsWhenThePlatformSaysWrongHost(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.stub.mu.Lock()
	b.stub.heartbeat = func() (int, string) { return 403, "wrong_host" }
	b.stub.mu.Unlock()
	err := Run(context.Background(), b.env, b.cfg)
	if Code(err) != ExitWrongHost {
		t.Fatalf("got %v (code %d)", err, Code(err))
	}
}

func TestExitCodes(t *testing.T) {
	if Code(nil) != 0 || Code(errors.New("x")) != ExitFailure || Code(&ExitError{ExitRevoked, errors.New("x")}) != ExitRevoked {
		t.Fatal("Code")
	}
	// install.sh writes RestartPreventExitStatus=3 4 into the unit.
	if ExitRevoked != 3 || ExitWrongHost != 4 {
		t.Fatal("the unit file names exit codes 3 and 4")
	}
}

func TestRotateKeyReplacesTheKeyAndTheOldOneIsRefused(t *testing.T) {
	b := newBox(t)
	b.enroll()
	old := b.key()
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	fresh := b.key()
	if old.Equal(fresh) {
		t.Fatal("the key file still holds the old key")
	}
	if b.stub.platformKey() != state.PublicKey(fresh) {
		t.Fatal("the platform does not hold the new key")
	}
	if _, err := os.Stat(pendingPath(b.cfg)); !os.IsNotExist(err) {
		t.Fatalf("pending key left behind: %v", err)
	}
	if runtime.GOOS != "windows" {
		if fi, _ := os.Stat(b.cfg.KeyPath); fi.Mode().Perm() != 0o600 {
			t.Fatalf("key mode %v, want 0600", fi.Mode().Perm())
		}
	}
	// The old key is refused by the platform now, the new one works.
	c := client.New(client.Options{BaseURL: b.cfg.PlatformURL, AgentID: agentID, Key: old, MachineID: machineID, AgentVersion: "0.1.0", Protocol: b.env.Protocol})
	var ae *client.APIError
	if err := c.Heartbeat(context.Background()); !errors.As(err, &ae) || ae.Code != "invalid_signature" {
		t.Fatalf("old key: %v", err)
	}
	c.Key = fresh
	if err := c.Heartbeat(context.Background()); err != nil {
		t.Fatalf("new key: %v", err)
	}
}

func TestRotateKeyKeepsTheOldKeyWhenThePlatformRefuses(t *testing.T) {
	b := newBox(t)
	b.enroll()
	old := b.key()
	b.stub.rotateStatus = 400
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Fatal("expected the refusal")
	}
	if !old.Equal(b.key()) {
		t.Fatal("the key changed although the platform refused")
	}
	if _, err := os.Stat(pendingPath(b.cfg)); !os.IsNotExist(err) {
		t.Fatalf("pending key left behind after a definite refusal: %v", err)
	}
}

func TestRotateKeyRecoversAfterALostResponse(t *testing.T) {
	b := newBox(t)
	b.enroll()
	old := b.key()
	b.stub.rotateStatus, b.stub.rotateApply = 503, true // applied, but the agent saw an error
	err := RotateKey(context.Background(), b.env, b.cfg)
	if err == nil || !strings.Contains(err.Error(), "run rotate-key again") {
		t.Fatalf("got %v", err)
	}
	if !old.Equal(b.key()) {
		t.Fatal("the old key must stay until the new one is confirmed")
	}
	pending, perr := state.LoadKey(pendingPath(b.cfg))
	if perr != nil || b.stub.platformKey() != state.PublicKey(pending) {
		t.Fatalf("pending key must be on disk and be the one the platform holds: %v", perr)
	}
	b.stub.rotateStatus, b.stub.rotateApply = 0, false
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	if !b.key().Equal(pending) {
		t.Fatal("the pending key was not promoted")
	}
	if _, err := os.Stat(pendingPath(b.cfg)); !os.IsNotExist(err) {
		t.Fatal("pending key left behind")
	}
}

func TestRotateKeyFinishesARotationThatNeverReachedThePlatform(t *testing.T) {
	b := newBox(t)
	b.enroll()
	old := b.key()
	b.stub.rotateStatus = 503 // not applied
	if err := RotateKey(context.Background(), b.env, b.cfg); err == nil {
		t.Fatal("expected an error")
	}
	b.stub.rotateStatus = 0
	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	if old.Equal(b.key()) || b.stub.platformKey() != state.PublicKey(b.key()) {
		t.Fatal("the second run must complete the rotation")
	}
}

func TestRotateKeyWithNeitherKeyAcceptedAsksForReEnrolment(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.stub.rotateStatus, b.stub.rotateApply = 503, true
	_ = RotateKey(context.Background(), b.env, b.cfg)
	// the platform holds some third key now
	pub, _, _ := ed25519.GenerateKey(nil)
	b.stub.mu.Lock()
	b.stub.st.Keys[agentID] = base64.StdEncoding.EncodeToString(pub)
	b.stub.mu.Unlock()
	err := RotateKey(context.Background(), b.env, b.cfg)
	if err == nil || !strings.Contains(err.Error(), "enrol this host again") {
		t.Fatalf("got %v", err)
	}
}

// fastClock never really waits, so a running agent polls many times in a few milliseconds.
type fastClock struct {
	mu     sync.Mutex
	offset time.Duration
}

func (f *fastClock) Now() time.Time {
	f.mu.Lock()
	defer f.mu.Unlock()
	return time.Now().Add(f.offset)
}

func (f *fastClock) Sleep(ctx context.Context, d time.Duration) error {
	f.mu.Lock()
	f.offset += d
	f.mu.Unlock()
	time.Sleep(time.Millisecond)
	return ctx.Err()
}

func TestARunningAgentPicksUpARotatedKey(t *testing.T) {
	b := newBox(t)
	b.enroll()
	b.env.Clock = &fastClock{}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- Run(ctx, b.env, b.cfg) }()
	waitFor(t, func() bool { return b.stub.count("/agent/v1/heartbeat") >= 1 })

	if err := RotateKey(context.Background(), b.env, b.cfg); err != nil {
		t.Fatal(err)
	}
	fresh := state.PublicKey(b.key())
	// The running process still holds the old key; it must notice the file and carry on, so a
	// poll the platform accepts has to arrive after the rotation.
	waitFor(t, func() bool {
		b.stub.mu.Lock()
		defer b.stub.mu.Unlock()
		ok := b.stub.st.Keys[agentID] == fresh
		for i := len(b.stub.paths) - 1; ok && i >= 0 && b.stub.paths[i] != "/agent/v1/keys/rotate"; i-- {
			if b.stub.paths[i] == "/agent/v1/tasks/next" && b.stub.verdicts[i] == "" {
				return true
			}
		}
		return false
	})
	cancel()
	if err := <-done; err != nil {
		t.Fatalf("run ended with %v", err)
	}
}

func waitFor(t *testing.T, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(15 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatal("timed out waiting for the condition")
		}
		time.Sleep(5 * time.Millisecond)
	}
}
