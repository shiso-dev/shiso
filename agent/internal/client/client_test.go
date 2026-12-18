package client

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/signing/signingtest"
)

const agentID = "00000000-0000-4000-8000-00000000000a"

// fakeClock is virtual time: Sleep returns at once and moves the clock forward.
type fakeClock struct {
	mu sync.Mutex
	t  time.Time
}

func (f *fakeClock) Now() time.Time {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.t
}

func (f *fakeClock) Sleep(ctx context.Context, d time.Duration) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	f.mu.Lock()
	f.t = f.t.Add(d)
	f.mu.Unlock()
	return nil
}

type rec struct {
	at      time.Time
	method  string
	path    string
	verdict string // the verifier's error code, "" when the signature verified
	header  http.Header
	body    []byte
}

// harness is a stub platform that verifies every request with the test verifier.
type harness struct {
	t       *testing.T
	clock   *fakeClock
	state   *signingtest.State
	offset  time.Duration // server clock minus agent clock
	respond func(n int, r rec, w http.ResponseWriter)
	cancel  context.CancelFunc
	stopAt  int
	mu      sync.Mutex
	recs    []rec
	client  *Client
	logs    *bytes.Buffer
	tasks   [][]byte // written by OnTask on the client goroutine only
}

func newHarness(t *testing.T, own Range) *harness {
	t.Helper()
	pub, key, _ := ed25519.GenerateKey(nil)
	h := &harness{t: t, clock: &fakeClock{t: time.Unix(1792584000, 0)}, logs: &bytes.Buffer{}}
	h.state = &signingtest.State{
		Keys:         map[string]string{agentID: b64(pub)},
		SeenNonces:   map[string]bool{},
		Revoked:      map[string]bool{},
		Min:          1,
		Max:          1,
		RecordNonces: true,
	}
	srv := httptest.NewServer(http.HandlerFunc(h.serve))
	t.Cleanup(srv.Close)
	h.client = New(Options{
		BaseURL: srv.URL, AgentID: agentID, Key: key, MachineID: "0123456789abcdef0123456789abcdef",
		AgentVersion: "0.1.0", Protocol: own, Clock: h.clock,
		Log:    slog.New(slog.NewTextHandler(h.logs, &slog.HandlerOptions{Level: slog.LevelDebug})),
		OnTask: func(_ context.Context, body []byte) error { h.tasks = append(h.tasks, body); return nil },
	})
	return h
}

func b64(pub ed25519.PublicKey) string { return base64.StdEncoding.EncodeToString(pub) }

func (h *harness) serverNow() time.Time { return h.clock.Now().Add(h.offset) }

func (h *harness) serve(w http.ResponseWriter, r *http.Request) {
	body, _ := io.ReadAll(r.Body)
	h.mu.Lock()
	defer h.mu.Unlock()
	h.state.Now = h.serverNow().Unix()
	rc := rec{at: h.clock.Now(), method: r.Method, path: r.URL.RequestURI(), header: r.Header.Clone(), body: body}
	rc.verdict = signingtest.Verify(signingtest.Request{Method: r.Method, Target: r.URL.RequestURI(), Header: r.Header, Body: body}, h.state)
	h.recs = append(h.recs, rc)
	n := len(h.recs)
	defer func() {
		if h.stopAt > 0 && n >= h.stopAt {
			h.cancel()
		}
	}()
	if rc.verdict != "" {
		h.fail(w, rc.verdict)
		return
	}
	h.respond(n, rc, w)
}

func (h *harness) fail(w http.ResponseWriter, code string) {
	status := map[string]int{"unsupported_protocol": 426, "bad_request": 400, "missing_signature": 401}[code]
	if status == 0 {
		status = 401
	}
	e := map[string]any{"code": code, "message": "test"}
	switch code {
	case "timestamp_out_of_window":
		e["server_time_ms"] = h.serverNow().UnixMilli()
	case "unsupported_protocol":
		e["supported_protocol"] = Range{h.state.Min, h.state.Max}
		w.Header().Set("Shiso-Agent-Protocol-Supported", fmt.Sprintf("%d-%d", h.state.Min, h.state.Max))
	}
	writeJSON(w, status, map[string]any{"error": e})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func (h *harness) heartbeatOK(w http.ResponseWriter) {
	writeJSON(w, 200, map[string]any{"agent_id": agentID, "server_time_ms": h.serverNow().UnixMilli(), "protocol": Range{1, 1}})
}

// run drives the client until the stub has seen stopAt requests.
func (h *harness) run(stopAt int) error {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	ctx, h.cancel = context.WithCancel(ctx)
	h.stopAt = stopAt
	return h.client.Run(ctx)
}

func gaps(times []time.Time) []time.Duration {
	var out []time.Duration
	for i := 1; i < len(times); i++ {
		out = append(out, times[i].Sub(times[i-1]))
	}
	return out
}

func TestSignedHeartbeatsAndPollsVerify(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path == heartbeatPath {
			h.heartbeatOK(w)
			return
		}
		w.WriteHeader(204)
	}
	if err := h.run(60); err != nil {
		t.Fatal(err)
	}
	var hbTimes, pollTimes []time.Time
	for i, r := range h.recs {
		if r.verdict != "" {
			t.Fatalf("request %d %s %s failed verification: %s", i, r.method, r.path, r.verdict)
		}
		if r.header.Get("Shiso-Agent-Protocol") != "1" {
			t.Fatalf("request %d: protocol header %q", i, r.header.Get("Shiso-Agent-Protocol"))
		}
		switch {
		case r.method == "POST" && r.path == heartbeatPath:
			hbTimes = append(hbTimes, r.at)
		case r.method == "GET" && r.path == nextTaskPath:
			pollTimes = append(pollTimes, r.at)
		default:
			t.Fatalf("unexpected request %s %s", r.method, r.path)
		}
	}
	if h.recs[0].path != heartbeatPath {
		t.Fatal("the first request must be a heartbeat")
	}
	if len(hbTimes) < 3 {
		t.Fatalf("only %d heartbeats in 60 requests", len(hbTimes))
	}
	for _, g := range gaps(hbTimes) {
		if g < 24*time.Second || g > 36*time.Second {
			t.Fatalf("heartbeat gap %v outside 30 s +-20 %%", g)
		}
	}
	for _, g := range gaps(pollTimes) {
		if g < 3*time.Second || g > 5*time.Second {
			t.Fatalf("poll gap %v outside 3-5 s", g)
		}
	}
	// Body is exactly the heartbeat schema's required members, with an empty unfinished list.
	var hb map[string]json.RawMessage
	if err := json.Unmarshal(h.recs[0].body, &hb); err != nil || len(hb) != 5 {
		t.Fatalf("heartbeat body %s (%v)", h.recs[0].body, err)
	}
	if string(hb["unfinished"]) != "[]" || string(hb["machine_id"]) != `"0123456789abcdef0123456789abcdef"` || string(hb["clock_skew_ms"]) != "0" {
		t.Fatalf("heartbeat body %s", h.recs[0].body)
	}
	if len(h.recs[1].body) != 0 {
		t.Fatal("tasks/next must have no body")
	}
}

func TestJitterBounds(t *testing.T) {
	loP, hiP := time.Hour, time.Duration(0)
	loH, hiH := time.Hour, time.Duration(0)
	for i := 0; i < 200000; i++ {
		p, hb := PollInterval(), HeartbeatInterval()
		if p < 3*time.Second || p > 5*time.Second || hb < 24*time.Second || hb > 36*time.Second {
			t.Fatalf("out of bounds: poll %v heartbeat %v", p, hb)
		}
		loP, hiP, loH, hiH = min(loP, p), max(hiP, p), min(loH, hb), max(hiH, hb)
	}
	// Uniform, not constant: the whole range gets used.
	if loP > 3*time.Second+20*time.Millisecond || hiP < 5*time.Second-20*time.Millisecond ||
		loH > 24*time.Second+100*time.Millisecond || hiH < 36*time.Second-100*time.Millisecond {
		t.Fatalf("jitter does not span the range: poll %v..%v heartbeat %v..%v", loP, hiP, loH, hiH)
	}
}

func TestImmediateRepollAfterATask(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	task := `{"task_id":"22222222-2222-4222-8222-222222222222"}`
	pollCount := 0
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path == heartbeatPath {
			h.heartbeatOK(w)
			return
		}
		if pollCount++; pollCount == 1 {
			writeJSON(w, 200, json.RawMessage(task))
			return
		}
		w.WriteHeader(204)
	}
	if err := h.run(5); err != nil {
		t.Fatal(err)
	}
	var polls []rec
	for _, r := range h.recs {
		if r.path == nextTaskPath {
			polls = append(polls, r)
		}
	}
	if len(polls) < 3 {
		t.Fatalf("only %d polls", len(polls))
	}
	if len(h.tasks) != 1 || strings.TrimSpace(string(h.tasks[0])) != task {
		t.Fatalf("OnTask got %q", h.tasks)
	}
	if g := polls[1].at.Sub(polls[0].at); g != 0 {
		t.Fatalf("second poll came %v after the task; want immediately", g)
	}
	if g := polls[2].at.Sub(polls[1].at); g < 3*time.Second || g > 5*time.Second {
		t.Fatalf("after the 204 the next poll came after %v; want 3-5 s", g)
	}
	for _, r := range h.recs {
		if r.verdict != "" {
			t.Fatalf("%s failed verification: %s", r.path, r.verdict)
		}
	}
}

func TestUnsupportedProtocolLogsRangeAndWaitsAnHour(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.state.Min, h.state.Max = 2, 3
	h.respond = func(int, rec, http.ResponseWriter) { t.Error("a request passed the verifier") }
	if err := h.run(2); err != nil {
		t.Fatal(err)
	}
	if len(h.recs) != 2 || h.recs[0].verdict != "unsupported_protocol" {
		t.Fatalf("recs: %+v", h.recs)
	}
	if g := h.recs[1].at.Sub(h.recs[0].at); g < time.Hour {
		t.Fatalf("retried after %v; the protocol forbids faster than once an hour", g)
	}
	logs := h.logs.String()
	if !strings.Contains(logs, "platform_protocol=2-3") || !strings.Contains(logs, "agent_protocol=1-1") {
		t.Fatalf("log must name both ranges:\n%s", logs)
	}
}

func TestOverlappingRangeDowngradesAndRetriesAtOnce(t *testing.T) {
	h := newHarness(t, Range{1, 2}) // starts at 2, the platform only speaks 1
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path == heartbeatPath {
			h.heartbeatOK(w)
			return
		}
		w.WriteHeader(204)
	}
	if err := h.run(3); err != nil {
		t.Fatal(err)
	}
	if h.recs[0].verdict != "unsupported_protocol" || h.recs[0].header.Get("Shiso-Agent-Protocol") != "2" {
		t.Fatalf("first request: %+v", h.recs[0])
	}
	if h.recs[1].verdict != "" || h.recs[1].header.Get("Shiso-Agent-Protocol") != "1" || !h.recs[1].at.Equal(h.recs[0].at) {
		t.Fatalf("retry: %+v", h.recs[1])
	}
}

var createdRe = regexp.MustCompile(`created=(\d+);`)
var nonceRe = regexp.MustCompile(`nonce="([^"]+)"`)

func TestClockSkewIsMeasuredAndCorrected(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.offset = 1000 * time.Second // the agent clock is far outside the 300 s window
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path == heartbeatPath {
			h.heartbeatOK(w)
			return
		}
		w.WriteHeader(204)
	}
	if err := h.run(4); err != nil {
		t.Fatal(err)
	}
	r0, r1 := h.recs[0], h.recs[1]
	if r0.verdict != "timestamp_out_of_window" || r1.verdict != "" {
		t.Fatalf("first two verdicts: %q, %q", r0.verdict, r1.verdict)
	}
	if nonceRe.FindStringSubmatch(r0.header.Get("Signature-Input"))[1] == nonceRe.FindStringSubmatch(r1.header.Get("Signature-Input"))[1] {
		t.Fatal("the retry reused the nonce")
	}
	created := createdRe.FindStringSubmatch(r1.header.Get("Signature-Input"))[1]
	if want := fmt.Sprint(r1.at.Add(h.offset).Unix()); created != want {
		t.Fatalf("corrected created = %s, want %s", created, want)
	}
	// The heartbeat response re-measured the skew; the next poll is signed with it and verifies.
	if h.recs[2].verdict != "" || h.recs[2].path != nextTaskPath {
		t.Fatalf("third request: %+v", h.recs[2])
	}
	if h.client.skewMs.Load() != 1000000 {
		t.Fatalf("skew %d ms, want 1000000", h.client.skewMs.Load())
	}
}

func TestHeartbeatReportsTheMeasuredSkew(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.offset = 90 * time.Second // inside the window: no 401, just measured
	n := 0
	ctx, cancel := context.WithCancel(context.Background())
	h.cancel = cancel
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path == heartbeatPath {
			n++
			if n == 2 {
				defer cancel()
			}
			h.heartbeatOK(w)
			return
		}
		w.WriteHeader(204)
	}
	if err := h.client.Run(ctx); err != nil {
		t.Fatal(err)
	}
	var skews []string
	for _, r := range h.recs {
		if r.path == heartbeatPath {
			var b struct {
				Skew int64 `json:"clock_skew_ms"`
			}
			_ = json.Unmarshal(r.body, &b)
			skews = append(skews, fmt.Sprint(b.Skew))
		}
	}
	if strings.Join(skews, ",") != "0,90000" {
		t.Fatalf("clock_skew_ms per heartbeat = %v, want 0 then 90000", skews)
	}
}

func TestRevokedAgentStopsTheLoop(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.state.Revoked[agentID] = true
	h.respond = func(int, rec, http.ResponseWriter) { t.Error("revoked agent got through") }
	err := h.run(0)
	var ae *APIError
	if !errors.As(err, &ae) || ae.Code != "agent_revoked" {
		t.Fatalf("Run returned %v; want the agent_revoked API error", err)
	}
	if len(h.recs) != 1 {
		t.Fatalf("%d requests; the loop must stop at the first refusal", len(h.recs))
	}
}

func TestTransientFailuresBackOffWithFullJitter(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.respond = func(n int, r rec, w http.ResponseWriter) {
		if n <= 3 {
			writeJSON(w, 503, map[string]any{"error": map[string]any{"code": "internal_error", "message": "down"}})
			return
		}
		h.heartbeatOK(w)
	}
	if err := h.run(4); err != nil {
		t.Fatal(err)
	}
	for i, ceiling := range []time.Duration{time.Second, 2 * time.Second, 4 * time.Second} {
		if g := h.recs[i+1].at.Sub(h.recs[i].at); g <= 0 || g > ceiling {
			t.Fatalf("wait %d was %v; want within (0, %v]", i+1, g, ceiling)
		}
	}
}

func TestRetryAfterIsObeyedOn429(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.respond = func(n int, r rec, w http.ResponseWriter) {
		if n == 1 {
			w.Header().Set("Retry-After", "17")
			writeJSON(w, 429, map[string]any{"error": map[string]any{"code": "rate_limited", "message": "slow down"}})
			return
		}
		h.heartbeatOK(w)
	}
	if err := h.run(2); err != nil {
		t.Fatal(err)
	}
	if g := h.recs[1].at.Sub(h.recs[0].at); g != 17*time.Second {
		t.Fatalf("waited %v after Retry-After: 17", g)
	}
}

func TestBackoffCeiling(t *testing.T) {
	for f := 1; f < 20; f++ {
		want := min(time.Duration(60)*time.Second, time.Second<<min(f-1, 10))
		for i := 0; i < 200; i++ {
			if d := backoff(f); d <= 0 || d > want {
				t.Fatalf("backoff(%d) = %v, ceiling %v", f, d, want)
			}
		}
	}
}

func TestHeartbeatFirstAfterAConnectionFailure(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.respond = func(n int, r rec, w http.ResponseWriter) {
		w.Header().Set("Connection", "close") // a fresh connection per request: Go would silently retry a GET on a reused one
		switch {
		case r.path == heartbeatPath:
			h.heartbeatOK(w)
		case n == 2: // the first poll: the connection drops
			panic(http.ErrAbortHandler)
		default:
			w.WriteHeader(204)
		}
	}
	if err := h.run(4); err != nil {
		t.Fatal(err)
	}
	if h.recs[1].path != nextTaskPath || h.recs[2].path != heartbeatPath || h.recs[3].path != nextTaskPath {
		t.Fatalf("request order: %v", []string{h.recs[0].path, h.recs[1].path, h.recs[2].path, h.recs[3].path})
	}
}
