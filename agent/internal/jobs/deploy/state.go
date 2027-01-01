// Package deploy is what the deploy job of one environment does on the disk: it takes a request, changes the link that
// says which release runs, repairs a change that was cut off, and writes its answer. Which environment that is, and
// what may be deployed there, is for its caller (package jobs) to read from files that only root can write.
package deploy

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"slices"
	"time"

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
	// The numbers of other orders that were accepted here, ascending. A number that lies far ahead of the clock is
	// left out of the comparison, and each of these still never counts again.
	Used    []int64 `json:"used,omitempty"`
	Version int     `json:"version"`
}

// remembered is how many of them stay, the highest ones. With that many, every lower number counts as used too.
const remembered = 64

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

// Floor is the number that an order has to be above: the highest one recorded here that is not further ahead of the
// clock than any order could be.
func (s State) Floor(now time.Time) (floor int64) {
	for _, number := range append([]int64{s.LastNumber}, s.Used...) {
		if number > floor && !statement.NumberAhead(number, now) {
			floor = number
		}
	}
	return floor
}

// Spent says whether an order with this number was accepted here.
func (s State) Spent(number int64) bool {
	return number == s.LastNumber || slices.Contains(s.Used, number) || len(s.Used) >= remembered && number < s.Used[0]
}

// remember is the state with a number among those of the other accepted orders.
func (s State) remember(number int64) State {
	if at, found := slices.BinarySearch(s.Used, number); number > 0 && !found {
		s.Used = slices.Insert(slices.Clone(s.Used), at, number)
		s.Used = s.Used[max(0, len(s.Used)-remembered):]
	}
	return s
}

// Keep is the state with a number that never counts again, also when it cannot become the last one.
func (s State) Keep(number int64) State {
	if s.Spent(number) {
		return s
	}
	return s.remember(number)
}

// Use is the state with the number of an order used up: whoever writes the number of an order comes here, under the lock
// of the records. Without a clock no number is left out.
func (s State) Use(number int64, now time.Time) (State, error) {
	if number <= s.Floor(now) || s.Spent(number) {
		return s, statement.ErrOldNumber
	}
	s = s.remember(s.LastNumber)
	s.LastNumber = number
	return s, nil
}

// listed: the other numbers are as remember keeps them.
func (s State) listed() bool {
	lowest := int64(1)
	for _, number := range s.Used {
		if number < lowest {
			return false
		}
		lowest = number + 1
	}
	return len(s.Used) <= remembered
}

// ParseState reads exactly what Text writes.
func ParseState(raw []byte) (State, error) {
	var s State
	if json.Unmarshal(raw, &s) != nil || !bytes.Equal([]byte(s.Text()), raw) || s.Version != 1 || s.LastNumber < 0 ||
		!s.listed() ||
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
