package fetch

import (
	"bytes"
	"encoding/json"
	"io"
	"regexp"
	"strings"
	"unicode"
	"unicode/utf8"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
)

// The reasons a run can end for. SHISO has the text for each (platform/source/placement.py): what Git or a Git host says
// never leaves this server.
const (
	badRequest       = "bad_request"
	badList          = "bad_list"          // what this server allows cannot be read, or allows nothing
	otherEnvironment = "other_environment" // the request is for another one than the list
	notAllowed       = "not_allowed"       // an address that is not on the list
	enterprise       = "enterprise"        // Odoo's own repository has a job of its own
	noHostKey        = "no_host_key"
	programsMissing  = "programs_missing"
	noKeys           = "no_keys"
	badKey           = "key"
	diskFull         = "disk_full"
	stopped          = "stopped"
	timeOver         = "time"
	tooLarge         = "size"
	versionTooLarge  = "version_size"
	tooManyFiles     = "too_many_files" // the lists of files, however little the files take
	tooManyLinks     = "too_many_links"
	linksTooLong     = "links_too_long" // their paths and targets
	cannotWrite      = "cannot_write"
	failed           = "failed"
	oldForm          = "old_form"
	sha256Numbers    = "sha256"
	badAnswer        = "answer"
	branchGone       = "branch_gone"
	notOnBranch      = "commit_not_on_branch"
	badTree          = "bad_tree" // a name or a kind of file that no release may hold
	badModules       = "bad_gitmodules"
	moduleNoAddress  = "submodule_no_address"
	moduleNotAllowed = "submodule_not_allowed"
	moduleNotFetched = "submodule_not_fetched"
	moduleCommit     = "submodule_commit" // on no branch or tag of its repository
	moduleInModule   = "submodule_in_submodule"

	unclearAddress    = "submodule_address" // none that means one repository
	tooManySubmodules = "too_many_submodules"
)

// Failure is why a run ended, with what SHISO needs to name it.
type Failure struct {
	Word       string
	Repository int    // which one of the request's, from 1; 0 for none
	Folder     string // the submodule it is about
	Inner      string // the submodule in that one
	InnerName  string // the repository of Inner, when it can be said
}

func (f *Failure) Error() string { return f.Word }

func fail(word string) error { return &Failure{Word: word} }

// The good ends.
const (
	Fetched      = "fetched"       // the copies are new, and another run writes the files
	Ready        = "ready"         // the files are written
	AlreadyThere = "already_there" // they were, from an earlier run
)

// Line is one line of the job's output, which the agent reads from the journal. It holds numbers, fixed words and at
// most the folder of a submodule, in a form that is safe to show.
type Line struct {
	V          int    `json:"v"`
	Event      string `json:"event"`                // started, done, failed
	ID         string `json:"id,omitempty"`         // of the request; in started only
	Result     string `json:"result,omitempty"`     // in done only
	Files      int    `json:"files,omitempty"`      // in done only
	Bytes      int64  `json:"bytes,omitempty"`      // in done only
	Error      string `json:"error,omitempty"`      // in failed only, as the rest
	Repository int    `json:"repository,omitempty"` // which one of the request's, from 1
	Folder     string `json:"folder,omitempty"`
	Inner      string `json:"inner,omitempty"`
	InnerName  string `json:"inner_name,omitempty"` // of the repository of Inner, when it can be said
}

func write(w io.Writer, l Line) {
	l.V = 1
	e := json.NewEncoder(w) // one write, with the end of the line
	e.SetEscapeHTML(false)  // a name would be six times as long, and the line too long
	e.Encode(l)             // a struct of numbers and strings always marshals
}

const (
	maxLine = 2048 // bytes
	maxName = 150  // bytes of a folder's name: JSON writes at most two for one, and a line has three
)

// shown makes a name from a repository safe to print, and short.
func shown(name string) string {
	name = strings.Map(func(r rune) rune {
		if !unicode.IsPrint(r) || r == utf8.RuneError {
			return '?'
		}
		return r
	}, name)
	if len(name) > maxName {
		cut := maxName - len("…")
		for !utf8.RuneStart(name[cut]) {
			cut--
		}
		name = name[:cut] + "…"
	}
	return name
}

var word = regexp.MustCompile(`^[a-z][a-z0-9_]{0,39}$`)

// ParseLine reads one line of the job's output for the agent. Anything but a line that this job would write is refused:
// Git handles hostile data as the user of this job.
func ParseLine(text string) (Line, bool) {
	var l Line
	d := json.NewDecoder(strings.NewReader(text))
	d.DisallowUnknownFields()
	if len(text) > maxLine || d.Decode(&l) != nil {
		return Line{}, false
	}
	var again bytes.Buffer
	write(&again, l)
	good := again.String() == text+"\n" && l.Files >= 0 && l.Bytes >= 0 && l.Bytes <= canonicaljson.MaxInt && l.Repository >= 0 && l.Folder == shown(l.Folder) && l.Inner == shown(l.Inner) && l.InnerName == shown(l.InnerName)
	switch l.Event {
	case "started":
		good = good && requestID.MatchString(l.ID) && l == Line{V: 1, Event: l.Event, ID: l.ID}
	case "done":
		good = good && (l.Result == Fetched || l.Result == Ready || l.Result == AlreadyThere) && l == Line{V: 1, Event: l.Event, Result: l.Result, Files: l.Files, Bytes: l.Bytes}
	case "failed":
		good = good && word.MatchString(l.Error) && l == Line{V: 1, Event: l.Event, Error: l.Error, Repository: l.Repository, Folder: l.Folder, Inner: l.Inner, InnerName: l.InnerName}
	default:
		good = false
	}
	if !good {
		return Line{}, false
	}
	return l, true
}
