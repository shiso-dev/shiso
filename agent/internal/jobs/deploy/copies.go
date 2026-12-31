package deploy

// The two files of the database copy: copies.json says which databases have a copy, and update.json what the unit
// that makes, puts back and drops them is to do. Only root writes them.

import (
	"bytes"
	"encoding/json"
	"errors"
	"slices"
	"strconv"
	"strings"
)

const (
	CopiesFile    = "copies.json"
	CopyOrderFile = "update.json"
)

// The verbs of the unit.
const (
	CopyVerb    = "copy"
	LookVerb    = "look" // whether a copy could be made: nothing is changed
	PutBackVerb = "put_back"
	DropVerb    = "drop"
)

// The beginnings of the names of a copy, and of the changed database while it is exchanged.
const (
	copyPrefix = "shiso-copy-e"
	oldPrefix  = "shiso-old-e"
)

// CopyNames are those of one database of the order.
type CopyNames struct {
	Name string `json:"name"`
	Copy string `json:"copy"`
	Old  string `json:"old"`
}

// NamesFor are the names for the database at place i of the list. Short, so never over PostgreSQL's 63 bytes.
func NamesFor(environment int64, i int, name string) CopyNames {
	end := strconv.FormatInt(environment, 10) + "-" + strconv.Itoa(i)
	return CopyNames{name, copyPrefix + end, oldPrefix + end}
}

// believable: every name is that of its place, and no database is one of our own names.
func believable(environment int64, all []Copied) bool {
	seen := map[string]bool{}
	for i, d := range all {
		if d.CopyNames != NamesFor(environment, i, d.Name) || d.Name == "" || len(d.Name) > 63 || strings.ContainsRune(d.Name, 0) ||
			strings.HasPrefix(d.Name, copyPrefix) || strings.HasPrefix(d.Name, oldPrefix) || seen[d.Name] {
			return false
		}
		seen[d.Name] = true
	}
	return len(all) > 0
}

// Copied is one database that has, or may have, a copy.
type Copied struct {
	CopyNames
	// Back: root saw the database back after putting it back. "There, with no copy and no old one" without this mark
	// is a copy that was lost.
	Back bool `json:"back,omitempty"`
}

// Copies is copies.json: written before the first copy, removed after the last one is dropped.
type Copies struct {
	Version   int      `json:"version"`
	Order     string   `json:"order"`
	Databases []Copied `json:"databases"`
}

// Ask is what the unit is to do with the databases of the record, their marks included.
func (c Copies) Ask(verb string, minutes int) CopyOrder {
	return CopyOrder{Version: 1, Order: c.Order, Verb: verb, Databases: c.Databases, Modules: []string{}, Minutes: minutes}
}

// Holds says whether the record gives this name to a copy or an old database.
func (c Copies) Holds(name string) bool {
	return slices.ContainsFunc(c.Databases, func(d Copied) bool { return name == d.Copy || name == d.Old })
}

func (c Copies) Text() string {
	b, _ := json.Marshal(c) // strings, numbers and bools always marshal
	return string(b) + "\n"
}

var errNotOurs = errors.New("it does not have the form that this version of the agent writes")

// ParseCopies reads exactly what Text writes for this environment. Any fault and nothing of it is believed.
func ParseCopies(raw []byte, environment int64) (Copies, error) {
	var c Copies
	if json.Unmarshal(raw, &c) != nil || !bytes.Equal([]byte(c.Text()), raw) || c.Version != 1 || !believable(environment, c.Databases) {
		return Copies{}, errNotOurs
	}
	return c, nil
}

// CopyOrder is update.json.
type CopyOrder struct {
	Version   int      `json:"version"`
	Order     string   `json:"order"`
	Verb      string   `json:"verb"`
	Databases []Copied `json:"databases"`
	Modules   []string `json:"modules"`
	Minutes   int      `json:"minutes"` // for each database, and for each statement
}

// MaxMinutes is what a signed order may say at most.
const MaxMinutes = 1440

func (o CopyOrder) Text() string {
	b, _ := json.Marshal(o)
	return string(b) + "\n"
}

// parseCopyOrder reads an order of this environment. A database is looked at or copied only when the list has it; putting back
// and dropping go by what root's record holds, also when the list has changed since.
func parseCopyOrder(raw []byte, environment int64, list []string) (CopyOrder, error) {
	var o CopyOrder
	if json.Unmarshal(raw, &o) != nil || !bytes.Equal([]byte(o.Text()), raw) || o.Version != 1 || o.Minutes < 1 || o.Minutes > MaxMinutes ||
		!believable(environment, o.Databases) || !slices.Contains([]string{LookVerb, CopyVerb, PutBackVerb, DropVerb}, o.Verb) ||
		(o.Verb == LookVerb || o.Verb == CopyVerb) && slices.ContainsFunc(o.Databases, func(d Copied) bool { return !slices.Contains(list, d.Name) }) {
		return CopyOrder{}, errNotOurs
	}
	return o, nil
}

// WriteCopies replaces copies.json.
func (e *Environment) WriteCopies(c Copies) error {
	return written(e.writeRecord(CopiesFile, c.Text()))
}

// WriteCopyOrder replaces update.json.
func (e *Environment) WriteCopyOrder(o CopyOrder) error {
	return written(e.writeRecord(CopyOrderFile, o.Text()))
}

// RemoveCopyOrder takes update.json away, so that the unit has no verb to repeat.
func (e *Environment) RemoveCopyOrder() error {
	return written(errors.Join(e.Records.Remove(CopyOrderFile), synced(e.Records)))
}

// RemoveCopies takes copies.json away, for good.
func (e *Environment) RemoveCopies() error {
	return written(errors.Join(e.Records.Remove(CopiesFile), synced(e.Records)))
}
