package deploy

// STUB, to be replaced: the record of the last run of a deploy, beside the state. Only its form is here, so that the
// tests can write one. Nothing reads it yet.

import "encoding/json"

// RunFile lies beside the state.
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
}

func (r Run) Text() string {
	b, _ := json.Marshal(r) // strings, a number and a bool always marshal
	return string(b) + "\n"
}
