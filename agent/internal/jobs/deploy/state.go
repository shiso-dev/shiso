// Package deploy is what the deploy job of one environment does on the disk: it takes a request, changes the link that
// says which release runs, repairs a change that was cut off, and writes its answer. Which environment that is, and
// what may be deployed there, is for its caller (package jobs) to read from files that only root can write.
package deploy

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// StateFile lies in the environment's folder below /var/lib/shiso-deploy.
const StateFile = "state.json"

// State is what changes with every run. Every field is always written, "none yet" too: a missing one is a fault,
// and never the same as "none".
type State struct {
	Change     *Change          `json:"change"`      // a change of the link, or of it and odoo.conf, that is not finished; null: none
	Current    *releases.Record `json:"current"`     // the release that runs, and the one to go back to while Change is there; null: none yet
	LastNumber int64            `json:"last_number"` // of the last order that was accepted; 0: none yet
	Version    int              `json:"version"`
}

// Change is written before the link moves and taken away when all of it is done, so that a start after a power cut
// knows what to put back.
type Change struct {
	New   releases.Record `json:"new"`
	Phase string          `json:"phase"`
}

const (
	phaseLink = "link"
	phaseConf = "link_and_conf" // what stood in odoo.conf is kept beside the state
)

// NoState is that of an environment nothing was deployed to yet.
func NoState() State { return State{Version: 1} }

func (s State) Text() string {
	b, _ := json.Marshal(s) // strings, numbers and lists of them always marshal
	return string(b) + "\n"
}

// Use is the state with the number of an order used up. It only rises: whoever writes the number of an order comes here,
// under the lock of the records.
func (s State) Use(number int64) (State, error) {
	if number <= s.LastNumber {
		return s, statement.ErrOldNumber
	}
	s.LastNumber = number
	return s, nil
}

// ParseState reads exactly what Text writes.
func ParseState(raw []byte) (State, error) {
	var s State
	if json.Unmarshal(raw, &s) != nil || !bytes.Equal([]byte(s.Text()), raw) || s.Version != 1 || s.LastNumber < 0 ||
		s.Current != nil && !s.Current.Valid() || s.Change != nil && (!s.Change.New.Valid() || s.Change.Phase != phaseLink && s.Change.Phase != phaseConf) {
		return State{}, errors.New("it does not have the form that this version of the agent writes")
	}
	return s, nil
}

var (
	ErrDiskFull    = &release.Refusal{Code: "disk_full", Msg: "the disk is full"}
	ErrCannotWrite = &release.Refusal{Code: "cannot_write", Msg: "the change cannot be written"}
)

func written(err error) error {
	switch {
	case err == nil:
		return nil
	case errors.Is(err, unix.ENOSPC) || errors.Is(err, unix.EDQUOT):
		return errors.Join(ErrDiskFull, err)
	}
	return errors.Join(ErrCannotWrite, err)
}

// synced makes a rename or a removal in a folder outlast a power cut.
func synced(dir *os.Root) error {
	f, err := dir.Open(".")
	if err != nil {
		return err
	}
	return errors.Join(f.Sync(), f.Close())
}

func (e *Environment) writeState(text string) error { return e.writeRecord(StateFile, text) }

const halfEnd = ".new"

// writeRecord replaces a file beside the state in one step. Only root enters the folder, so the name in between can be a
// fixed one, and what a power cut leaves there is written over.
func (e *Environment) writeRecord(name, text string) error {
	half := name + halfEnd
	f, err := e.Records.OpenFile(half, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	_, err = f.WriteString(text)
	if err := errors.Join(err, f.Sync(), f.Close()); err != nil {
		return errors.Join(err, e.Records.Remove(half))
	}
	e.at()
	if err := e.Records.Rename(half, name); err != nil {
		return err
	}
	e.at()
	return synced(e.Records)
}
