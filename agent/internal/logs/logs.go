// Package logs reads logs for the platform (decision 0170): from a container, the journal
// of an allowed unit, or a log file, always through the root helper, and always bounded, redacted
// and parsed on the agent before one byte leaves the host. Nothing here stores a line.
package logs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"regexp"
	"regexp/syntax"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/shiso-dev/shiso/agent/internal/discover"
)

// Source kinds.
const (
	KindContainer = "container" // Ref: a container name in the helper's allow_log_containers
	KindJournal   = "journal"   // Ref: a unit named in the helper's allow_log_units
	KindFile      = "file"      // Ref: a path, or a pattern whose newest file is read
)

// Truncated ends a line that was cut at Limits.MaxLineBytes.
const Truncated = " [truncated]"

// Limits is the one table of bounds. Nothing else in the package has a number of its own.
type Limits struct {
	MaxLines      int           // groups per reply
	MaxReplyBytes int           // bytes of the encoded JSON reply: under the platform's 256 KiB body limit
	MaxLineBytes  int           // one line is cut here
	HeldLineBytes int           // bytes kept of a line whose start is still to be read: more than is shown
	MaxGroupLines int           // lines of one traceback kept
	MaxGroupBytes int           // bytes of one traceback kept
	MaxRegexLen   int           // characters of a regex
	MaxRegexInsts int           // instructions of a compiled regex: its cost is text size times this
	SearchTime    time.Duration // one request
	FilterTime    time.Duration // the end of it that a container's second read leaves, to search what the first one found
	MaxRange      time.Duration // since to until
	ClockSlack    time.Duration // allowed over MaxRange: since is by the browser's clock, now by this host's
	MaxScanBytes  int64         // bytes read from the host for one request
	ChunkBytes    int64         // bytes asked of the helper at a time (at most helper.MaxLogBytes)
}

func DefaultLimits() Limits {
	return Limits{
		MaxLines: 2000, MaxReplyBytes: 200 << 10, MaxLineBytes: 16 << 10, HeldLineBytes: 64 << 10, MaxGroupLines: 500, MaxGroupBytes: 64 << 10, MaxRegexLen: 256, MaxRegexInsts: 250,
		SearchTime: 10 * time.Second, FilterTime: 2 * time.Second, MaxRange: 24 * time.Hour, ClockSlack: 5 * time.Minute, MaxScanBytes: 200 << 20, ChunkBytes: 512 << 10,
	}
}

// Query is one bounded read. Since and Until are Unix seconds (0 is open). With a Cursor the read
// goes forward from it, for the live tail; without one it returns the newest lines that match.
type Query struct {
	Kind        string `json:"kind"`
	Ref         string `json:"ref"`
	Since       int64  `json:"since"`
	Until       int64  `json:"until"`
	Limit       int    `json:"limit"`
	Text        string `json:"text"`         // plain text, case-insensitive
	Regex       string `json:"regex"`        // RE2
	MinSeverity string `json:"min_severity"` // debug, info, warning, error, critical, or empty
	Cursor      string `json:"cursor"`
}

// Line is one log line or one group (a traceback is joined to its first line). At is Unix
// milliseconds, 0 when the line carries no time.
type Line struct {
	At       int64  `json:"at,omitempty"`
	Severity string `json:"severity"`
	Text     string `json:"text"`
}

// Reply is what leaves the host. Oldest is the oldest line this read saw and AtStart says it saw
// the start of the log, so the screen can say how far back the host keeps logs.
type Reply struct {
	Lines        []Line `json:"lines"`
	Cursor       string `json:"cursor,omitempty"`
	Oldest       int64  `json:"oldest,omitempty"` // Unix seconds
	AtStart      bool   `json:"at_start,omitempty"`
	Truncated    bool   `json:"truncated,omitempty"` // more lines match than were returned
	ScanLimitHit bool   `json:"scan_limit_hit,omitempty"`
	TimeLimitHit bool   `json:"time_limit_hit,omitempty"`
	Rotated      bool   `json:"rotated,omitempty"`
}

// Refused is a request the bounds do not allow; Code is stable, Message is for people.
type Refused struct{ Code, Message string }

func (e *Refused) Error() string { return e.Code + ": " + e.Message }

func refuse(code, msg string) error { return &Refused{code, msg} }

// Chunk is part of a file: Data starts at offset Start of a file that is Size bytes now.
type Chunk struct {
	Data        []byte
	Start, Size int64
	Generation  string
}

// Backend is the root helper, or a fake in tests.
type Backend interface {
	// DockerLogs reads a container by name; generation says which container the name is now.
	// more, here and for the journal, says the reply was cut at the helper's byte limit.
	DockerLogs(ctx context.Context, name string, since, until int64, limit int) (data []byte, generation string, more bool, err error)
	JournalRead(ctx context.Context, unit, cursor string, since, until int64, limit int) (data []byte, more bool, err error)
	FileTail(ctx context.Context, path string, offset int64, limit int) (Chunk, error)
	Newest(ctx context.Context, pattern string) (string, error)
}

type Reader struct {
	Backend Backend
	Limits  Limits
	Now     func() time.Time
}

var severityRank = map[string]int{"debug": 1, "info": 2, "warning": 3, "error": 4, "critical": 5}

// filter is the validated search of one query.
type filter struct {
	text         string
	re           *regexp.Regexp
	min          int
	since, until int64 // ms
}

func (r Reader) prepare(q Query) (filter, error) {
	l, f := r.Limits, filter{text: strings.ToLower(q.Text)}
	if q.Kind != KindContainer && q.Kind != KindJournal && q.Kind != KindFile || q.Ref == "" || len(q.Ref) > 4096 {
		return f, refuse("bad_source", "the source is not one this agent reads")
	}
	if q.Limit < 1 || q.Limit > l.MaxLines {
		return f, refuse("bad_limit", "the line limit is 1 to "+strconv.Itoa(l.MaxLines))
	}
	if len(q.Regex) > l.MaxRegexLen {
		return f, refuse("regex_too_long", "a regex is at most "+strconv.Itoa(l.MaxRegexLen)+" characters")
	}
	if q.Regex != "" {
		re, err := regexp.Compile(q.Regex) // RE2: no backtracking, but the cost is text size times program size
		if err != nil {
			return f, refuse("regex_invalid", "the regex does not compile")
		}
		if !smallProgram(q.Regex, l.MaxRegexInsts) {
			return f, refuse("regex_too_long", "the regex is too complex")
		}
		f.re = re
	}
	if q.MinSeverity != "" {
		if f.min = severityRank[q.MinSeverity]; f.min == 0 {
			return f, refuse("bad_severity", "the severity is not known")
		}
	}
	until := q.Until
	if until == 0 {
		until = r.now().Unix()
	}
	if q.Since < 0 || q.Until < 0 || (q.Since > 0 && until < q.Since) || (q.Since > 0 && time.Duration(until-q.Since)*time.Second > l.MaxRange+l.ClockSlack) {
		return f, refuse("range_too_large", "the time range is at most "+l.MaxRange.String())
	}
	f.since, f.until = q.Since*1000, q.Until*1000
	return f, nil
}

// smallProgram says whether the regex compiles to at most max instructions.
func smallProgram(expr string, max int) bool {
	re, err := syntax.Parse(expr, syntax.Perl)
	if err != nil {
		return false
	}
	prog, err := syntax.Compile(re.Simplify())
	return err == nil && len(prog.Inst) <= max
}

func (r Reader) now() time.Time {
	if r.Now != nil {
		return r.Now()
	}
	return time.Now()
}

// Read answers one query. Hitting the time limit is not an error: the reply holds what was found
// and says TimeLimitHit.
func (r Reader) Read(ctx context.Context, q Query) (Reply, error) {
	f, err := r.prepare(q)
	if err != nil {
		return Reply{}, err
	}
	ctx, cancel := context.WithTimeout(ctx, r.Limits.SearchTime)
	defer cancel()
	rep := Reply{Lines: []Line{}}
	switch q.Kind {
	case KindFile:
		err = r.file(ctx, q, f, &rep)
	case KindJournal:
		err = r.journal(ctx, q, f, &rep)
	default:
		err = r.container(ctx, q, f, &rep)
	}
	if timedOut(err) {
		rep.TimeLimitHit, err = true, nil
	}
	return rep, err
}

func timedOut(err error) bool {
	return errors.Is(err, context.DeadlineExceeded) || errors.Is(err, os.ErrDeadlineExceeded) // the second: the helper's socket
}

// raw is one line as the host gave it. end is the file offset after it, cur the journal cursor, ns the
// container timestamp: whichever the source uses to continue from.
type raw struct {
	at, ns, end int64
	sev, text   string
	cur         string
	open        []string // the streams whose line was unfinished when this one ended: its rest comes after cur
}

// cutAt shortens s to at most n bytes, on a character boundary.
func cutAt(s string, n int) string {
	if n >= len(s) {
		return s
	}
	for n > 0 && !utf8.RuneStart(s[n]) {
		n--
	}
	return s[:n]
}

// cut shortens a line at the cap and marks the cut. The text is redacted before it comes here: a
// secret must not be cut in two and left half-matched.
func (r Reader) cut(s string) string {
	s = strings.TrimRight(s, "\r")
	if len(s) > r.Limits.MaxLineBytes {
		return cutAt(s, r.Limits.MaxLineBytes) + Truncated
	}
	return strings.Clone(s) // a part of a chunk would keep the whole chunk in memory
}

// cutLine redacts and cuts the start of a line whose end is not here. A secret may lie across the
// missing end: closing it (a DSN's @, a quote) lets its rule match, and when redaction leaves so
// little that the text near the end would be shown, none of the line is.
func (r Reader) cutLine(start string) string {
	s := discover.RedactText(start + `@"'`)
	if len(s) < 2*r.Limits.MaxLineBytes {
		return "[line too long to show]" + Truncated
	}
	return r.cut(s)
}

// group is one log record: its first line and the lines that continue it. It holds at most
// MaxGroupLines lines and MaxGroupBytes of text, however long the record is.
type group struct {
	line      Line
	lines     []raw
	end       int64
	cur       string
	ns        int64
	open      []string
	capped    bool
	continues bool // the first line is itself a continuation (its head is in older data)
}

func continuation(text string) bool {
	return text != "" && (text[0] == ' ' || text[0] == '\t' || strings.HasPrefix(text, "Traceback") || strings.HasPrefix(text, `File "`))
}

// groups joins continuation lines to the line before them, redacts each joined record again (a
// name and its value may be on different lines), and never splits a group.
func (r Reader) groups(lines []raw) []group {
	var out []group
	for i, l := range lines {
		if n := len(out); n > 0 && continuation(l.text) {
			g := &out[n-1]
			g.end, g.cur, g.ns, g.open = l.end, l.cur, max(g.ns, l.ns), l.open
			switch {
			case g.capped:
			case len(g.lines) >= r.Limits.MaxGroupLines || len(g.line.Text)+1+len(l.text) > r.Limits.MaxGroupBytes:
				mark := strings.TrimSpace(Truncated)
				g.capped = true
				g.line.Text += "\n" + mark
				g.lines = append(g.lines, raw{text: "\t" + mark, end: l.end, cur: l.cur, ns: l.ns}) // a regroup keeps the mark
			default:
				g.line.Text += "\n" + l.text
				g.lines = append(g.lines, l)
			}
			continue
		}
		sev := l.sev
		if sev == "" {
			sev = Severity(l.text)
		}
		at := l.at
		if at == 0 {
			at = LineTime(l.text)
		}
		out = append(out, group{line: Line{At: at, Severity: sev, Text: l.text}, lines: []raw{l}, end: l.end, cur: l.cur, ns: l.ns, open: l.open, continues: i == 0 && continuation(l.text)})
	}
	for i := range out {
		if len(out[i].lines) > 1 {
			out[i].line.Text = discover.RedactText(out[i].line.Text)
		}
	}
	return out
}

func (f filter) match(g group) bool {
	if at := g.line.At; at != 0 && (f.since > 0 && at < f.since || f.until > 0 && at > f.until) {
		return false
	}
	if f.min > 0 && severityRank[g.line.Severity] < f.min {
		return false
	}
	t := g.line.Text
	return (f.text == "" || strings.Contains(strings.ToLower(t), f.text)) && (f.re == nil || f.re.MatchString(t))
}

// encode is how a value goes on the wire: JSON without HTML escaping, which would turn a `<` into six bytes.
func encode(v any) []byte {
	var b bytes.Buffer
	e := json.NewEncoder(&b)
	e.SetEscapeHTML(false)
	_ = e.Encode(v)
	return bytes.TrimRight(b.Bytes(), "\n")
}

// replyOverhead is the room kept for the envelope, the cursor and the flags.
const replyOverhead = 2 << 10

// fit cuts a line until its encoding is at most budget bytes.
func fit(l Line, budget int) Line {
	for n := len(encode(l)); n > budget && len(l.Text) > 0; n = len(encode(l)) {
		l.Text = cutAt(strings.TrimSuffix(l.Text, Truncated), len(l.Text)*budget/n*9/10) + Truncated
	}
	return l
}

// assemble picks the groups that go in the reply: the first ones after a cursor, else the newest.
// It stops at the line limit or the byte limit (measured on the encoded JSON), never inside a
// group; a group that alone is over the limit is cut.
func (r Reader) assemble(gs []group, forward bool, limit int, rep *Reply) []group {
	var picked []group
	size, budget := 0, r.Limits.MaxReplyBytes-replyOverhead
	for i := range gs {
		g := gs[i]
		if !forward {
			g = gs[len(gs)-1-i]
		}
		n := len(encode(g.line)) + 1
		if len(picked) >= limit || (len(picked) > 0 && size+n > budget) {
			rep.Truncated = true
			break
		}
		if n > budget {
			g.line, rep.Truncated = fit(g.line, budget-1), true
			n = len(encode(g.line)) + 1
		}
		picked, size = append(picked, g), size+n
	}
	if !forward {
		for i, j := 0, len(picked)-1; i < j; i, j = i+1, j-1 {
			picked[i], picked[j] = picked[j], picked[i]
		}
	}
	for _, g := range picked {
		rep.Lines = append(rep.Lines, g.line)
	}
	return picked
}

// filtered keeps the groups that match. When the time is up it returns the ones found so far and
// says so.
func (r Reader) filtered(ctx context.Context, gs []group, f filter, rep *Reply) []group {
	var out []group
	for _, g := range gs {
		if ctx.Err() != nil {
			rep.TimeLimitHit, rep.ScanLimitHit = true, true
			break
		}
		if f.match(g) {
			out = append(out, g)
		}
	}
	return out
}

// note records the oldest time any line carried.
func note(rep *Reply, gs []group) {
	for _, g := range gs {
		if at := g.line.At; at != 0 && (rep.Oldest == 0 || at/1000 < rep.Oldest) {
			rep.Oldest = at / 1000
		}
	}
}
