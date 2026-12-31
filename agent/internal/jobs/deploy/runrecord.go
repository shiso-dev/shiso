package deploy

import (
	"bytes"
	"encoding/json"
	"errors"
	"io/fs"
)

// RunFile lies beside the state: the record of the last run of a deploy. No file: there was none.
const RunFile = "run.json"

// The phases of a run.
const (
	RunAccepted  = "accepted"
	RunClosed    = "closed"
	RunOpened    = "opened"
	RunGoingBack = "going_back"
	RunDone      = "done"
)

type Run struct {
	Version    int    `json:"version"`
	Order      string `json:"order"` // SHA-256 of the statement's bytes
	Operation  string `json:"operation"`
	Phase      string `json:"phase"`
	AcceptedAt string `json:"accepted_at"`
	ClosedAt   string `json:"closed_at"`
	OpenedAt   string `json:"opened_at"`
	Outcome    string `json:"outcome"`
	Reason     string `json:"reason"`
	WasRunning bool   `json:"was_running"`
	// What came later has omitempty: a record of the agent before stays one that is written byte for byte.
	Database string `json:"database,omitempty"` // that a refusal is about
	Number   int64  `json:"number,omitempty"`   // of the order; it counts even when the state never got it
	// Of a run that closes Odoo.
	Step       string `json:"step,omitempty"`        // the step that has begun
	FailedStep string `json:"failed_step,omitempty"` // the step that failed
	UpdatingAt string `json:"updating_at,omitempty"` // before the first update: from then on the database has to be put back
	EndedAt    string `json:"ended_at,omitempty"`
	Direction  string `json:"direction,omitempty"`
	Site       string `json:"site,omitempty"` // "answers" or "silent"
}

// ReadRun is the record of the last run; found is false when there was none.
func (e *Environment) ReadRun() (r Run, found bool, err error) {
	raw, err := ReadRecord(e.Records, RunFile, e.UID)
	if errors.Is(err, fs.ErrNotExist) {
		return r, false, nil
	}
	if err == nil {
		r, err = ParseRun(raw)
	}
	return r, true, err
}

// WriteRun replaces the record.
func (e *Environment) WriteRun(r Run) error { return written(e.writeRecord(RunFile, r.Text())) }

func (r Run) Text() string {
	b, _ := json.Marshal(r) // strings, a number and a bool always marshal
	return string(b) + "\n"
}

// ParseRun reads exactly what Text writes. A phase that is not known is one that is not done.
func ParseRun(raw []byte) (Run, error) {
	var r Run
	if json.Unmarshal(raw, &r) != nil || !bytes.Equal([]byte(r.Text()), raw) || r.Version != 1 {
		return Run{}, errors.New("it does not have the form that this version of the agent writes")
	}
	return r, nil
}
