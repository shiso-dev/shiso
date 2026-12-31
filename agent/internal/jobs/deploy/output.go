package deploy

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"slices"
	"unicode/utf8"
)

const (
	MaxLine = 2048 // bytes of one line, as for every job

	// What one task can carry back: 64 KB in all, 1,024 entries in a list, 8,192 characters in a text
	// (docs/protocol/schemas/task-result.json). The rest is for the names around them.
	maxResult = 60 << 10
	maxList   = 1024
	maxText   = 8192
	piece     = 300 // bytes of a value in one line; JSON writes at most six for one
)

// Result is the answer to a request: texts by key. A list has several.
type Result map[string][]string

// Lists are the keys that can come several times, or never.
var Lists = []string{"changed", "shared", "shared_text", "addons_path", "addons_path_ignored"}

// Releases is the key of the release folders that are there, which the place job says; a check has none.
const Releases = "releases"

// FactsLists are those of an answer of `job run facts`.
var FactsLists = []string{"folders", "modules"}

// Text is the key of what the setup job shows: a list of lines. A check has none.
const Text = "text"

// Every key a result can have, in the order it is written.
var resultKeys = append([]string{"result", "reason", "environment", "environment_kind", "service", "release", "database", "addons_path_reason", "odoo_conf_fingerprint", "free_mb", "version", "fingerprint", "may_copy", "next", "others", "folder", Releases, Text}, slices.Concat(Lists, FactsLists)...)

// line is one line of the job's output. A result does not fit in one, so it comes in numbered parts, and the last line
// says how many there were.
type line struct {
	V     int    `json:"v"`
	Event string `json:"event"` // started, part, done, failed
	ID    string `json:"id,omitempty"`
	N     int    `json:"n,omitempty"`
	Key   string `json:"key,omitempty"`
	More  bool   `json:"more,omitempty"` // the value goes on in the next part
	Value string `json:"value,omitempty"`
	Parts int    `json:"parts,omitempty"`
	Error string `json:"error,omitempty"`
	Why   string `json:"why,omitempty"` // for the administrator, who reads the journal
}

// Output writes what a run has to say, for the journal.
type Output struct{ W io.Writer }

func (o Output) write(l line) {
	l.V = 1
	b, _ := json.Marshal(l) // a struct of numbers and texts always marshals
	o.W.Write(append(b, '\n'))
}

// Start says which request the lines after it answer.
func (o Output) Start(id string) { o.write(line{Event: "started", ID: id}) }

// Fail is the last line of a run that did not do what it was started for.
func (o Output) Fail(code string) { o.FailBecause(code, "") }

// FailBecause is Fail with a short text for whoever reads the journal of the server.
func (o Output) FailBecause(code, why string) {
	o.write(line{Event: "failed", Error: code, Why: why})
}

// Done is the last line of every other run, after the whole result. One that is too large is a failure, never a
// shorter one.
func (o Output) Done(r Result) {
	var parts []line
	for _, key := range resultKeys {
		for _, v := range r[key] {
			for {
				cut := len(v)
				if cut > piece {
					for cut = piece; !utf8.RuneStart(v[cut]); cut-- {
					}
				}
				parts = append(parts, line{Event: "part", N: len(parts) + 1, Key: key, More: cut < len(v), Value: v[:cut]})
				if v = v[cut:]; v == "" {
					break
				}
			}
		}
	}
	if r.tooLarge() {
		o.Fail("too_large")
		return
	}
	for _, l := range parts {
		o.write(l)
	}
	o.write(line{Event: "done", Parts: len(parts)})
}

func (r Result) tooLarge() bool {
	for _, values := range r {
		for _, v := range values {
			if len(v) > maxText {
				return true
			}
		}
		if len(values) > maxList {
			return true
		}
	}
	b, _ := json.Marshal(r)
	return len(b) > maxResult
}

// Failed is the reason a run gave, by its word for it.
type Failed string

func (f Failed) Error() string { return "the deploy job ended: " + string(f) }

var errNotWhole = errors.New("the answer of the deploy job is not whole")

var word = regexp.MustCompile(`^[a-z_]{1,40}$`)

// Gather puts the answer to one request together from the lines of one run. Anything but the next line that this job
// would write is an error: the reader cannot know what is missing.
type Gather struct {
	ID      string
	Result  Result
	started bool
	n       int
	open    bool // the last value goes on
	key     string
}

// Add takes the next line. ended is true after the last one, and only then is Result an answer.
func (g *Gather) Add(text string) (ended bool, err error) {
	var l line
	if len(text) > MaxLine || json.Unmarshal([]byte(text), &l) != nil || l.V != 1 {
		return false, errNotWhole
	}
	if again, err := json.Marshal(l); err != nil || string(again) != text { // no unknown, repeated or other field
		return false, errNotWhole
	}
	if l.Event == "failed" && l == (line{V: 1, Event: "failed", Error: l.Error, Why: l.Why}) && word.MatchString(l.Error) {
		return false, Failed(l.Error)
	}
	if !g.started {
		g.started, g.Result = l == (line{V: 1, Event: "started", ID: g.ID}), Result{}
		if !g.started {
			return false, fmt.Errorf("%w: it answers another request", errNotWhole)
		}
		return false, nil
	}
	switch l {
	case line{V: 1, Event: "part", N: g.n + 1, Key: l.Key, More: l.More, Value: l.Value}:
		g.n++
		return false, g.part(l)
	case line{V: 1, Event: "done", Parts: g.n}:
		if g.open || g.Result.tooLarge() {
			return false, errNotWhole
		}
		return true, nil
	}
	return false, errNotWhole
}

func (g *Gather) part(l line) error {
	known, several := false, l.Key == Text || l.Key == Releases
	for _, k := range resultKeys {
		known = known || k == l.Key
	}
	for _, k := range slices.Concat(Lists, FactsLists) {
		several = several || k == l.Key
	}
	values := g.Result[l.Key]
	switch {
	case !known, g.open && g.key != l.Key, !g.open && !several && len(values) > 0:
		return errNotWhole
	case g.open:
		values[len(values)-1] += l.Value
	default:
		g.Result[l.Key] = append(values, l.Value)
	}
	g.open, g.key = l.More, l.Key
	return nil
}
