// Package update is the agent's self-update (decision 0033). It is split across a privilege
// boundary on purpose:
//
//   - the unprivileged agent only checks for a release and stages it (Stager): it verifies the
//     signature and the files and leaves them, with a request file written last, in a directory
//     it owns;
//   - a root oneshot (Applier, `shiso-agent apply-update`) trusts none of that. It copies the
//     staged files into a directory only root can write, verifies them again with the key
//     compiled into the binary that is installed now, and only then stops the agent, snapshots
//     the journal, swaps agent and helper, starts them and waits for the new agent to say it is
//     healthy. Anything else rolls back from the local .prev copies and the journal snapshot.
//
// Everything the root side reads from the agent's state directory is treated as hostile: it is
// reached only through os.Root, opened without following links, and size-limited.
package update

import (
	"encoding/json"
	"os"
	"path/filepath"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/parts"
)

// Layout is where everything lives. DefaultLayout is the installed system.
type Layout struct {
	StateDir            string // the agent's, owned by the agent user: journal.db and update/
	RootDir             string // root only: the verified copy, the snapshot, the update state
	AgentBin, HelperBin string
	Tool                string // restic, which comes after the agent (tool.go); empty: none is handled
	Units               string // where systemd's units are: a transfer unit says that backups are set up
	Deploys, Closed     string // the records of the deploys, and the marks that keep a service from starting
}

func DefaultLayout(stateDir string) Layout {
	return Layout{
		StateDir:  stateDir,
		RootDir:   "/var/lib/shiso-agent-update",
		AgentBin:  "/usr/local/bin/shiso-agent",
		HelperBin: "/usr/local/bin/shiso-agent-helper",
		Tool:      parts.Restic,
		Units:     "/etc/systemd/system",
		Deploys:   "/var/lib/shiso-deploy",
		Closed:    helper.ClosedDir,
	}
}

// Paths below the state directory, relative to it (they are used with os.Root).
const (
	JournalName    = "journal.db"
	updateDir      = "update"
	stagedDir      = "update/staged"
	requestName    = "update/staged/request.json"
	probationName  = "update/probation.json"
	healthName     = "update/health.json"
	lastUpdateName = "update/last-update.json"
)

// Request is what the agent writes last, to wake the updater. It is a trigger only: the updater
// reads the version from the verified manifest, never from here.
type Request struct {
	Version  string    `json:"version"`
	StagedAt time.Time `json:"staged_at"`
}

// Probation is written by the updater before it starts the new agent and removed when it commits
// or rolls back. A new agent that finds its own version in it heartbeats but does not poll for
// tasks, and answers with a health file carrying the token.
type Probation struct {
	Version string `json:"version"`
	Token   string `json:"token"`
}

// Last is the outcome of the latest update attempt, for operators and for the agent, which does
// not stage a release that was rolled back.
type Last struct {
	Outcome string    `json:"outcome"` // committed | rolled_back | refused | error
	Version string    `json:"version"` // the release this was about
	From    string    `json:"from"`
	Reason  string    `json:"reason,omitempty"`
	Detail  string    `json:"detail,omitempty"`
	At      time.Time `json:"at"`
}

// readJSON is for files the agent reads from its own directory (plain os calls: it cannot gain
// anything by pointing them elsewhere).
func (l Layout) readJSON(name string, v any) bool {
	raw, err := os.ReadFile(filepath.Join(l.StateDir, name))
	return err == nil && len(raw) < 4096 && json.Unmarshal(raw, v) == nil
}

// ProbationFor reports whether the agent running as `version` is in probation.
func (l Layout) ProbationFor(version string) (Probation, bool) {
	var p Probation
	if l.readJSON(probationName, &p) && p.Version == version && p.Token != "" {
		return p, true
	}
	return Probation{}, false
}

// WriteHealth tells the updater this agent made a successful signed heartbeat. Only a process in
// probation writes it.
func (l Layout) WriteHealth(p Probation) error {
	raw, _ := json.Marshal(p)
	path := filepath.Join(l.StateDir, healthName)
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, raw, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// LastUpdate is the latest recorded outcome, if any.
func (l Layout) LastUpdate() (Last, bool) {
	var last Last
	ok := l.readJSON(lastUpdateName, &last)
	return last, ok
}
