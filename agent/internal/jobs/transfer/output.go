package transfer

import (
	"bytes"
	"encoding/json"
	"io"
	"regexp"
	"slices"
)

// The words a run can fail with. SHISO has the text for each; what a storage or restic says never leaves this server.
const (
	badRequest       = "bad_request"
	otherEnvironment = "other_environment" // the request is for another one than the unit
	noSecrets        = "no_secrets"
	notFound         = "not_found"       // the storage's name
	addressRefused   = "address_refused" // it leads to this server or its network link
	privateAddress   = "private_address"
	unreachable      = "unreachable"
	redirect         = "redirect"
	answerTooLong    = "answer_too_long"
	storageSaid      = "storage" // with a code
	otherContent     = "other_content"
	notRemoved       = "not_removed"
	resticMissing    = "restic_missing"
	resticFailed     = "restic_failed"
	notAllowed       = "not_allowed_folder"
	folderUnsafe     = "folder_unsafe"
	cannotWrite      = "cannot_write"
	stopped          = "stopped"
	failed           = "failed"
	// Of a send.
	changed         = "changed"    // the backup on the server is not as it was captured
	storeGone       = "store_gone" // it had backups and is not there
	wrongKeyWord    = "wrong_key"
	storeLockedWord = "store_locked"
	uploadFailed    = "upload_failed"
	readBackFailed  = "read_back" // what the store gives back is not what was sent
	cancelled       = "cancelled" // somebody asked for it
)

var words = []string{badRequest, otherEnvironment, noSecrets, notFound, addressRefused, privateAddress, unreachable, redirect, answerTooLong,
	storageSaid, otherContent, notRemoved, resticMissing, resticFailed, notAllowed, folderUnsafe, cannotWrite, stopped, failed,
	changed, storeGone, wrongKeyWord, storeLockedWord, uploadFailed, readBackFailed, cancelled}

// codes are what the storage's own word for an error becomes. Another one is said as the status of its answer.
var codes = map[string]string{
	"AccessDenied": "login_refused", "InvalidAccessKeyId": "login_refused", "SignatureDoesNotMatch": "login_refused",
	"NoSuchBucket": "no_bucket", "QuotaExceeded": "full", "XMinioStorageFull": "full", "RequestTimeTooSkewed": "clock",
}

var (
	codeRe  = regexp.MustCompile(`^(login_refused|no_bucket|full|clock|http_[1-5][0-9]{2})$`)
	untilRe = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[0-9]{2}$`)
	idRe    = regexp.MustCompile(`^[0-9a-f]{32}$`)
)

type failure struct{ word, code string }

func (f *failure) Error() string { return f.word }

// Line is one line of the job's output, which the agent reads from the journal.
type Line struct {
	V        int    `json:"v"`
	Event    string `json:"event"` // started, tested, stored or failed
	ID       string `json:"id,omitempty"`
	Error    string `json:"error,omitempty"`
	Code     string `json:"code,omitempty"`
	Until    string `json:"until,omitempty"`    // the lock keeps the test file until this day
	Snapshot string `json:"snapshot,omitempty"` // of a stored backup
}

func (l Line) text() string {
	b, _ := json.Marshal(l) // numbers and strings always marshal
	return string(b)
}

// ParseLine reads a line of the job and nothing else: every value has its form.
func ParseLine(text string) (Line, bool) {
	var l Line
	d := json.NewDecoder(bytes.NewReader([]byte(text)))
	d.DisallowUnknownFields()
	if d.Decode(&l) != nil || d.Decode(new(any)) != io.EOF || l.V != 1 ||
		!slices.Contains([]string{"started", "tested", "stored", "failed"}, l.Event) ||
		(l.Event == "failed") != slices.Contains(words, l.Error) || l.Error != "" && l.Event != "failed" ||
		(l.Event == "started") != idRe.MatchString(l.ID) || l.ID != "" && l.Event != "started" ||
		l.Code != "" && !codeRe.MatchString(l.Code) || l.Until != "" && !untilRe.MatchString(l.Until) ||
		(l.Event == "stored") != checksumRe.MatchString(l.Snapshot) || l.Snapshot != "" && l.Event != "stored" {
		return Line{}, false
	}
	return l, true
}
