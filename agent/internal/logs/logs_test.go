package logs

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"
)

// fake is a host: one file that can grow and rotate, one container, one journal.
type fake struct {
	mu      sync.Mutex
	file    []byte
	gen     string
	docker  string
	journal []string // JSON entries, oldest first
	block   bool     // every call waits for the context
	calls   int
	cursors []string // journal cursors the reader sent
	since   []int64  // since of each container read
}

func (f *fake) wait(ctx context.Context) error {
	f.mu.Lock()
	f.calls++
	b := f.block
	f.mu.Unlock()
	if b {
		<-ctx.Done()
		return ctx.Err()
	}
	return nil
}

func (f *fake) DockerLogs(ctx context.Context, name string, since, until int64, limit int) ([]byte, string, bool, error) {
	if err := f.wait(ctx); err != nil {
		return nil, "", false, err
	}
	f.since = append(f.since, since)
	var out []string
	for _, l := range strings.SplitAfter(f.docker, "\n") { // like Docker: lines at or after since
		stamp, _, _ := strings.Cut(l, " ")
		if at, err := time.Parse(time.RFC3339Nano, stamp); err != nil || at.Unix() >= since {
			out = append(out, l)
		}
	}
	return []byte(strings.Join(out, "")), f.gen, false, nil
}

func (f *fake) JournalRead(ctx context.Context, unit, cursor string, since, until int64, limit int) ([]byte, bool, error) {
	if err := f.wait(ctx); err != nil {
		return nil, false, err
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.cursors = append(f.cursors, cursor)
	out := f.journal
	if cursor != "" {
		out = nil
		seen := false
		for _, e := range f.journal {
			if seen {
				out = append(out, e)
			}
			seen = seen || strings.Contains(e, `"__CURSOR":"`+cursor+`"`)
		}
	} else if len(out) > limit {
		out = out[len(out)-limit:]
	}
	return []byte(strings.Join(out, "\n") + "\n"), false, nil
}

func (f *fake) FileTail(ctx context.Context, path string, offset int64, limit int) (Chunk, error) {
	if err := f.wait(ctx); err != nil {
		return Chunk{}, err
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	size := int64(len(f.file))
	start := offset
	if offset < 0 {
		start = max(size-int64(limit), 0)
	}
	c := Chunk{Start: start, Size: size, Generation: f.gen}
	if start < size {
		c.Data = append([]byte(nil), f.file[start:min(size, start+int64(limit))]...)
	}
	return c, nil
}

func (f *fake) Newest(ctx context.Context, pattern string) (string, error) {
	return "/var/log/x.log", nil
}

func (f *fake) append(lines ...string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.file = append(f.file, []byte(strings.Join(lines, "\n")+"\n")...)
}

func newFake() *fake { return &fake{gen: "g1"} }

func odoo(sev, msg string) string {
	return fmt.Sprintf("2026-12-22 10:00:00,123 1 %s db odoo.x: %s", sev, msg)
}

var fileQuery = Query{Kind: KindFile, Ref: "/var/log/x.log", Limit: 100}

func texts(r Reply) []string {
	var out []string
	for _, l := range r.Lines {
		out = append(out, l.Text)
	}
	return out
}

func read(t *testing.T, b Backend, q Query) Reply {
	t.Helper()
	r, err := Reader{Backend: b, Limits: DefaultLimits()}.Read(context.Background(), q)
	if err != nil {
		t.Fatalf("%+v: %v", q, err)
	}
	return r
}

func refused(t *testing.T, r Reader, q Query, code string) {
	t.Helper()
	_, err := r.Read(context.Background(), q)
	var ref *Refused
	if !errors.As(err, &ref) || ref.Code != code {
		t.Fatalf("%+v: want refusal %s, got %v", q, code, err)
	}
}

// (a) a secret leaves the agent as [redacted], in a read, a search and an export, and a search
// for the secret itself finds nothing (redaction comes before the search).
func TestSecretsAreRedactedBeforeAnythingLeaves(t *testing.T) {
	const s = "hunter2supersecret"
	f := newFake()
	f.append(
		odoo("INFO", "connecting to postgres://odoo:"+s+"@db:5432/acme"),
		odoo("INFO", "token="+s+" refreshed"),
		odoo("INFO", "GET /web?login=a&password="+s+"&x=1"),
		odoo("INFO", "Authorization: Bearer "+s),
		odoo("INFO", "authorization: "+s),
	)
	for name, q := range map[string]Query{
		"read": fileQuery, "search": {Kind: KindFile, Ref: fileQuery.Ref, Limit: 100, Text: "connecting"},
		"regex": {Kind: KindFile, Ref: fileQuery.Ref, Limit: 100, Regex: "GET|token"},
	} {
		r := read(t, f, q)
		all := strings.Join(texts(r), "\n")
		if strings.Contains(all, s) || !strings.Contains(all, "[redacted]") || len(r.Lines) == 0 {
			t.Errorf("%s: %q", name, all)
		}
	}
	if r := read(t, f, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 100, Text: s}); len(r.Lines) != 0 {
		t.Errorf("the secret can be probed by search: %q", texts(r))
	}
}

// (b) every bound is refused or cut, with the reason.
func TestBoundsHold(t *testing.T) {
	f := newFake()
	lim := DefaultLimits()
	rd := Reader{Backend: f, Limits: lim}

	long := odoo("INFO", strings.Repeat("A", 40<<10))
	f.append(long)
	r := read(t, f, fileQuery)
	if len(r.Lines) != 1 || len(r.Lines[0].Text) > lim.MaxLineBytes+len(Truncated)+len("[redacted]") || !strings.HasSuffix(r.Lines[0].Text, Truncated) {
		t.Fatalf("a long line is cut and marked: %d", len(r.Lines[0].Text))
	}

	g := newFake()
	for i := 0; i < 300; i++ {
		g.append(odoo("INFO", fmt.Sprint(i, strings.Repeat("b", 10<<10))))
	}
	r = read(t, g, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 300})
	size := 0
	for _, l := range r.Lines {
		size += len(l.Text)
	}
	if size > lim.MaxReplyBytes || !r.Truncated || len(r.Lines) == 0 {
		t.Fatalf("an oversize reply is cut and says so: %d bytes, truncated=%v", size, r.Truncated)
	}

	refused(t, rd, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Regex: strings.Repeat("a", 257)}, "regex_too_long")
	refused(t, rd, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Regex: "(unclosed"}, "regex_invalid")
	refused(t, rd, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Regex: `(?=x)`}, "regex_invalid") // RE2 has no lookahead
	refused(t, rd, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: lim.MaxLines + 1}, "bad_limit")
	refused(t, rd, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Since: 1000, Until: 1000 + 25*3600}, "range_too_large")
	refused(t, rd, Query{Kind: "shell", Ref: "x", Limit: 10}, "bad_source")

	// a pattern that backtracks catastrophically elsewhere finishes at once
	h := newFake()
	h.append(odoo("INFO", strings.Repeat("a", 30)+"b"))
	start := time.Now()
	read(t, h, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Regex: `(a+)+$`})
	if time.Since(start) > 2*time.Second {
		t.Fatal("the regex engine backtracks")
	}
}

func TestScanLimitAndTimeLimit(t *testing.T) {
	f := newFake()
	for i := 0; i < 200; i++ {
		f.append(odoo("INFO", fmt.Sprint("filler line ", i)))
	}
	lim := DefaultLimits()
	lim.MaxScanBytes, lim.ChunkBytes = 2000, 500
	r, err := Reader{Backend: f, Limits: lim}.Read(context.Background(), Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Text: "no-such-text"})
	if err != nil || !r.ScanLimitHit || len(r.Lines) != 0 {
		t.Fatalf("scan limit: %+v %v", r, err)
	}
	f.block = true
	lim = DefaultLimits()
	lim.SearchTime = 50 * time.Millisecond
	r, err = Reader{Backend: f, Limits: lim}.Read(context.Background(), fileQuery)
	if err != nil || !r.TimeLimitHit {
		t.Fatalf("time limit: %+v %v", r, err)
	}
}

func TestTracebackIsOneGroupAndNeverSplitByTheLimit(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "one"), odoo("INFO", "two"), odoo("ERROR", "boom"),
		"Traceback (most recent call last):", `  File "/odoo/x.py", line 3, in f`, "    raise X", `File "y.py"`, odoo("INFO", "last"))
	q := fileQuery
	q.Limit = 2
	r := read(t, f, q)
	if len(r.Lines) != 2 || !strings.HasPrefix(r.Lines[0].Text, odoo("ERROR", "boom")) || strings.Count(r.Lines[0].Text, "\n") != 4 {
		t.Fatalf("%q", texts(r))
	}
	if r.Lines[0].Severity != "error" || r.Lines[1].Severity != "info" || !r.Truncated {
		t.Fatalf("%+v", r.Lines)
	}
}

func TestSeverityFromOdooPostgresNginxAndJournal(t *testing.T) {
	for text, want := range map[string]string{
		odoo("WARNING", "x"): "warning", odoo("CRITICAL", "x"): "critical", odoo("DEBUG", "x"): "debug",
		"2026-12-22 10:00:00.123 UTC [77] LOG:  checkpoint":             "info",
		"2026-12-22 10:00:00.123 UTC [77] odoo@acme ERROR:  relation":   "error",
		"2026-12-22 10:00:00.123 UTC [77] FATAL:  password auth failed": "critical",
		"2026/12/22 10:00:00 [warn] 5#5: upstream":                      "warning",
		"2026/12/22 10:00:00 [crit] 5#5: upstream":                      "critical",
		"just some text": "unknown",
	} {
		if got := Severity(text); got != want {
			t.Errorf("%q: %s, want %s", text, got, want)
		}
	}
}

func TestSeverityFilterAndSearch(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "alpha"), odoo("WARNING", "beta"), odoo("ERROR", "gamma"), "plain unknown line")
	q := fileQuery
	q.MinSeverity = "warning"
	if got := texts(read(t, f, q)); len(got) != 2 {
		t.Fatalf("%q", got)
	}
	q = fileQuery
	q.Text = "ALPHA" // plain text search ignores case
	if got := texts(read(t, f, q)); len(got) != 1 || !strings.Contains(got[0], "alpha") {
		t.Fatalf("%q", got)
	}
	q.Text, q.Regex = "", `^2026.* (WARNING|ERROR) `
	if got := texts(read(t, f, q)); len(got) != 2 {
		t.Fatalf("%q", got)
	}
}

// (f) a tail never repeats or skips a line, and a rotation is said.
func TestCursorTailRepeatsAndSkipsNothing(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "l1"), odoo("INFO", "l2"))
	r := read(t, f, fileQuery)
	if len(r.Lines) != 2 || r.Cursor == "" {
		t.Fatalf("%+v", r)
	}
	seen := texts(r)
	f.append(odoo("INFO", "l3"), odoo("INFO", "l4"))
	q := fileQuery
	q.Cursor = r.Cursor
	r2 := read(t, f, q)
	if len(r2.Lines) != 2 || !strings.HasSuffix(r2.Lines[0].Text, "l3") || r2.Rotated {
		t.Fatalf("%+v", texts(r2))
	}
	q.Cursor = r2.Cursor
	if r3 := read(t, f, q); len(r3.Lines) != 0 || r3.Cursor != r2.Cursor {
		t.Fatalf("nothing new must be nothing: %+v", texts(r3))
	}
	// a half-written line is not consumed until its newline arrives
	f.mu.Lock()
	f.file = append(f.file, []byte("2026-12-22 10:00:01,000 1 INFO db odoo.x: par")...)
	f.mu.Unlock()
	if r4 := read(t, f, q); len(r4.Lines) != 0 {
		t.Fatalf("a partial line: %q", texts(r4))
	}
	f.mu.Lock()
	f.file = append(f.file, []byte("tial\n")...)
	f.mu.Unlock()
	r5 := read(t, f, q)
	if len(r5.Lines) != 1 || !strings.HasSuffix(r5.Lines[0].Text, "partial") {
		t.Fatalf("%q (seen %q)", texts(r5), seen)
	}
}

func TestRotationIsDetectedAndSaid(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "old1"), odoo("INFO", "old2"))
	r := read(t, f, fileQuery)
	f.mu.Lock()
	f.gen, f.file = "g2", nil
	f.mu.Unlock()
	f.append(odoo("INFO", "new1"))
	q := fileQuery
	q.Cursor = r.Cursor
	r2 := read(t, f, q)
	if !r2.Rotated || len(r2.Lines) != 1 || !strings.HasSuffix(r2.Lines[0].Text, "new1") {
		t.Fatalf("%+v", r2)
	}
	// the same file truncated in place (copytruncate) is a rotation too
	f.mu.Lock()
	f.file = nil
	f.mu.Unlock()
	f.append(odoo("INFO", "n"))
	q.Cursor = r2.Cursor
	f.mu.Lock()
	f.file = append(f.file, f.file...)
	f.mu.Unlock()
	f.mu.Lock()
	f.file = f.file[:10]
	f.mu.Unlock()
	if r3 := read(t, f, q); !r3.Rotated {
		t.Fatalf("a file shorter than the cursor is a rotation: %+v", r3)
	}
}

func TestACursorOfAnotherSourceOrGarbageIsRefused(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "x"))
	r := read(t, f, fileQuery)
	rd := Reader{Backend: f, Limits: DefaultLimits()}
	other := fileQuery
	other.Ref, other.Cursor = "/var/log/other.log", r.Cursor
	refused(t, rd, other, "bad_cursor")
	other = fileQuery
	other.Cursor = "not a cursor"
	refused(t, rd, other, "bad_cursor")
}

func TestReadsBackwardsAcrossChunksUntilEnough(t *testing.T) {
	f := newFake()
	for i := 0; i < 400; i++ {
		f.append(odoo("INFO", fmt.Sprint("line ", i)))
	}
	f.append(odoo("ERROR", "x"), "Traceback (most recent call last):", "  File \"a\"", odoo("INFO", "end"))
	lim := DefaultLimits()
	lim.ChunkBytes = 700 // many chunks, so a group can straddle two of them
	q := fileQuery
	q.Limit = 30
	r, err := Reader{Backend: f, Limits: lim}.Read(context.Background(), q)
	if err != nil || len(r.Lines) != 30 {
		t.Fatalf("%v %d", err, len(r.Lines))
	}
	for i := 1; i < len(r.Lines); i++ { // chronological, no gaps, no repeats
		if r.Lines[i].Text == r.Lines[i-1].Text {
			t.Fatal("repeat")
		}
	}
	if !strings.Contains(r.Lines[28].Text, "Traceback") || !strings.HasSuffix(r.Lines[29].Text, "end") {
		t.Fatalf("%q", texts(r)[27:])
	}
	if r.AtStart {
		t.Fatal("this read did not reach the start of the file")
	}
	q.Limit = 1000
	r, _ = Reader{Backend: f, Limits: lim}.Read(context.Background(), q)
	if len(r.Lines) != 402 || !r.AtStart || r.Oldest == 0 {
		t.Fatalf("whole file: %d lines, atStart=%v oldest=%d", len(r.Lines), r.AtStart, r.Oldest)
	}
}

func TestTimeRangeFromLineTimestamps(t *testing.T) {
	f := newFake()
	f.append("2026-12-22 09:00:00,000 1 INFO db a: early", "2026-12-22 10:00:00,000 1 INFO db a: mid", "2026-12-22 11:00:00,000 1 INFO db a: late")
	q := fileQuery
	q.Since = time.Date(2026, 12, 22, 9, 30, 0, 0, time.UTC).Unix()
	q.Until = time.Date(2026, 12, 22, 10, 30, 0, 0, time.UTC).Unix()
	if got := texts(read(t, f, q)); len(got) != 1 || !strings.HasSuffix(got[0], "mid") {
		t.Fatalf("%q", got)
	}
}

// A visitor chooses parts of an access line. Only the date the server wrote may place it in time:
// a line put at a wrong time would be missing from the range somebody looks at.
func TestTheTimeOfAnAccessLineIsTheServersOwn(t *testing.T) {
	const real, other = "[22/Dec/2026:10:00:00 +0000]", "[01/Jan/2020:00:00:00 +0000]"
	at := time.Date(2026, 12, 22, 10, 0, 0, 0, time.UTC).UnixMilli()
	for line, want := range map[string]int64{
		`10.0.0.1 - - ` + real + ` "GET / HTTP/1.1" 200 5 "-" "curl"`:                at,
		`10.0.0.1 - - ` + real + ` "GET / HTTP/1.1" 200 5 "-" "` + other + ` "`:      at,
		`10.0.0.1 - ` + other + ` ` + real + ` "GET / HTTP/1.1" 401 5 "-" "-"`:       at,
		real + ` 10.0.0.1 ` + other + ` "GET / HTTP/1.1" 200`:                        at,
		`10.0.0.1 ` + real + ` shop.example.test "GET / HTTP/1.1" 200`:               at,
		`10.0.0.1 ` + other + ` ` + real + ` shop.example.test "GET / HTTP/1.1" 200`: 0, // no telling which
		`{"level":"info","ts":1797933600.1,"request":{"headers":["` + other + `"]}}`: at + 100,
	} {
		if got := LineTime(line); got != want {
			t.Errorf("%s: %d, want %d", line, got, want)
		}
	}
}

func TestTheTimeOfAJSONLineAndOfOneWithAZone(t *testing.T) {
	at := time.Date(2026, 12, 22, 10, 0, 0, 0, time.UTC).UnixMilli()
	for line, want := range map[string]int64{
		`{"level":"info","ts":1797933600.123,"logger":"http.log.access"}`:                               at + 123, // Caddy
		`{"level":"info","ts":"2026-12-22T15:00:00.000+0500","msg":"x"}`:                                at,
		`{"level":"info","ts":1797933600123,"msg":"milliseconds"}`:                                      0, // not the year 58943
		`{"level":"info","ts":-1,"msg":"x"}`:                                                            0,
		`{"level":"info","ts":"yesterday"}`:                                                             0,
		`{"ClientAddr":"10.0.0.1:1","StartUTC":"2026-12-22T10:00:00.5Z","time":"2026-12-22T10:00:09Z"}`: at + 500, // Traefik
		`{"level":"error","msg":"x","time":"2026-12-22T12:00:00+02:00"}`:                                at,
		`{"time":"2026-12-22T10:00:00"}`:                                                                0,  // no zone
		`{"request":{"ts":1797933600,"time":"2026-12-22T10:00:00Z"},"msg":"\"ts\":1797933600"}`:         0,  // the visitor's
		"2026-12-22T15:00:00.000+0500\tINFO\thttp.log.access":                                           at, // Caddy's console format
		"2026-12-22T15:00:00+05:00|x":                                                                   at,
		`{"msg":"cut in the mid`:                                                                        0,
		`2026-12-22T10:00:00Z INF start`:                                                                at,
		`2026-12-22T15:00:00.250+05:00 INF start`:                                                       at + 250,
		`2026-12-22 05:00:00-0500 x`:                                                                    at,
		`2026-12-22 10:00:00,123 1 INFO db a: x`:                                                        at + 123,
		`2026-12-22 10:00:00.123 UTC [1] LOG:  x`:                                                       at + 123,
	} {
		if got := LineTime(line); got != want {
			t.Errorf("%s: %d, want %d", line, got, want)
		}
	}
}

// Redaction takes the rest of a line after a Cookie header, and a long line is cut: neither loses its time.
func TestARedactedOrCutJSONLineKeepsItsTime(t *testing.T) {
	f := newFake()
	f.append(`{"level":"info","ts":1797933600,"request":{"headers":{"Cookie":["REDACTED"],"Accept":["*/*"]}},"status":200}`,
		`{"ClientAddr":"`+strings.Repeat("x", 20<<10)+`","StartUTC":"2026-12-22T10:00:01Z"}`)
	r := read(t, f, fileQuery)
	if len(r.Lines) != 2 || r.Lines[0].At != 1797933600000 || r.Lines[1].At != 1797933601000 {
		t.Fatalf("%+v", r.Lines)
	}
	f.append(`{"level":"info","ts":1797933602,"request":{"headers":{"Cookie":["REDACTED"]}}}`)
	q := fileQuery
	q.Cursor = r.Cursor
	if r = read(t, f, q); len(r.Lines) != 1 || r.Lines[0].At != 1797933602000 {
		t.Fatalf("tail: %+v", r.Lines)
	}
}

func TestJournalAndDockerSources(t *testing.T) {
	f := newFake()
	f.journal = []string{
		`{"__CURSOR":"c1","__REALTIME_TIMESTAMP":"1766397600000000","PRIORITY":"3","MESSAGE":"db password=hunter2x failed"}`,
		`{"__CURSOR":"c2","__REALTIME_TIMESTAMP":"1766397601000000","PRIORITY":"6","MESSAGE":"ok"}`,
	}
	q := Query{Kind: KindJournal, Ref: "odoo-17.service", Limit: 10}
	r := read(t, f, q)
	if len(r.Lines) != 2 || r.Lines[0].Severity != "error" || r.Lines[1].Severity != "info" || r.Cursor == "" || strings.Contains(r.Lines[0].Text, "hunter2x") {
		t.Fatalf("%+v", r)
	}
	f.journal = append(f.journal, `{"__CURSOR":"c3","__REALTIME_TIMESTAMP":"1766397602000000","PRIORITY":"4","MESSAGE":"later"}`)
	q.Cursor = r.Cursor
	r2 := read(t, f, q)
	if len(r2.Lines) != 1 || r2.Lines[0].Text != "later" || f.cursors[len(f.cursors)-1] != "c2" {
		t.Fatalf("%+v cursors=%v", r2, f.cursors)
	}

	d := newFake()
	frame := func(s string) string { return "\x01\x00\x00\x00\x00\x00\x00" + string(rune(len(s))) + s }
	d.docker = frame("2026-12-22T10:00:00.000000001Z "+odoo("INFO", "a")+"\n") + frame("2026-12-22T10:00:00.000000002Z "+odoo("ERROR", "b")+"\n")
	dq := Query{Kind: KindContainer, Ref: "acme-odoo-1", Limit: 10}
	dr := read(t, d, dq)
	if len(dr.Lines) != 2 || dr.Lines[1].Severity != "error" || strings.Contains(dr.Lines[0].Text, "2026-12-22T10:00:00.000000001Z") {
		t.Fatalf("%q", texts(dr))
	}
	dq.Cursor = dr.Cursor
	if dr2 := read(t, d, dq); len(dr2.Lines) != 0 {
		t.Fatalf("a docker tail repeated lines: %q", texts(dr2))
	}
}

func TestLongRegexOnLongLineIsBounded(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", strings.Repeat("x", 30<<10)))
	r := read(t, f, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Regex: `(x*)*y`})
	if len(r.Lines) != 0 {
		t.Fatal("no match expected")
	}
}
