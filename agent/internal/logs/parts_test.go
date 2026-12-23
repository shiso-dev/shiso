package logs

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// Docker stores a long line in parts of 16 KiB and journald one in parts of 48 KiB. What the fakes
// here return is shaped like the recorded answers of Docker 29 and systemd 252.

const secretLeft, secretRight = "postgres://odoo:left" + "part", "right" + "part@db.example.test/acme tail"

func dockerFrame(stream byte, s string) string {
	h := []byte{stream, 0, 0, 0, 0, 0, 0, 0}
	binary.BigEndian.PutUint32(h[4:], uint32(len(s)))
	return string(h) + s
}

func stampAt(ms int) string {
	return time.Date(2026, 12, 22, 10, 0, 0, ms*1e6, time.UTC).Format(time.RFC3339Nano)
}

// parted is a container or a journal that holds stored parts, oldest first, and gives the newest.
type parted struct {
	*fake
	parts []string
	most  int // most parts one reply holds, as the helper's byte limit does; 0 is no limit
}

func (p *parted) newest(limit int) (string, bool) {
	n := limit
	if p.most > 0 {
		n = min(n, p.most)
	}
	return strings.Join(p.parts[max(len(p.parts)-n, 0):], ""), n < limit && n < len(p.parts)
}

func (p *parted) DockerLogs(_ context.Context, _ string, _, _ int64, limit int) ([]byte, string, bool, error) {
	s, more := p.newest(limit)
	return []byte(s), "g1", more, nil
}

func (p *parted) JournalRead(_ context.Context, _, cursor string, _, _ int64, limit int) ([]byte, bool, error) {
	if cursor != "" {
		for i, e := range p.parts {
			if strings.Contains(e, `"__CURSOR":"`+cursor+`"`) {
				return []byte(strings.Join(p.parts[i+1:], "")), false, nil
			}
		}
	}
	s, more := p.newest(limit)
	return []byte(s), more, nil
}

func entry(n, ms int, stream, lineBreak, msg string) string {
	e := map[string]string{"__CURSOR": fmt.Sprint("c", n), "__REALTIME_TIMESTAMP": fmt.Sprint(1766397600000000 + ms*1000), "MESSAGE": msg, "_STREAM_ID": stream}
	if lineBreak != "" {
		e["_LINE_BREAK"] = lineBreak
	}
	b, _ := json.Marshal(e)
	return string(b) + "\n"
}

var (
	containerQuery = Query{Kind: KindContainer, Ref: "acme-odoo-1", Limit: 100}
	journalQuery   = Query{Kind: KindJournal, Ref: "odoo-17.service", Limit: 100}
)

func noSecret(t *testing.T, name string, r Reply) string {
	t.Helper()
	all := strings.Join(texts(r), "\n")
	if strings.Contains(all, "leftpart") || strings.Contains(all, "rightpart") {
		t.Errorf("%s: part of the password is shown: %.300q", name, all[max(len(all)-300, 0):])
	}
	return all
}

func TestALineStoredInPartsIsOneLineAgain(t *testing.T) {
	pad := strings.Repeat("a", dockerPartBytes-len(secretLeft)-1) + " "
	s := stampAt(1)
	framed := []string{
		dockerFrame(1, s+" "+pad+secretLeft),
		dockerFrame(2, stampAt(2)+" an error between the parts\n"),
		dockerFrame(1, s+" "+secretRight+"\n"),
		dockerFrame(1, stampAt(3)+" after\n"),
	}
	for name, parts := range map[string][]string{
		"streams":  framed,
		"terminal": {s + " " + pad + secretLeft + s + " " + secretRight + "\r\n", stampAt(3) + " after\r\n"},
	} {
		r := read(t, &parted{fake: newFake(), parts: parts}, containerQuery)
		if all := noSecret(t, name, r); !strings.HasSuffix(all, "after") || len(r.Lines) != len(parts)-map[string]int{"streams": 1}[name] {
			t.Errorf("%s: %d lines", name, len(r.Lines))
		}
	}
	jpad := strings.Repeat("a", 48<<10-len(secretLeft))
	j := &parted{fake: newFake(), parts: []string{
		entry(1, 1, "s1", "line-max", jpad+secretLeft), entry(2, 2, "s2", "", "an error between the parts"), entry(3, 3, "s1", "", secretRight), entry(4, 4, "s1", "", "after"),
	}}
	r := read(t, j, journalQuery)
	if all := noSecret(t, "journal", r); len(r.Lines) != 3 || !strings.HasSuffix(all, "after") {
		t.Errorf("journal: %d lines", len(r.Lines))
	}
	// the last line of a process that ended without a line end is a line of its own
	died := &parted{fake: newFake(), parts: []string{dockerFrame(1, stampAt(1)+" killed"), dockerFrame(1, stampAt(9)+" started\n")}}
	if got := texts(read(t, died, containerQuery)); len(got) != 2 || got[0] != "killed" || got[1] != "started" {
		t.Errorf("a restart: %q", got)
	}
}

// The reader asks for the newest parts, so the first one may be the rest of a line that began before.
func TestTheRestOfALineThatBeganEarlierIsNotShown(t *testing.T) {
	pad := strings.Repeat("a", dockerPartBytes-len(secretLeft))
	d := &parted{fake: newFake(), parts: []string{dockerFrame(1, stampAt(1)+" "+pad+secretLeft), dockerFrame(1, stampAt(1)+" "+secretRight+"\n")}}
	j := &parted{fake: newFake(), parts: []string{entry(0, 0, "s1", "line-max", secretLeft), entry(1, 1, "s1", "", secretRight)}}
	for i := 0; i < 3; i++ {
		d.parts = append(d.parts, dockerFrame(1, stampAt(5+i)+" line\n"))
		j.parts = append(j.parts, entry(2+i, 5+i, "s1", "", "line"))
	}
	for _, c := range []struct {
		b *parted
		q Query
	}{{d, containerQuery}, {j, journalQuery}} {
		c.q.Limit = 3 // the window of four begins with the rest
		if r := read(t, c.b, c.q); noSecret(t, c.q.Kind, r) != "line\nline\nline" || !r.Truncated || r.AtStart {
			t.Errorf("%s: %q truncated=%v start=%v", c.q.Kind, texts(r), r.Truncated, r.AtStart)
		}
		c.b.most, c.q.Limit = 4, 100 // the same when the helper had to leave older ones out
		if r := read(t, c.b, c.q); noSecret(t, c.q.Kind, r) != "line\nline\nline" || !r.Truncated || r.AtStart {
			t.Errorf("%s, cut by the helper: %q truncated=%v start=%v", c.q.Kind, texts(r), r.Truncated, r.AtStart)
		}
		c.q.Text = "nothing"
		if r := read(t, c.b, c.q); len(r.Lines) != 0 || !r.ScanLimitHit {
			t.Errorf("%s: a search that did not see everything must say so: %+v", c.q.Kind, r)
		}
	}
}

// Only what can be the rest of an earlier line is left out: an error at the edge of the window is not.
func TestAWholeLineAtTheEdgeOfTheWindowIsShown(t *testing.T) {
	d := &parted{fake: newFake(), parts: []string{dockerFrame(1, stampAt(1)+" older\n"), dockerFrame(1, stampAt(2)+" old\n"), dockerFrame(2, stampAt(3)+" the error\n"), dockerFrame(1, stampAt(4)+" last\n")}}
	j := &parted{fake: newFake(), parts: []string{entry(1, 1, "s1", "", "older"), entry(2, 2, "s1", "", "old"), entry(3, 3, "", "", "the error"), entry(4, 4, "s1", "", "last")}}
	for b, q := range map[*parted]Query{d: containerQuery, j: journalQuery} {
		q.Limit = 2
		if got := strings.Join(texts(read(t, b, q)), ","); got != "the error,last" {
			t.Errorf("%s: %q", q.Kind, got)
		}
	}
}

// A line whose end is not written yet is marked, and its rest does not turn up at the next poll.
func TestALineReadBeforeItsLastPartShowsNoPartOfASecret(t *testing.T) {
	pad := strings.Repeat("a", dockerPartBytes-len(secretLeft))
	d := &parted{fake: newFake(), parts: []string{dockerFrame(1, stampAt(1)+" "+pad+secretLeft)}}
	j := &parted{fake: newFake(), parts: []string{entry(1, 1, "s1", "line-max", secretLeft), entry(2, 2, "s2", "", "other")}}
	rest := map[*parted][]string{
		d: {dockerFrame(1, stampAt(1)+" "+secretRight+"\n"), dockerFrame(1, stampAt(5)+" after\n")},
		j: {entry(3, 3, "s1", "", secretRight), entry(4, 5, "s1", "", "after")},
	}
	for b, q := range map[*parted]Query{d: containerQuery, j: journalQuery} {
		r := read(t, b, q)
		if all := noSecret(t, q.Kind, r); !strings.Contains(all, strings.TrimSpace(Truncated)) {
			t.Errorf("%s: %q", q.Kind, all)
		}
		b.parts, q.Cursor = append(b.parts, rest[b]...), r.Cursor
		if r = read(t, b, q); noSecret(t, q.Kind, r) != "after" {
			t.Errorf("%s: the next poll: %q", q.Kind, texts(r))
		}
	}
}

// journalctl gives a message that is not plain text as a list of bytes: it is searched like the others.
func TestAJournalMessageGivenAsBytesIsText(t *testing.T) {
	b, _ := json.Marshal(map[string]any{"__CURSOR": "c1", "__REALTIME_TIMESTAMP": "1766397600000000", "MESSAGE": []int{'n', 'e', 'e', 'd', 'l', 'e', 0xff}})
	q := journalQuery
	q.Text = "needle"
	if r := read(t, &parted{fake: newFake(), parts: []string{string(b) + "\n"}}, q); len(r.Lines) != 1 {
		t.Fatalf("%+v", r)
	}
}

// The first view asks for exactly a day by the browser's clock, which may differ from this one.
func TestADayByAnotherClockIsWithinTheRange(t *testing.T) {
	now := time.Now()
	rd := Reader{Backend: newFake(), Limits: DefaultLimits(), Now: func() time.Time { return now }}
	q := fileQuery
	q.Since = now.Unix() - 24*3600 - 120
	if _, err := rd.Read(context.Background(), q); err != nil {
		t.Fatalf("a clock two minutes ahead: %v", err)
	}
	q.Since = now.Unix() - 25*3600
	refused(t, rd, q, "range_too_large")
}

type slowPlatform struct {
	next chan []byte
	got  chan []byte
}

func (p *slowPlatform) NextLogRead(ctx context.Context) ([]byte, error) {
	select {
	case b := <-p.next:
		return b, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func (p *slowPlatform) PostLogReply(ctx context.Context, _ string, body []byte) error {
	if left, ok := ctx.Deadline(); ctx.Err() != nil || !ok || time.Until(left) < replyTimeout-time.Second {
		body = nil // too late to be delivered
	}
	p.got <- body
	return nil
}

// A search that used all of its time still has the whole time for posting, and the helper that
// did not answer in time is a time limit, not a failure.
func TestAReadThatUsedItsTimeIsStillDelivered(t *testing.T) {
	sock := filepath.Join(t.TempDir(), "h.sock")
	ln, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close() // it accepts and never answers
	lim := DefaultLimits()
	lim.SearchTime = 1500 * time.Millisecond
	p := &slowPlatform{next: make(chan []byte, 1), got: make(chan []byte, 1)}
	p.next <- []byte(`{"id":"aaaaaaaaaaaaaaaa","query":{"kind":"journal","ref":"odoo-17.service","limit":10,"text":"x"}}`)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go Reader{Backend: HelperBackend{Client: helper.Client{Socket: sock}}, Limits: lim}.Serve(ctx, p)
	select {
	case body := <-p.got:
		if !strings.Contains(string(body), `"time_limit_hit":true`) {
			t.Fatalf("%q", body)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("no reply")
	}
}

// Docker writes replacement characters when its cut falls inside a character: the part is then longer.
func TestADockerPartCutInsideACharacterIsStillAPart(t *testing.T) {
	body := strings.Repeat("a", dockerPartBytes+2-len(secretLeft)) + secretLeft
	r := read(t, &parted{fake: newFake(), parts: []string{dockerFrame(1, stampAt(1)+" "+body)}}, containerQuery)
	if all := strings.Join(texts(r), "\n"); strings.Contains(all, "left") || !strings.Contains(all, strings.TrimSpace(Truncated)) {
		t.Errorf("part of the password is shown: %q", all[max(len(all)-60, 0):])
	}
}

// The rest of a journal line may come long after its start, with other lines and reads between.
func TestTheLateRestOfAJournalLineIsNotShown(t *testing.T) {
	const minute = 60000
	j, q := &parted{fake: newFake(), parts: []string{entry(1, 1, "s1", "line-max", secretLeft), entry(2, 2, "s2", "", "other")}}, journalQuery
	noSecret(t, "the start", read(t, j, q))
	q.Cursor = read(t, j, q).Cursor
	for i, step := range []struct {
		parts []string
		want  string
	}{
		{[]string{entry(3, minute, "s2", "", "again")}, "again"},
		{[]string{entry(4, 2*minute, "s1", "line-max", secretRight)}, ""}, // the line goes on: nothing to show, and the tail moves on
		{[]string{entry(5, 3*minute, "s2", "", "more"), entry(6, 4*minute, "s1", "", secretRight), entry(7, 4*minute, "s1", "", "after")}, "more\nafter"},
		{[]string{entry(8, 5*minute, "s1", "", "last")}, "last"},
	} {
		j.parts = append(j.parts, step.parts...)
		r := read(t, j, q)
		if got := noSecret(t, "a poll", r); got != step.want || r.Cursor == q.Cursor {
			t.Errorf("poll %d: %q, moved on: %v", i, got, r.Cursor != q.Cursor)
		}
		q.Cursor = r.Cursor
	}
}

// Many lines unfinished at once: the cursor stays short enough for the protocol, and no rest is shown.
func TestManyUnfinishedJournalLinesFitTheCursor(t *testing.T) {
	j, q := &parted{fake: newFake()}, journalQuery
	stream := func(i int) string { return fmt.Sprintf("%032x", i) }
	for i := range 100 {
		j.parts = append(j.parts, entry(i, 1, stream(i), "line-max", secretLeft))
	}
	r := read(t, j, q)
	if len(r.Cursor) > 1200 {
		t.Errorf("a cursor of %d characters", len(r.Cursor))
	}
	for i := range 100 {
		j.parts = append(j.parts, entry(100+i, 2, stream(i), "", secretRight))
	}
	j.parts, q.Cursor = append(j.parts, entry(200, 3, stream(0), "", "after")), r.Cursor
	if got := noSecret(t, "the poll", read(t, j, q)); got != "after" {
		t.Errorf("%q", got)
	}
}

// busy is a container whose newest entries were written after the range that is asked for. Like the
// helper, it gives the newest entries at or before until.
type busy struct {
	*fake
	at     []time.Time   // of each entry, oldest first
	asked  []int64       // the until of each read
	behind error         // what a read with until answers instead
	slow   time.Duration // how long a read without until takes; one with until then never ends
}

func (b *busy) DockerLogs(ctx context.Context, _ string, _, until int64, limit int) ([]byte, string, bool, error) {
	if b.slow > 0 && until > 0 {
		<-ctx.Done()
		return nil, "", false, ctx.Err()
	}
	time.Sleep(b.slow)
	if b.asked = append(b.asked, until); until > 0 && b.behind != nil {
		return nil, "", false, b.behind
	}
	var in []string
	for i, at := range b.at {
		if until == 0 || at.Unix() <= until {
			in = append(in, dockerFrame(1, fmt.Sprintf("%s line %d\n", at.Format(time.RFC3339Nano), i)))
		}
	}
	from := max(len(in)-limit, 0)
	return []byte(strings.Join(in[from:], "")), "g1", from > 0, nil
}

func TestAPastRangeOfABusyContainerIsFound(t *testing.T) {
	start := time.Date(2026, 12, 22, 10, 0, 0, 0, time.UTC)
	b := &busy{fake: newFake()}
	fill := func(n int, at time.Time) {
		for range n {
			b.at = append(b.at, at)
		}
	}
	fill(3, start)
	fill(helper.MaxLogLines-2, start.Add(time.Hour))
	q := containerQuery
	q.Since, q.Until = start.Unix()-30, start.Unix()+30
	// two of the three are among the newest entries, and the first of those may be the rest of a line
	r := read(t, b, q)
	if got := strings.Join(texts(r), ","); got != "line 0,line 1,line 2" || r.Truncated || r.ScanLimitHit {
		t.Errorf("%q %+v", got, r)
	}
	if len(b.asked) != 2 || b.asked[0] != 0 || b.asked[1] != q.Until {
		t.Errorf("asked with until %v", b.asked)
	}
	// it takes too long: what was found is shown, and the answer says that it is not everything
	for _, slow := range []error{context.DeadlineExceeded, fmt.Errorf("helper: %w", os.ErrDeadlineExceeded)} {
		b.behind = slow
		if r = read(t, b, q); strings.Join(texts(r), ",") != "line 2" || !r.TimeLimitHit || !r.ScanLimitHit || r.AtStart {
			t.Errorf("%v: %q %+v", slow, texts(r), r)
		}
	}
	lim := DefaultLimits() // also when the first read took most of the time
	b.behind, b.slow, lim.SearchTime = nil, 700*time.Millisecond, 3*time.Second
	if r, err := (Reader{Backend: b, Limits: lim}).Read(context.Background(), q); err != nil || strings.Join(texts(r), ",") != "line 2" || !r.TimeLimitHit || !r.ScanLimitHit {
		t.Errorf("a slow first read: %q %+v %v", texts(r), r, err)
	}
	b.slow, b.behind = 0, errors.New("the Engine is gone")
	if _, err := (Reader{Backend: b, Limits: DefaultLimits()}).Read(context.Background(), q); err == nil {
		t.Error("another failure is not a time limit")
	}
	// enough lines of the range are among the newest: one read, and nothing later than the range
	b.behind, b.asked, q.Limit = nil, nil, 2
	b.at = nil
	fill(helper.MaxLogLines-5, start)
	fill(5, start.Add(time.Hour))
	if r = read(t, b, q); len(r.Lines) != 2 || r.Lines[1].Text != fmt.Sprintf("line %d", helper.MaxLogLines-6) || len(b.asked) != 1 {
		t.Errorf("%q, %d reads", texts(r), len(b.asked))
	}
	// the live tail never reads the whole log
	q.Cursor, b.asked = r.Cursor, nil
	fill(helper.MaxLogLines, start.Add(time.Hour))
	if r = read(t, b, q); len(r.Lines) != 0 || len(b.asked) != 1 || b.asked[0] != 0 {
		t.Errorf("a poll: %q, asked with until %v", texts(r), b.asked)
	}
}
