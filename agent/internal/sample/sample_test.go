package sample

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

const schemaDir = "../../../docs/protocol/schemas/"

func loadSchema(t *testing.T, name string) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(schemaDir + name)
	if err != nil {
		t.Fatal(err)
	}
	var m map[string]any
	if err := json.Unmarshal(raw, &m); err != nil {
		t.Fatal(err)
	}
	return m
}

func quiet() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

// sampleKeyPattern is the pattern sample.json gives to the keys of `values`.
func sampleKeyPattern(t *testing.T) *regexp.Regexp {
	s := loadSchema(t, "sample.json")
	pn := s["properties"].(map[string]any)["values"].(map[string]any)["propertyNames"].(map[string]any)
	return regexp.MustCompile(pn["pattern"].(string))
}

// (a) the one list: every host metric of the agent is a key of sample.json, and nothing else is.
func TestHostMetricsAreTheListInSampleJSON(t *testing.T) {
	pattern := loadSchema(t, "sample.json")["properties"].(map[string]any)["values"].(map[string]any)["propertyNames"].(map[string]any)["pattern"].(string)
	m := regexp.MustCompile(`host\\\.\(([^)]*)\)`).FindStringSubmatch(strings.ReplaceAll(pattern, `\\`, `\`))
	if m == nil {
		t.Fatal("no host list in the schema pattern")
	}
	if got := strings.Join(HostMetrics, "|"); got != m[1] {
		t.Fatalf("agent list differs from sample.json\nagent: %s\nschema: %s", got, m[1])
	}
	if len(HostMetrics) > 22 {
		t.Fatal("about 20 host values")
	}
}

func TestASampleTakenNowFitsTheSchema(t *testing.T) {
	s := New("/nonexistent", nil, quiet())
	smp := s.Take(context.Background(), time.Now())
	re := sampleKeyPattern(t)
	if len(smp.Values) > MaxValues || len(smp.Values) == 0 {
		t.Fatalf("%d values", len(smp.Values))
	}
	for k, v := range smp.Values {
		if !re.MatchString(k) || v < 0 {
			t.Fatalf("value %q=%d is not allowed by sample.json", k, v)
		}
	}
	max := loadSchema(t, "sample.json")["properties"].(map[string]any)["values"].(map[string]any)["maxProperties"].(float64)
	if int(max) != MaxValues {
		t.Fatalf("MaxValues %d differs from the schema %v", MaxValues, max)
	}
}

func TestProbeRulesMatchTheResponseSchema(t *testing.T) {
	def := loadSchema(t, "heartbeat-response.json")["$defs"].(map[string]any)["probe"].(map[string]any)["properties"].(map[string]any)
	if got := def["id"].(map[string]any)["pattern"].(string); got != idRe.String() {
		t.Fatalf("id pattern %s vs %s", idRe, got)
	}
	if _, has := def["target"]; has || len(def) != 1 {
		t.Fatal("the platform's reply names probes by id only")
	}
}

// (b) a probe that is not on the host's own list is never run, and is counted.
func TestAProbeTheHostDidNotListIsRefusedAndCounted(t *testing.T) {
	hits := 0
	srv := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { hits++ }))
	defer srv.Close()
	list := filepath.Join(t.TempDir(), "targets")
	os.WriteFile(list, []byte("# the host's own\nok tcp 127.0.0.1:1\n"), 0o644)
	s := New(list, nil, quiet())
	free := fmt.Sprintf(`{"id":"evil","kind":"http","target":%q}`, srv.URL) // the platform cannot name a target
	notListed := `{"id":"nope"}`
	listed := `{"id":"ok"}`
	bad := `{"id":"x y"}`
	extra := `{"id":"u","cmd":"rm"}`
	s.Configure([]json.RawMessage{json.RawMessage(free), json.RawMessage(notListed), json.RawMessage(listed), json.RawMessage(bad), json.RawMessage(extra)}, 60)
	s.Take(context.Background(), time.Now())
	if hits != 0 {
		t.Fatal("the agent probed a target that is not on its host list")
	}
	if s.Refused.Load() != 1 || s.Invalid.Load() != 3 {
		t.Fatalf("refused %d invalid %d", s.Refused.Load(), s.Invalid.Load())
	}
	if probes, _ := s.settings(); len(probes) != 1 || probes[0].ID != "ok" {
		t.Fatalf("probes kept: %v", probes)
	}
}

func TestMoreThanTwoHundredProbesAreCut(t *testing.T) {
	var raw []json.RawMessage
	for i := 0; i < MaxProbes+5; i++ {
		raw = append(raw, json.RawMessage(fmt.Sprintf(`{"id":"p%d"}`, i)))
	}
	allowed := Allowlist{}
	for i := 0; i < MaxProbes+5; i++ {
		id := fmt.Sprintf("p%d", i)
		allowed[id] = Probe{ID: id, Kind: KindTCP, Target: "127.0.0.1:1"}
	}
	acc := Accept(raw, allowed, func(string) {})
	if len(acc.Probes) != MaxProbes || acc.Invalid != 5 {
		t.Fatalf("%d kept, %d invalid", len(acc.Probes), acc.Invalid)
	}
}

func TestTheIntervalIsClampedToTheLowest(t *testing.T) {
	s := New("/nonexistent", nil, quiet())
	s.Configure(nil, 5)
	if _, d := s.settings(); d != MinInterval*time.Second {
		t.Fatalf("interval %v", d)
	}
}

// (c) the platform is down for 15 minutes: 15 samples are taken, 10 are kept, `dropped` says 5.
func TestTheQueueIsBounded(t *testing.T) {
	var q Queue
	for i := 0; i < 15; i++ {
		q.Push(Sample{AtMS: int64(i), Values: map[string]int64{}})
	}
	items, dropped := q.Pending()
	if len(items) != QueueMax || dropped != 5 || items[0].AtMS != 5 {
		t.Fatalf("kept %d, dropped %d, oldest %d", len(items), dropped, items[0].AtMS)
	}
	q.Push(Sample{AtMS: 99}) // taken while the batch is in flight (the oldest is dropped)
	q.Ack(items, dropped)
	rest, left := q.Pending()
	if len(rest) != 1 || rest[0].AtMS != 99 || left != 1 {
		t.Fatalf("after ack: %v dropped %d", rest, left)
	}
}

// (d) the probes against a local server.
func TestHTTPProbe(t *testing.T) {
	big := strings.Repeat("a", MaxBodyBytes) + "late-text"
	mux := http.NewServeMux()
	mux.HandleFunc("/ok", func(w http.ResponseWriter, _ *http.Request) { io.WriteString(w, "hello Odoo login") })
	mux.HandleFunc("/redirect", func(w http.ResponseWriter, r *http.Request) { http.Redirect(w, r, "/ok", http.StatusFound) })
	mux.HandleFunc("/boom", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(503) })
	mux.HandleFunc("/big", func(w http.ResponseWriter, _ *http.Request) { io.WriteString(w, big) })
	srv := httptest.NewServer(mux)
	defer srv.Close()
	run := func(path, expect, method string) Result {
		return HTTPProbe(context.Background(), Probe{ID: "p", Kind: KindHTTP, Target: srv.URL + path, Expect: expect, Method: method})
	}
	if r := run("/ok", "", ""); r["http_status"] != 200 || r["http_ms"] < 0 || len(r) != 2 {
		t.Fatalf("ok: %v", r)
	}
	if r := run("/redirect", "", ""); r["http_status"] != 302 {
		t.Fatalf("redirect was followed: %v", r)
	}
	if r := run("/boom", "", "HEAD"); r["http_status"] != 503 {
		t.Fatalf("boom: %v", r)
	}
	if r := run("/ok", "Odoo login", ""); r["check_ok"] != 1 {
		t.Fatalf("match: %v", r)
	}
	if r := run("/ok", "missing", ""); r["check_ok"] != 0 || len(r) != 3 { // only match or no match, never the text
		t.Fatalf("no match: %v", r)
	}
	if r := run("/big", "late-text", ""); r["check_ok"] != 0 {
		t.Fatalf("read past 64 KiB: %v", r)
	}
	srv.Close()
	if r := run("/ok", "", ""); r["http_status"] != 0 {
		t.Fatalf("closed server: %v", r)
	}
}

func TestHTTPProbeTimesOutAfterTheLimit(t *testing.T) {
	release := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { <-release }))
	defer srv.Close()
	defer close(release)
	start := time.Now()
	r := HTTPProbe(context.Background(), Probe{Kind: KindHTTP, Target: srv.URL})
	if r["http_status"] != 0 || time.Since(start) > ProbeTimeout+2*time.Second {
		t.Fatalf("%v after %v", r, time.Since(start))
	}
}

func TestTCPProbe(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := l.Addr().String()
	if r := TCPProbe(context.Background(), Probe{Target: addr}); r["tcp_ok"] != 1 {
		t.Fatalf("listening: %v", r)
	}
	l.Close()
	if r := TCPProbe(context.Background(), Probe{Target: addr}); r["tcp_ok"] != 0 {
		t.Fatalf("closed: %v", r)
	}
}

type fakeHelper struct{}

func (fakeHelper) SystemdShow(_ context.Context, unit string, _ ...string) (string, error) {
	return "ActiveState=active\nNRestarts=2\nMemoryCurrent=[not set]\n", nil
}
func (fakeHelper) DockerGet(_ context.Context, path string) (int, []byte, error) {
	return 200, []byte(`{"State":{"Running":true},"RestartCount":4,"Config":{"Env":["SECRET=1"]}}`), nil
}

func TestServiceProbesReadOnlyStateRestartsAndMemory(t *testing.T) {
	u := UnitProbe(context.Background(), fakeHelper{}, Probe{Kind: KindUnit, Target: "odoo.service"})
	if u["state"] != 1 || u["restarts"] != 2 || len(u) != 2 {
		t.Fatalf("unit: %v", u)
	}
	c := ContainerProbe(context.Background(), fakeHelper{}, Probe{Kind: KindContainer, Target: "0123456789ab"})
	if c["state"] != 1 || c["restarts"] != 4 || len(c) != 2 {
		t.Fatalf("container: %v", c)
	}
}

// (e) what one sampling costs on a quiet host; recorded in the evidence, no gate.
func BenchmarkTake(b *testing.B) {
	s := New("/nonexistent", nil, quiet())
	for i := 0; i < b.N; i++ {
		s.Take(context.Background(), time.Now())
	}
}

// S1: the checked text and the method are in the host file; the platform cannot choose them.
func TestTheHostFileCarriesTheCheckedTextAndTheMethod(t *testing.T) {
	list := filepath.Join(t.TempDir(), "targets")
	os.WriteFile(list, []byte("web http http://127.0.0.1:8069/login method=GET expect=Odoo, the login page\nbox tcp 127.0.0.1:5432\n"), 0o644)
	got, err := LoadAllowlist(list)
	if err != nil {
		t.Fatal(err)
	}
	if w := got["web"]; w.Expect != "Odoo, the login page" || w.Method != "GET" || w.Kind != KindHTTP {
		t.Fatalf("web: %+v", w)
	}
	for name, text := range map[string]string{
		"missing field": "web http\n",
		"bad kind":      "web ftp x:1\n",
		"head expect":   "web http http://a/ method=HEAD expect=x\n",
	} {
		os.WriteFile(list, []byte("# first line\n"+text), 0o644)
		if _, err := LoadAllowlist(list); err == nil || !strings.Contains(err.Error(), "line 2") {
			t.Errorf("%s: %v", name, err)
		}
	}
}

type hangingHelper struct{}

func (hangingHelper) SystemdShow(ctx context.Context, _ string, _ ...string) (string, error) {
	<-ctx.Done()
	return "", ctx.Err()
}
func (hangingHelper) DockerGet(ctx context.Context, _ string) (int, []byte, error) {
	<-ctx.Done()
	return 0, nil, ctx.Err()
}

// S5: a hung helper call ends at the probe timeout, and a whole round ends well inside the interval.
func TestServiceProbesEndAtTheProbeTimeout(t *testing.T) {
	old := ProbeTimeout
	ProbeTimeout = 100 * time.Millisecond
	defer func() { ProbeTimeout = old }()
	start := time.Now()
	r := UnitProbe(context.Background(), hangingHelper{}, Probe{Kind: KindUnit, Target: "odoo.service"})
	c := ContainerProbe(context.Background(), hangingHelper{}, Probe{Kind: KindContainer, Target: "0123456789ab"})
	if r["state"] != 0 || c["state"] != 0 || time.Since(start) > 2*time.Second {
		t.Fatalf("%v %v after %v", r, c, time.Since(start))
	}
}

func TestARoundEndsBelowTheInterval(t *testing.T) {
	s := New("/nonexistent", hangingHelper{}, quiet())
	s.interval = 400 * time.Millisecond // below the real minimum, only to keep the test short
	for i := 0; i < 20; i++ {
		id := fmt.Sprintf("u%d", i)
		s.probes = append(s.probes, Probe{ID: id, Kind: KindUnit, Target: "odoo.service"})
	}
	start := time.Now()
	smp := s.Take(context.Background(), time.Now())
	if took := time.Since(start); took >= s.interval {
		t.Fatalf("the round took %v, the interval is %v", took, s.interval)
	}
	if _, ok := smp.Values["host.uptime_s"]; !ok {
		t.Fatal("the host values are missing")
	}
}

// S7: a duplicate id would let one probe's values overwrite another's; the load names the line.
func TestADuplicateOrReservedIDIsRefusedWithItsLine(t *testing.T) {
	list := filepath.Join(t.TempDir(), "targets")
	for name, text := range map[string]string{
		"duplicate": "a tcp 127.0.0.1:1\nb tcp 127.0.0.1:2\na tcp 127.0.0.1:3\n",
		"reserved":  "a tcp 127.0.0.1:1\nb tcp 127.0.0.1:2\nhost tcp 127.0.0.1:3\n",
	} {
		os.WriteFile(list, []byte(text), 0o644)
		if _, err := LoadAllowlist(list); err == nil || !strings.Contains(err.Error(), "line 3") {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// S3: a file the group or others can write is not trusted: whoever can write it picks the targets.
func TestAWritableHostFileIsRefused(t *testing.T) {
	list := filepath.Join(t.TempDir(), "targets")
	os.WriteFile(list, []byte("a tcp 127.0.0.1:1\n"), 0o644)
	if _, err := LoadAllowlist(list); err != nil {
		t.Fatalf("0644 is the intended mode: %v", err)
	}
	for _, mode := range []os.FileMode{0o664, 0o646, 0o666} {
		os.Chmod(list, mode)
		if _, err := LoadAllowlist(list); err == nil || !strings.Contains(err.Error(), "writable") {
			t.Errorf("mode %o: %v", mode, err)
		}
	}
}
