package logs

import (
	"context"
	"runtime"
	"strings"
	"testing"
	"time"
)

// hugeFile is a host with one log file too large to hold: size bytes, made on demand, and the
// most memory in use while it was read.
type hugeFile struct {
	*fake
	size int64
	at   func(i int64) byte
	base uint64
	peak uint64
}

func (h *hugeFile) FileTail(_ context.Context, _ string, offset int64, limit int) (Chunk, error) {
	var m runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&m)
	if h.base == 0 {
		h.base = m.HeapAlloc
	}
	h.peak = max(h.peak, m.HeapAlloc-min(m.HeapAlloc, h.base))
	if offset < 0 {
		offset = max(h.size-int64(limit), 0)
	}
	b := make([]byte, max(min(int64(limit), h.size-offset), 0))
	for i := range b {
		b[i] = h.at(offset + int64(i))
	}
	return Chunk{Data: b, Start: offset, Size: h.size, Generation: "g1"}, nil
}

const heldBound = 8 << 20 // bytes in use between two reads of the host

// A line of 50 MiB, finished or still being written, is shown as its marked start; the memory in
// use while it is read stays under a fixed bound, and the tail goes on after it.
func TestAHugeLineIsBoundedAndMarked(t *testing.T) {
	const size = 50 << 20
	for name, last := range map[string]byte{"finished": '\n', "being written": 'x'} {
		first, start := odoo("INFO", "before")+"\n", odoo("ERROR", "huge ")
		head := first + start
		h := &hugeFile{fake: newFake(), size: size, at: func(i int64) byte {
			switch {
			case i < int64(len(head)):
				return head[i]
			case i == size-1:
				return last
			}
			return 'x'
		}}
		lim := DefaultLimits()
		lim.SearchTime = time.Minute // memory is measured here, not speed
		r, err := Reader{Backend: h, Limits: lim}.Read(context.Background(), fileQuery)
		if err != nil || len(r.Lines) != 2 || !r.AtStart {
			t.Fatalf("%s: %d lines, %v", name, len(r.Lines), err)
		}
		got := r.Lines[1].Text
		if !strings.HasPrefix(got, start) || !strings.HasSuffix(got, Truncated) || len(got) > lim.MaxLineBytes+len(Truncated) || r.Lines[1].Severity != "error" {
			t.Errorf("%s: %d bytes, %.60q", name, len(got), got)
		}
		if h.peak > heldBound {
			t.Errorf("%s: %d MiB held", name, h.peak>>20)
		}
		q := fileQuery
		q.Cursor = r.Cursor
		if r, err = (Reader{Backend: h, Limits: lim}).Read(context.Background(), q); err != nil || r.Rotated || len(r.Lines) != 0 {
			t.Errorf("%s: the tail after it: rotated=%v, %d lines, %v", name, r.Rotated, len(r.Lines), err)
		}
	}
}

// A search that finds one short line in each chunk holds those lines, not the chunks around them.
func TestAFoundLineDoesNotHoldItsChunk(t *testing.T) {
	line := odoo("ERROR", "needle") + "\n"
	filler := strings.Repeat("y", 1023) + "\n"
	chunk := DefaultLimits().ChunkBytes
	h := &hugeFile{fake: newFake(), size: 24 * chunk, at: func(i int64) byte {
		if i %= chunk; i >= 1024 && i < 1024+int64(len(line)) {
			return line[i-1024]
		}
		return filler[i%1024]
	}}
	q := fileQuery
	q.Text, q.Limit = "needle", 2000
	lim := DefaultLimits()
	lim.SearchTime = time.Minute
	r, err := Reader{Backend: h, Limits: lim}.Read(context.Background(), q)
	if err != nil || len(r.Lines) != 24 {
		t.Fatalf("%d lines, %v", len(r.Lines), err)
	}
	if h.peak > heldBound {
		t.Errorf("%d MiB held", h.peak>>20)
	}
}

// A secret that lies across the place where a long line is cut is never shown in part: not when
// the text before it was redacted to almost nothing, read from the end or by the tail.
func TestASecretAcrossTheCutOfALongLineIsNotShown(t *testing.T) {
	lim := DefaultLimits()
	secret := strings.Repeat("hunter2x", 40000)
	// the tail's cut falls after the first 7 characters of this token: too few for its rule to know it (the read starts
	// one byte early, at the line end before)
	short := strings.Repeat("p", int(lim.ChunkBytes)-1-len(odoo("INFO", "password= bearer hunter2")))
	for name, body := range map[string]string{
		"short":  "password=" + short + " bearer hunter2" + secret,
		"dsn":    "postgres://odoo:" + secret + "@db/acme",
		"quoted": `password="two ` + strings.ReplaceAll(secret, "x", " ") + `" host=db`,
		"shrunk": "password=" + strings.Repeat("p", int(lim.ChunkBytes)-200000) + " https://" + secret + "@db/acme",
	} {
		for _, pad := range []int{0, 1 << 19} { // the line's end in the same chunk, or far away
			f := newFake()
			f.append(odoo("INFO", "before"))
			first := read(t, f, fileQuery)
			f.append(odoo("INFO", body+strings.Repeat(" z", pad)), odoo("INFO", "after"))
			tail := fileQuery
			tail.Cursor = first.Cursor
			var seen []string
			for range 6 {
				r := read(t, f, tail)
				seen, tail.Cursor = append(seen, texts(r)...), r.Cursor
			}
			for way, got := range map[string][]string{"backward": texts(read(t, f, fileQuery)), "tail": seen} {
				if all := strings.Join(got, "\n"); strings.Contains(all, "hunter2") || !strings.HasSuffix(all, "after") {
					t.Errorf("%s, %s, pad %d: %d bytes, secret shown: %v", name, way, pad, len(all), strings.Contains(all, "hunter2"))
				}
			}
		}
	}
}
