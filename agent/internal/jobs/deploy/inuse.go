package deploy

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"os"
	"slices"

	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// InUseFile lies beside the state.
const InUseFile = "inuse.json"

// InUse are the releases that stay, whatever an order says. When Odoo saves its settings it writes the real path of a
// release into odoo.conf and stays there, whatever "current" leads to.
type InUse struct {
	Version int      `json:"version"`
	Saved   []string `json:"saved"` // those that addons_path in odoo.conf lies in
	Back    *string  `json:"back"`  // the one to go back to; null: none
}

func (u InUse) Text() string {
	u.Saved = append([]string{}, u.Saved...)
	b, _ := json.Marshal(u) // strings and a number always marshal
	return string(b) + "\n"
}

// ParseInUse reads exactly what Text writes.
func ParseInUse(raw []byte) (InUse, error) {
	var u InUse
	if json.Unmarshal(raw, &u) != nil || !bytes.Equal([]byte(u.Text()), raw) || u.Version != 1 || len(u.Saved) > releases.Most ||
		slices.ContainsFunc(u.Saved, func(name string) bool { return !statement.ValidName(name) }) || u.Back != nil && !statement.ValidName(*u.Back) {
		return InUse{}, errors.New("it does not have the form that this version of the agent writes")
	}
	return u, nil
}

// maxRecord is more than any record here can hold.
const maxRecord = 1 << 16

// ReadRecord reads a file beside the state that only uid can write, and no link. It starts no goroutine: the place job
// calls it where none may be started.
func ReadRecord(records *os.Root, name string, uid int) ([]byte, error) {
	info, err := records.Lstat(name)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Size() > maxRecord {
		return nil, errors.New(name + " is not a record")
	}
	f, err := releases.Open(records, name, info, uid)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return io.ReadAll(io.LimitReader(f, maxRecord))
}

// WriteInUse replaces the record.
func (e *Environment) WriteInUse(text string) error { return written(e.writeRecord(InUseFile, text)) }
