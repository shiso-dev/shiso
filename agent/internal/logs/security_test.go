package logs

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/client"
)

func cursorFields(t *testing.T, c string) map[string]any {
	t.Helper()
	payload, _, _ := strings.Cut(c, ".")
	b, err := base64.RawURLEncoding.DecodeString(payload)
	var m map[string]any
	if err != nil || json.Unmarshal(b, &m) != nil {
		t.Fatalf("cursor is not base64 JSON before any signature: %q", c)
	}
	return m
}

// A cursor the agent did not issue is refused, whatever it holds.
func TestForgedAndAlteredCursorsAreRefused(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "token=hunter2supersecret done"), odoo("INFO", "l2"))
	r := read(t, f, fileQuery)
	rd := Reader{Backend: f, Limits: DefaultLimits()}
	m := cursorFields(t, r.Cursor)
	m["p"] = 15
	b, _ := json.Marshal(m)
	payload, sig, signed := strings.Cut(r.Cursor, ".")
	altered := base64.RawURLEncoding.EncodeToString(b)
	if signed {
		altered += "." + sig
	}
	_ = payload
	q := fileQuery
	q.Cursor = altered
	refused(t, rd, q, "bad_cursor")
	b, _ = json.Marshal(map[string]any{"k": KindFile, "r": fileQuery.Ref, "p": 0, "g": "wrong"})
	q.Cursor = base64.RawURLEncoding.EncodeToString(b)
	refused(t, rd, q, "bad_cursor")
}

// After a restart (a new key) an old cursor is refused, never taken.
func TestCursorOfAnotherProcessIsRefused(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "l1"))
	r := read(t, f, fileQuery)
	old := cursorKey
	defer func() { cursorKey = old }()
	cursorKey = []byte("another process another key 0123")
	q := fileQuery
	q.Cursor = r.Cursor
	refused(t, Reader{Backend: f, Limits: DefaultLimits()}, q, "bad_cursor")
}

// A file truncated in place and grown past the cursor must not be read from the middle of a line.
func TestRegrowthAfterCopytruncateIsARotationNotAMidLineRead(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "first"), odoo("INFO", "second"))
	r := read(t, f, fileQuery)
	f.mu.Lock()
	f.file = nil // copytruncate
	f.mu.Unlock()
	f.append(odoo("INFO", "regrown one with a password=hunter2supersecret in it"), odoo("INFO", "regrown two"), odoo("INFO", "regrown three"))
	q := fileQuery
	q.Cursor = r.Cursor
	r2 := read(t, f, q)
	all := strings.Join(texts(r2), "\n")
	if !r2.Rotated || strings.Contains(all, "hunter2supersecret") || !strings.HasPrefix(r2.Lines[0].Text, "2026-12-22") {
		t.Fatalf("rotated=%v lines=%q", r2.Rotated, texts(r2))
	}
}

// A line longer than a chunk is cut, the rest of it is skipped, and the
// read goes on at the next line instead of stalling.
func TestLineLongerThanAChunkDoesNotStallTheTail(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "before"))
	lim := DefaultLimits()
	lim.ChunkBytes = 200
	rd := Reader{Backend: f, Limits: lim}
	r, err := rd.Read(context.Background(), fileQuery)
	if err != nil {
		t.Fatal(err)
	}
	f.append(odoo("INFO", strings.Repeat("x", 1000)+" password=hunter2supersecret"), odoo("INFO", "after"))
	q := fileQuery
	q.Cursor = r.Cursor
	var seen []string
	for i := 0; i < 40 && !strings.HasSuffix(strings.Join(seen, "\n"), "after"); i++ {
		if r, err = rd.Read(context.Background(), q); err != nil {
			t.Fatal(err)
		}
		seen = append(seen, texts(r)...)
		q.Cursor = r.Cursor
	}
	all := strings.Join(seen, "\n")
	if !strings.HasSuffix(all, "after") || strings.Contains(all, "hunter2supersecret") || strings.Count(all, "\n") != 1 || !strings.Contains(all, Truncated) {
		t.Fatalf("%q", seen)
	}
}

// A record of countless continuation lines holds a bounded number of them.
func TestContinuationLinesAreBounded(t *testing.T) {
	lim := DefaultLimits()
	rd := Reader{Limits: lim}
	lines := []raw{{text: odoo("ERROR", "boom")}}
	for i := 0; i < 20000; i++ {
		lines = append(lines, raw{text: "\t" + strings.Repeat("c", 100), end: int64(i)})
	}
	gs := rd.groups(lines)
	if len(gs) != 1 || len(gs[0].lines) > lim.MaxGroupLines+1 || len(gs[0].line.Text) > 4*lim.MaxLineBytes {
		t.Fatalf("groups=%d held=%d text=%d", len(gs), len(gs[0].lines), len(gs[0].line.Text))
	}
	if gs[0].end != 19999 {
		t.Fatalf("the cursor must still reach the last line: %d", gs[0].end)
	}
}

// A DSN cut by the line limit before its @ must not leak the start of its password; a secret
// whose name and value are on different lines of one record is redacted on the joined record.
func TestRedactionComesBeforeTheCutAndRunsOnTheJoinedRecord(t *testing.T) {
	f := newFake()
	lim := DefaultLimits()
	pad := strings.Repeat("p", lim.MaxLineBytes-len(odoo("INFO", ""))-len(" postgres://odoo:")-8) // the cut falls inside the password
	f.append(odoo("INFO", pad+" postgres://odoo:hunter2supersecret@db/acme tail"))
	f.append(odoo("ERROR", "config dump"), "    password:", "        hunter2supersecret", "    next: 1")
	f.append("-----BEGIN "+"PRIVATE KEY-----", "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwhunter2supersecret", "-----END PRIVATE KEY-----")
	all := strings.Join(texts(read(t, f, fileQuery)), "\n")
	if strings.Contains(all, "hunter2") || !strings.Contains(all, "[redacted") {
		t.Fatalf("%q", all)
	}
}

// A journal holds one entry per line the service wrote, so a private key is spread over entries
// that carry nothing to recognise by themselves; a container's lines each start with Docker's own
// timestamp, also inside a key whose first line is older than the read.
func TestAKeySpreadOverEntriesIsRedactedInTheJournalAndAContainer(t *testing.T) {
	const body = "MIIEvQIBADANBgkqhkiG9w0hunter2supersecret"
	entry := func(i int, msg string) string {
		b, _ := json.Marshal(map[string]string{"__CURSOR": fmt.Sprint("c", i), "__REALTIME_TIMESTAMP": fmt.Sprint(1766397600000000 + i), "MESSAGE": msg})
		return string(b)
	}
	whole := []string{odoo("INFO", "before\n second line"), "-----BEGIN " + "PRIVATE KEY-----", body, "-----END PRIVATE KEY-----", odoo("INFO", "after")}
	for name, lines := range map[string][]string{"whole": whole, "start cut off": whole[2:]} {
		f := newFake()
		for i, l := range lines {
			f.journal = append(f.journal, entry(i, l))
			for _, part := range strings.Split(l, "\n") {
				f.docker += fmt.Sprintf("2026-12-22T10:00:00.%09dZ %s\n", i+1, part)
			}
		}
		for _, q := range []Query{{Kind: KindJournal, Ref: "odoo-17.service", Limit: 20}, {Kind: KindContainer, Ref: "acme-odoo-1", Limit: 20}} {
			all := strings.Join(texts(read(t, f, q)), "\n")
			if strings.Contains(all, "hunter2") || !strings.Contains(all, "[redacted private key]") || !strings.HasSuffix(all, "after") {
				t.Errorf("%s, %s: %q", name, q.Kind, all)
			}
			if name == "whole" && !strings.Contains(all, "before\n second line") {
				t.Errorf("%s: a message of two lines must stay whole: %q", q.Kind, all)
			}
		}
	}
}

// A program over the instruction limit is refused, whatever its length.
func TestHeavyRegexIsRefused(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "x"))
	re := strings.Repeat(`[\s\S]{900}`, 20) // 240 characters, about 18,000 instructions
	refused(t, Reader{Backend: f, Limits: DefaultLimits()}, Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Regex: re}, "regex_too_long")
}

// The time limit is looked at between records, not only when the helper is asked.
func TestTheSearchStopsBetweenRecordsWhenTheTimeIsUp(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	rep := Reply{}
	got := Reader{Limits: DefaultLimits()}.filtered(ctx, []group{{line: Line{Text: "a"}}, {line: Line{Text: "b"}}}, filter{}, &rep)
	if len(got) != 0 || !rep.TimeLimitHit || !rep.ScanLimitHit {
		t.Fatalf("%d records searched after the limit: %+v", len(got), rep)
	}
}

// The encoded reply is under the platform's body limit, whatever the text holds.
func TestEncodedReplyStaysUnderThePlatformLimit(t *testing.T) {
	const platformLimit = 256 * 1024
	f := newFake()
	for i := 0; i < 300; i++ {
		f.append(odoo("INFO", strings.Repeat("<", 10<<10)))
	}
	rd := Reader{Backend: f, Limits: DefaultLimits()}
	b := rd.Answer(context.Background(), Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 300})
	var doc replyDoc
	if len(b) >= platformLimit || json.Unmarshal(b, &doc) != nil || doc.Reply == nil || !doc.Reply.Truncated || len(doc.Reply.Lines) == 0 {
		t.Fatalf("%d bytes, %+v", len(b), doc.Error)
	}
	g := newFake()
	g.append(odoo("ERROR", "boom"))
	for i := 0; i < 400; i++ {
		g.append("\t" + strings.Repeat("\x01", 10<<10))
	}
	b = Reader{Backend: g, Limits: DefaultLimits()}.Answer(context.Background(), Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10})
	doc = replyDoc{}
	if len(b) >= platformLimit || json.Unmarshal(b, &doc) != nil || doc.Reply == nil || len(doc.Reply.Lines) != 1 {
		t.Fatalf("one oversize record: %d bytes %+v", len(b), doc.Error)
	}
}

type refusingPlatform struct {
	mu      sync.Mutex
	asked   bool
	posted  [][]byte
	refuse  int
	release chan struct{}
}

func (p *refusingPlatform) NextLogRead(ctx context.Context) ([]byte, error) {
	p.mu.Lock()
	first := !p.asked
	p.asked = true
	p.mu.Unlock()
	if first {
		return []byte(`{"id":"0123456789abcdef","query":{"kind":"file","ref":"/var/log/x.log","limit":10}}`), nil
	}
	<-ctx.Done()
	return nil, ctx.Err()
}

func (p *refusingPlatform) PostLogReply(ctx context.Context, id string, body []byte) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.posted = append(p.posted, body)
	if len(p.posted) == 1 {
		return &client.APIError{Status: p.refuse, Code: "payload_too_large"}
	}
	return nil
}

// A reply the platform refuses (413) is answered by a short error, not by nothing.
func TestRefusedReplyIsAnsweredByAnError(t *testing.T) {
	f := newFake()
	f.append(odoo("INFO", "x"))
	p := &refusingPlatform{refuse: 413}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	go func() {
		for ctx.Err() == nil {
			p.mu.Lock()
			n := len(p.posted)
			p.mu.Unlock()
			if n >= 2 {
				cancel()
			}
			time.Sleep(5 * time.Millisecond)
		}
	}()
	Reader{Backend: f, Limits: DefaultLimits()}.Serve(ctx, p)
	p.mu.Lock()
	defer p.mu.Unlock()
	var doc replyDoc
	if len(p.posted) != 2 || json.Unmarshal(p.posted[1], &doc) != nil || doc.Error == nil || len(p.posted[1]) > 1024 {
		t.Fatalf("posted %d: %q", len(p.posted), p.posted)
	}
}

// slowAfter is a host whose reads stop answering after n calls.
type slowAfter struct {
	*fake
	n int
}

func (s *slowAfter) FileTail(ctx context.Context, path string, offset int64, limit int) (Chunk, error) {
	s.mu.Lock()
	s.n--
	stop := s.n < 0
	s.mu.Unlock()
	if stop {
		<-ctx.Done()
		return Chunk{}, ctx.Err()
	}
	return s.fake.FileTail(ctx, path, offset, limit)
}

// The time limit returns the lines already found.
func TestTimeLimitKeepsTheLinesAlreadyFound(t *testing.T) {
	f := newFake()
	for i := 0; i < 100; i++ {
		f.append(odoo("INFO", fmt.Sprint("line ", i)))
	}
	lim := DefaultLimits()
	lim.ChunkBytes, lim.SearchTime = 1000, 100*time.Millisecond
	r, err := Reader{Backend: &slowAfter{fake: f, n: 2}, Limits: lim}.Read(context.Background(), Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 90})
	if err != nil || len(r.Lines) == 0 || !r.ScanLimitHit || !r.TimeLimitHit {
		t.Fatalf("%+v %v", r, err)
	}
}

// Functional: with a cursor the journal is asked for the cursor only; a since would make journalctl refuse.
type recordingJournal struct {
	*fake
	since []int64
}

func (j *recordingJournal) JournalRead(ctx context.Context, unit, cursor string, since, until int64, limit int) ([]byte, bool, error) {
	j.since = append(j.since, since)
	return j.fake.JournalRead(ctx, unit, cursor, since, until, limit)
}

func TestJournalTailAsksForTheCursorOnly(t *testing.T) {
	f := newFake()
	f.journal = []string{`{"__CURSOR":"c1","__REALTIME_TIMESTAMP":"1766397600000000","MESSAGE":"a"}`}
	j := &recordingJournal{fake: f}
	q := Query{Kind: KindJournal, Ref: "odoo-17.service", Limit: 10, Since: time.Now().Unix() - 100}
	r := read(t, j, q)
	q.Cursor = r.Cursor
	read(t, j, q)
	if len(j.since) != 2 || j.since[0] == 0 || j.since[1] != 0 {
		t.Fatalf("since sent: %v", j.since)
	}
}

// A container is read by its name. When the name is another container now (recreated by an
// update), an old cursor says so and the new log is read from its start: also a line the new
// container wrote before the cursor's time. A container with no line yet says it once, not forever.
func TestARecreatedContainerIsARotation(t *testing.T) {
	line := func(sec int, msg string) string {
		return fmt.Sprintf("2026-12-22T10:00:%02d.5Z %s\n", sec, odoo("INFO", msg))
	}
	f := newFake()
	f.docker = line(1, "old one") + line(30, "old two")
	q := Query{Kind: KindContainer, Ref: "acme-odoo-1", Limit: 10}
	q.Cursor = read(t, f, q).Cursor
	if r := read(t, f, q); r.Rotated || len(r.Lines) != 0 {
		t.Fatalf("the same container, stopped or quiet: %+v", r)
	}
	f.gen, f.docker = "g2", line(20, "new one")+line(40, "new two")
	r := read(t, f, q)
	if got := strings.Join(texts(r), "\n"); !r.Rotated || !strings.Contains(got, "new one") || !strings.Contains(got, "new two") {
		t.Fatalf("rotated=%v %q (since sent %v)", r.Rotated, got, f.since)
	}
	q.Cursor = r.Cursor
	if r = read(t, f, q); r.Rotated || len(r.Lines) != 0 {
		t.Fatalf("a rotation is said once: %+v", r)
	}
	f.gen, f.docker = "g3", ""
	if r = read(t, f, q); !r.Rotated || len(r.Lines) != 0 {
		t.Fatalf("recreated, no line yet: %+v", r)
	}
	q.Cursor = r.Cursor
	if r = read(t, f, q); r.Rotated {
		t.Fatal("an empty new container is a rotation on every poll")
	}
	f.docker = line(10, "first line")
	if r = read(t, f, q); r.Rotated || len(r.Lines) != 1 {
		t.Fatalf("%+v", r)
	}
}

var _ = errors.New
