package logs

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"maps"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/discover"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// cursorKey signs the cursors of this process. A cursor the agent did not issue, one it issued
// before a restart, or one for another source is refused: its position is never taken from the
// browser's word.
var cursorKey = func() []byte {
	k := make([]byte, 32)
	if _, err := rand.Read(k); err != nil {
		panic("no randomness for the cursor key: " + err.Error())
	}
	return k
}()

// cursor is where to go on from; the source it belongs to is covered by the signature.
type cursor struct {
	P int64  `json:"p,omitempty"` // file offset, or container timestamp in ns
	G string `json:"g,omitempty"` // the identity of the file or container, so a rotation shows
	C string `json:"c,omitempty"` // journal cursor
	S bool   `json:"s,omitempty"` // the position is inside a long line: skip to its end
	// journal: the streams with an unfinished line at C. The rest of it is left out, whenever it comes.
	O []string `json:"o,omitempty"`
}

// maxOpenStreams keeps a cursor within the 2,048 characters of the protocol. With more streams the
// first line of each is left out, by S.
const maxOpenStreams = 16

func journalCursor(at string, open []string) cursor {
	return cursor{C: at, O: open[:min(len(open), maxOpenStreams)], S: len(open) > maxOpenStreams}
}

func sign(q Query, payload string) string {
	m := hmac.New(sha256.New, cursorKey)
	m.Write([]byte(q.Kind + "\x00" + q.Ref + "\x00" + payload))
	return base64.RawURLEncoding.EncodeToString(m.Sum(nil)[:16])
}

// encode makes the cursor of this query's own source.
func (c cursor) encode(q Query) string {
	b, _ := json.Marshal(c)
	p := base64.RawURLEncoding.EncodeToString(b)
	return p + "." + sign(q, p)
}

// decode returns the cursor of this query's own source, or a refusal.
func decode(q Query) (cursor, error) {
	var c cursor
	payload, mac, ok := strings.Cut(q.Cursor, ".")
	b, err := base64.RawURLEncoding.DecodeString(payload)
	if !ok || err != nil || !hmac.Equal([]byte(mac), []byte(sign(q, payload))) || json.Unmarshal(b, &c) != nil || c.P < 0 {
		return c, refuse("bad_cursor", "the cursor is not from this source")
	}
	return c, nil
}

// lineStrings splits data into lines (without the newline), dropping a last empty piece.
func lineStrings(data []byte) []string {
	s := strings.Split(string(data), "\n")
	if s[len(s)-1] == "" {
		s = s[:len(s)-1]
	}
	return s
}

// redactTexts redacts consecutive texts as one, so a secret that spans them (a private key logged
// line by line) is found, and gives them back one by one: RedactText keeps the number of lines.
func redactTexts(texts []string) []string {
	red := strings.Split(discover.RedactText(strings.Join(texts, "\n")), "\n")
	out := make([]string, len(texts))
	for i, s := range texts {
		n := strings.Count(s, "\n") + 1
		out[i], red = strings.Join(red[:n], "\n"), red[n:]
	}
	return out
}

// redactedLines splits data into lines and redacts them. orig holds the length of each line as
// the host wrote it: file offsets come from it. at holds the time of each, read before redaction takes
// a part of it away.
func redactedLines(data []byte) (red []string, orig []int, at []int64) {
	o := lineStrings(data)
	for _, s := range o {
		orig, at = append(orig, len(s)), append(at, LineTime(s))
	}
	return redactTexts(o), orig, at
}

func (r Reader) file(ctx context.Context, q Query, f filter, rep *Reply) error {
	path := q.Ref
	if strings.ContainsAny(path, "*?[") {
		var err error
		if path, err = r.Backend.Newest(ctx, path); err != nil {
			return err
		}
	}
	if q.Cursor != "" {
		c, err := decode(q)
		if err != nil {
			return err
		}
		return r.fileForward(ctx, q, f, rep, path, c)
	}
	return r.fileBackward(ctx, q, f, rep, path)
}

// fileForward reads the lines after the cursor. Only whole lines are consumed, so a line being
// written is read once it is finished, never twice. The byte before the cursor must end a line:
// anything else means the file is not the one the cursor was made for (copytruncate and regrowth),
// and it is read from its top, so a read never starts in the middle of a line.
func (r Reader) fileForward(ctx context.Context, q Query, f filter, rep *Reply, path string, c cursor) error {
	ask := int(r.Limits.ChunkBytes)
	from, lead := c.P, 0
	if c.P > 0 && !c.S {
		from, lead = c.P-1, 1
	}
	chunk, err := r.Backend.FileTail(ctx, path, from, ask)
	if err != nil {
		return err
	}
	pos, data := c.P, chunk.Data
	if chunk.Generation != c.G || chunk.Size < c.P || (lead == 1 && (len(data) == 0 || data[0] != '\n')) {
		rep.Rotated, pos, c.S = true, 0, false
		if chunk, err = r.Backend.FileTail(ctx, path, 0, ask); err != nil {
			return err
		}
		data = chunk.Data
	} else {
		data = data[lead:]
	}
	if c.S { // the rest of a line that was too long: skip it
		i := bytes.IndexByte(data, '\n')
		if i < 0 {
			rep.Cursor = cursor{P: pos + int64(len(data)), G: chunk.Generation, S: true}.encode(q)
			return nil
		}
		data, pos = data[i+1:], pos+int64(i)+1
	}
	more := chunk.Start+int64(len(chunk.Data)) < chunk.Size
	nl := bytes.LastIndexByte(data, '\n')
	huge := nl < 0 && more && len(data) > 0 // one line fills the chunk: take its start, skip its end
	switch {
	case nl >= 0:
		data = data[:nl+1]
	case !huge:
		data = nil
	}
	var lines []raw
	end := pos
	if huge {
		end += int64(len(data))
		lines = append(lines, raw{at: LineTime(string(data)), text: r.cutLine(string(data)), end: end})
	} else {
		red, orig, at := redactedLines(data)
		for i, s := range red {
			end += int64(orig[i]) + 1
			lines = append(lines, raw{at: at[i], text: r.cut(s), end: end})
		}
	}
	gs := r.groups(lines)
	note(rep, gs)
	picked := r.assemble(r.filtered(ctx, gs, f, rep), true, q.Limit, rep)
	next := end // lines that did not match are consumed too
	if rep.Truncated {
		next = picked[len(picked)-1].end
	}
	rep.Cursor = cursor{P: next, G: chunk.Generation, S: huge && next == end}.encode(q)
	return nil
}

// fileBackward reads chunks from the end of the file, newest first, until there are enough
// matching records, the time range is passed, the start of the file is reached or a limit is hit.
func (r Reader) fileBackward(ctx context.Context, q Query, f filter, rep *Reply, path string) error {
	chunk, err := r.Backend.FileTail(ctx, path, -1, int(r.Limits.ChunkBytes))
	if err != nil {
		return err
	}
	gen, scanned := chunk.Generation, int64(len(chunk.Data))
	held, pos := chunk.Data, chunk.Start // held ends with a line end, unless its last line was cut
	next := cursor{P: pos, G: gen}
	if i := bytes.LastIndexByte(held, '\n'); i >= 0 {
		held, next.P = held[:i+1], pos+int64(i)+1
	} else if pos > 0 { // a line longer than a chunk is still being written: show its start, skip its end
		next.P, next.S = pos+int64(len(held)), true
	} else {
		held = nil
	}
	rep.Cursor = next.encode(q)
	var head []raw    // the lines of the oldest record, which may start in older data
	var found []group // matching records, oldest first
	for {
		var carry []byte // a first line cut by the chunk's start belongs to the older chunk
		if pos > 0 {
			n := bytes.IndexByte(held, '\n') + 1
			if n == 0 {
				n = len(held)
			}
			carry, held = held[:min(n, r.Limits.HeldLineBytes)], held[n:]
		}
		var lines []raw
		red, _, at := redactedLines(held)
		for i, s := range red {
			lines = append(lines, raw{at: at[i], text: r.cut(s)})
		}
		if n := len(held); n > 0 && held[n-1] != '\n' {
			lines[len(lines)-1].text = r.cutLine(string(held[bytes.LastIndexByte(held, '\n')+1:]))
		}
		all := r.groups(append(lines, head...))
		head = nil
		if pos > 0 && len(all) > 0 && all[0].continues {
			head, all = all[0].lines, all[1:]
		}
		note(rep, all)
		found = append(r.filtered(ctx, all, f, rep), found...)
		var full bool
		found, full = r.newest(found, q.Limit)
		oldest := int64(0)
		if len(all) > 0 {
			oldest = all[0].line.At
		}
		switch {
		case ctx.Err() != nil:
			rep.TimeLimitHit, rep.ScanLimitHit = true, true
		case pos == 0:
			rep.AtStart = true
		case full:
		case f.since > 0 && oldest != 0 && oldest < f.since:
		case scanned >= r.Limits.MaxScanBytes:
			rep.ScanLimitHit = true
		default:
			from := max(pos-r.Limits.ChunkBytes, 0)
			older, err := r.Backend.FileTail(ctx, path, from, int(pos-from))
			if err != nil && ctx.Err() != nil { // out of time: answer with what was found
				rep.TimeLimitHit, rep.ScanLimitHit = true, true
				break
			} else if err != nil {
				return err
			}
			if older.Generation != gen {
				rep.Rotated = true
				break
			}
			scanned += int64(len(older.Data))
			held, pos = append(append([]byte(nil), older.Data...), carry...), from
			continue
		}
		break
	}
	r.assemble(found, false, q.Limit, rep)
	return nil
}

// newest keeps the groups a reply can hold (the newest ones, oldest first) and says when they
// are enough: the line limit is met or the text fills the reply. The older ones are dropped, so
// a long scan holds a reply's worth of text, never more.
func (r Reader) newest(found []group, limit int) ([]group, bool) {
	size := 0
	for i := len(found) - 1; i >= 0; i-- {
		size += len(found[i].line.Text)
		if len(found)-i > limit || size >= r.Limits.MaxReplyBytes { // one more than the limit, so the reply can say there are more
			return found[i:], true
		}
	}
	return found, len(found) >= limit
}

// ask is how many stored entries to ask for: a filter needs more than it returns, and the oldest
// entry of a full reply may be the rest of a line that began before it, so it is one to spare.
func (f filter) ask(limit int) int {
	if f.active() {
		return helper.MaxLogLines
	}
	return min(limit+1, helper.MaxLogLines)
}

func (f filter) active() bool { return f.text != "" || f.re != nil || f.min > 0 }

// part is one stored entry: a line, or a piece of one that Docker or journald cut because it was long.
type part struct {
	raw           // without the line end
	stream string // stdout and stderr are cut apart, and may be mixed; empty for a message that is never cut
	more   bool   // the line goes on in the next part of this stream
}

// join makes whole lines of the parts, so that redaction sees a secret that lies across a cut.
// cutBefore says older parts exist: the first line of a stream may then be the rest of one, and is
// left out, as nothing would tell a secret in it, unless it is more than edge younger than the first
// part. The rest of a line of the streams in open is left out too: its start was read before. The last
// `unfinished` lines have no end yet, and left has the streams whose line goes on after the parts.
func join(parts []part, cutBefore bool, edge time.Duration, open []string) (lines []raw, unfinished int, left []string) {
	type line struct {
		raw
		drop bool
	}
	going, seen := map[string]*line{}, map[string]bool{}
	for _, s := range open {
		going[s], seen[s] = &line{drop: true}, true
	}
	end := func(l *line) {
		if n := len(lines); n > 0 {
			l.ns = max(l.ns, lines[n-1].ns) // it may have begun before the line that ended before it
		}
		l.open = slices.Sorted(maps.Keys(going))
		if !l.drop {
			lines = append(lines, l.raw)
		}
	}
	for _, p := range parts {
		l := going[p.stream]
		if l == nil {
			l = &line{p.raw, cutBefore && p.stream != "" && !seen[p.stream] && p.ns <= parts[0].ns+edge.Nanoseconds()}
			seen[p.stream] = true
		} else {
			l.text, l.cur = l.text+p.text, p.cur
		}
		if p.more {
			going[p.stream] = l
			continue
		}
		delete(going, p.stream)
		end(l)
	}
	n := len(lines)
	for _, p := range parts { // in the order they came
		if l := going[p.stream]; l != nil {
			l.cur = parts[len(parts)-1].cur // the lines that ended meanwhile are read too
			end(l)
			going[p.stream] = nil // still counted as unfinished
		}
	}
	return lines, len(lines) - n, slices.Sorted(maps.Keys(going))
}

// shown redacts the lines as one text and cuts them.
func (r Reader) shown(lines []raw, unfinished int) []raw {
	texts := make([]string, len(lines))
	for i, l := range lines {
		texts[i] = l.text
	}
	for i, s := range redactTexts(texts) {
		if i < len(lines)-unfinished {
			lines[i].text = r.cut(s)
		} else {
			lines[i].text = r.cutLine(lines[i].text)
		}
	}
	return lines
}

func (r Reader) journal(ctx context.Context, q Query, f filter, rep *Reply) error {
	var c cursor
	if q.Cursor != "" {
		var err error
		if c, err = decode(q); err != nil {
			return err
		}
	}
	ask, forward := f.ask(q.Limit), c.C != ""
	since := q.Since
	if forward {
		since = 0 // journalctl refuses a time and a cursor together: the cursor says where to start
	}
	data, more, err := r.Backend.JournalRead(ctx, q.Ref, c.C, since, q.Until, ask)
	if err != nil {
		return err
	}
	var parts []part
	for _, s := range lineStrings(data) {
		var e map[string]any
		if json.Unmarshal([]byte(s), &e) != nil {
			continue
		}
		us, _ := strconv.ParseInt(str(e["__REALTIME_TIMESTAMP"]), 10, 64)
		parts = append(parts, part{
			raw:    raw{at: us / 1000, ns: us * 1000, sev: journalSeverity(str(e["PRIORITY"])), cur: str(e["__CURSOR"]), text: message(e["MESSAGE"])},
			stream: str(e["_STREAM_ID"]), more: str(e["_LINE_BREAK"]) == "line-max",
		})
	}
	full := !forward && (more || len(parts) >= ask)
	lines, unfinished, left := join(parts, full || c.S, time.Second, c.O) // journald gives each part its own time
	if n := len(parts); n > 0 {                                           // where to go on from when there is no line to show
		q.Cursor = journalCursor(parts[n-1].cur, left).encode(q)
	}
	rep.Truncated = forward && more
	return r.finish(ctx, q, f, rep, r.shown(lines, unfinished), forward, full, func(last raw) string { return journalCursor(last.cur, last.open).encode(q) })
}

func str(v any) string { s, _ := v.(string); return s }

// message is the text of a journal entry: journalctl gives one that is not plain text as a list of bytes.
func message(v any) string {
	list, ok := v.([]any)
	if !ok {
		return str(v)
	}
	b := make([]byte, 0, len(list))
	for _, n := range list {
		f, _ := n.(float64)
		b = append(b, byte(f))
	}
	return strings.ToValidUTF8(string(b), "\uFFFD")
}

func (r Reader) container(ctx context.Context, q Query, f filter, rep *Reply) error {
	var c cursor
	since, ask, forward := q.Since, f.ask(q.Limit), q.Cursor != ""
	if forward {
		var err error
		if c, err = decode(q); err != nil {
			return err
		}
		since, ask = max(q.Since, c.P/int64(time.Second)), helper.MaxLogLines
	}
	want := ask
	if q.Until > 0 { // the newest entries first, as they are quick to read; those after the range are left out below
		ask = helper.MaxLogLines
	}
	data, gen, more, err := r.Backend.DockerLogs(ctx, q.Ref, since, 0, ask)
	if err == nil && forward && gen != c.G { // recreated: the name is another container, read it from its start
		rep.Rotated, c.P = true, 0
		data, gen, more, err = r.Backend.DockerLogs(ctx, q.Ref, q.Since, 0, ask)
	}
	if err != nil {
		return err
	}
	if forward { // where to go on from when there is no new line
		q.Cursor = cursor{P: c.P, G: gen}.encode(q)
	}
	parts := dockerParts(data)
	full := more || len(parts) >= ask // the engine counts parts, not lines
	if q.Until > 0 {
		parts = slices.DeleteFunc(parts, func(p part) bool { return p.ns > q.Until*int64(time.Second) })
	}
	if full && !forward && len(parts) < want && q.Until > 0 { // the range is further back: the log is read from its start
		end, _ := ctx.Deadline() // Read sets one
		older, cancel := context.WithDeadline(ctx, end.Add(-r.Limits.FilterTime))
		defer cancel()
		data, g, more, err := r.Backend.DockerLogs(older, q.Ref, since, q.Until, want)
		switch {
		case err == nil:
			parts, gen = dockerParts(data), g
			full = more || len(parts) >= want
		case timedOut(err): // answer with what the newest entries hold
			rep.TimeLimitHit, rep.ScanLimitHit = true, true
		default:
			return err
		}
	}
	lines, unfinished, _ := join(parts, full, 0, nil) // the parts of a line have one time
	lines = r.shown(lines, unfinished)
	lines = slices.DeleteFunc(lines, func(l raw) bool { return l.ns <= c.P }) // the tail's `since` is in whole seconds
	rep.Truncated = forward && full
	return r.finish(ctx, q, f, rep, lines, forward, full && !forward, func(last raw) string { return cursor{P: last.ns, G: gen}.encode(q) })
}

// dockerPartBytes is the size of the parts Docker stores a long line in. A part is a little longer when
// the cut fell inside a character: each half is stored as a replacement character.
const dockerPartBytes = 16 << 10

// dockerParts reads the Engine's stream. Without a terminal each part is a frame (an 8-byte header:
// the stream and the length) that starts with a timestamp, and the parts of one line have the same
// one. With a terminal there are no frames, and the timestamp is repeated inside the line.
func dockerParts(b []byte) []part {
	var out []part
	unended := map[string]int{} // the last part of each stream, when it has no line end
	add := func(stream string, data []byte) {
		for _, s := range strings.SplitAfter(string(data), "\n") {
			stamp, text, _ := strings.Cut(s, " ")
			t, err := time.Parse(time.RFC3339Nano, stamp)
			if err != nil {
				continue
			}
			for _, piece := range strings.Split(text, stamp+" ") {
				if i, ok := unended[stream]; ok && out[i].ns == t.UnixNano() {
					out[i].more = true
				}
				body, ended := strings.CutSuffix(piece, "\n")
				if delete(unended, stream); !ended {
					unended[stream] = len(out)
				}
				out = append(out, part{raw: raw{at: t.UnixMilli(), ns: t.UnixNano(), text: body}, stream: stream, more: !ended && len(body) >= dockerPartBytes})
			}
		}
	}
	if len(b) < 8 || b[0] > 2 || b[1] != 0 || b[2] != 0 || b[3] != 0 {
		add("terminal", b)
		return out
	}
	for len(b) >= 8 {
		n := min(int(binary.BigEndian.Uint32(b[4:8])), len(b)-8)
		add(string(b[:1]), b[8:8+n])
		b = b[8+n:]
	}
	return out
}

// finish is the part journal and container reads share: the lines are in order, and the cursor is
// that of the last line returned (or of the last line seen, when nothing matched). full says that
// older entries were not read.
func (r Reader) finish(ctx context.Context, q Query, f filter, rep *Reply, lines []raw, forward, full bool, cur func(raw) string) error {
	gs := r.groups(lines)
	note(rep, gs)
	picked := r.assemble(r.filtered(ctx, gs, f, rep), forward, q.Limit, rep)
	rep.AtStart = !forward && q.Since == 0 && !full
	switch {
	case rep.Truncated && forward && len(picked) > 0:
		last := picked[len(picked)-1]
		rep.Cursor = cur(raw{cur: last.cur, ns: last.ns, open: last.open})
	case len(lines) > 0:
		rep.Cursor = cur(lines[len(lines)-1])
	case q.Cursor != "":
		rep.Cursor = q.Cursor
	}
	if full && f.active() {
		rep.ScanLimitHit = true
	} else if full {
		rep.Truncated = true
	}
	return nil
}
