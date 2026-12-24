package backup

import (
	"crypto/rand"
	"encoding/json"
	"io"
	"os"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

// Line is one line of the job's output, which the agent reads from the journal. It holds numbers and
// fixed words only: never a name, a path or a server's error text. A backup is complete only when the
// line says "done" and "complete": true; "not_complete" and "failed" are the other two ends.
type Line struct {
	V              int    `json:"v"`
	Event          string `json:"event"`                   // started, progress, done, not_complete, failed
	InvocationID   string `json:"invocation_id,omitempty"` // in started only, the first line: it names the run
	Phase          string `json:"phase,omitempty"`
	Attempt        int    `json:"attempt,omitempty"`
	Files          int    `json:"files,omitempty"`
	FilesTotal     int    `json:"files_total,omitempty"`
	Bytes          int64  `json:"bytes,omitempty"`
	BytesTotal     int64  `json:"bytes_total,omitempty"`
	Missing        int    `json:"missing,omitempty"`
	Damaged        int    `json:"damaged,omitempty"`
	LeftOut        int    `json:"left_out,omitempty"` // whole tables that are not in the dump
	Complete       *bool  `json:"complete,omitempty"` // in done (true) and not_complete (false) only
	Backup         string `json:"backup,omitempty"`   // the finished folder's name; with unsent_backup_waiting, one that waits
	ManifestSHA256 string `json:"manifest_sha256,omitempty"`
	Error          string `json:"error,omitempty"`
	Removed        int    `json:"removed,omitempty"`        // backups that SHISO ordered away
	PostgresMajor  int    `json:"postgres_major,omitempty"` // with pg_dump_version_missing

	*copydb.Subscription // in done and not_complete only
}

const progressEvery = 5 * time.Second

type output struct {
	w     io.Writer
	now   func() time.Time
	last  time.Time
	ended bool
}

func (o *output) write(l Line) {
	l.V = 1
	b, _ := json.Marshal(l) // a struct of numbers and strings always marshals
	o.w.Write(append(b, '\n'))
}

// progress writes at most one line per progressEvery and nothing after the final one.
func (o *output) progress(l Line) {
	if o.ended || o.now().Sub(o.last) < progressEvery {
		return
	}
	o.last = o.now()
	l.Event = "progress"
	o.write(l)
}

func (o *output) final(l Line) {
	o.ended = true
	o.write(l)
}

const failureFile = "last-failure.json"

// record writes the failure's details, when there are any, for the server's admin.
func record(e *copydb.Error, folder, invocation string, at time.Time) {
	if e.Detail == "" && len(e.Files) == 0 {
		return
	}
	b, _ := json.MarshalIndent(map[string]any{
		"at": at.UTC(), "invocation_id": invocation, "error": e.Code, "detail": e.Detail, "files": e.Files,
	}, "", "  ")
	root, err := os.OpenRoot(folder)
	if err != nil {
		return // best effort: the output has the code
	}
	defer root.Close()
	name := partialPrefix + rand.Text() // a new file that takes the name: others may have put anything there
	f, err := copydb.CreateFile(root, name)
	if err != nil {
		return
	}
	f.Write(b)
	f.Close()
	if root.Rename(name, failureFile) != nil {
		root.Remove(name)
	}
}

const maxLine = 2048 // bytes

var (
	word     = regexp.MustCompile(`^[a-z_]{0,40}$`)
	checksum = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

// ParseLine reads one line of the job's output for the agent. Anything but a line this job would write
// is refused: the reader cannot know what else it is, and must neither show it nor take it for a result.
// The job runs as the client's own user, so a text or a number where this job writes none is refused too.
func ParseLine(text string) (Line, bool) {
	var l Line
	d := json.NewDecoder(strings.NewReader(text))
	d.DisallowUnknownFields()
	if len(text) > maxLine || d.Decode(&l) != nil || l.V != 1 || !word.MatchString(l.Phase) || !word.MatchString(l.Error) {
		return Line{}, false
	}
	for _, n := range []int64{int64(l.Attempt), int64(l.Files), int64(l.FilesTotal), l.Bytes, l.BytesTotal, int64(l.Missing), int64(l.Damaged), int64(l.LeftOut),
		int64(l.PostgresMajor), int64(l.Removed)} {
		if n < 0 || n > canonicaljson.MaxInt { // the agent cannot send a larger one
			return Line{}, false
		}
	}
	bare := l.Backup == "" && l.ManifestSHA256 == "" && l.Complete == nil && l.Subscription == nil
	switch l.Event {
	case "started":
		return l, bare && invocationID.MatchString(l.InvocationID)
	case "progress":
		return l, bare && l.InvocationID == ""
	case "failed":
		if l.Error == "unsent_backup_waiting" && IsFinished(l.Backup) && !strings.HasSuffix(l.Backup, copydb.NotCompleteSuffix) {
			bare = l.ManifestSHA256 == "" && l.Complete == nil && l.Subscription == nil
		}
		return l, bare && l.InvocationID == "" && l.Error != ""
	case "done", "not_complete":
		done := l.Event == "done"
		return l, l.InvocationID == "" && l.Complete != nil && *l.Complete == done && (l.Missing+l.Damaged+l.LeftOut == 0) == done && checksum.MatchString(l.ManifestSHA256) &&
			finishedName.MatchString(l.Backup) && strings.HasSuffix(l.Backup, copydb.NotCompleteSuffix) != done && wellFormed(l.Subscription)
	}
	return Line{}, false
}

// wellFormed: a job from before says nothing (nil); else every text has its form.
func wellFormed(s *copydb.Subscription) bool {
	return s == nil || s.Enterprise != nil &&
		(s.Until == "" || isTime(time.DateOnly, s.Until)) &&
		(s.Reason == "" || s.Reason == "unknown" || slices.Contains(copydb.Reasons, s.Reason)) &&
		(s.CheckedAt == "" || isTime(utcSecond, s.CheckedAt)) &&
		(s.OdooID == "" || checksum.MatchString(s.OdooID))
}
