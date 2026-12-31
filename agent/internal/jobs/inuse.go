package jobs

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path"
	"slices"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/discover"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// inUseNow is the record of the releases in use as odoo.conf says now, with the way back of the one that is there.
// known is false when one of the two cannot be read in time, or what odoo.conf says is not certain: then the record
// stays.
func (s server) inUseNow(l List) (text string, known bool) {
	text, err := within(readLimit, func() (string, error) { return s.readInUse(l) })
	return text, err == nil
}

var errNotCertain = errors.New("odoo.conf does not say for certain which releases are in use")

func (s server) readInUse(l List) (string, error) {
	conf, err := s.readConf(l.Conf)
	if err == nil {
		err = discover.CheckOptions(conf)
	}
	if err != nil {
		return "", err
	}
	var used deploy.InUse
	switch raw, err := s.readOwn(l.stateFolder() + "/" + deploy.InUseFile); {
	case errors.Is(err, fs.ErrNotExist):
	case err != nil:
		return "", err
	default:
		old, err := deploy.ParseInUse(raw)
		if err != nil {
			return "", err
		}
		used.Back = old.Back
	}
	used.Version, used.Saved = 1, nil
	for _, folder := range strings.Split(discover.ParseOptions(conf)["addons_path"], ",") {
		if strings.ContainsAny(folder, "$~*?[") { // only Odoo can say what it fills in there
			return "", errNotCertain
		}
		below, ours := strings.CutPrefix(path.Clean(strings.TrimSpace(folder)), l.releases()+"/")
		name, _, _ := strings.Cut(below, "/")
		if !ours || !statement.ValidName(name) {
			continue
		}
		if info, err := os.Lstat(s.at(l.releases() + "/" + name)); err == nil && info.IsDir() {
			used.Saved = append(used.Saved, name)
		}
	}
	slices.Sort(used.Saved)
	used.Saved = slices.Compact(used.Saved)
	return used.Text(), nil
}

// saveInUse writes that record when it says something else than the one that is there. The lock is held. A record that
// is there and cannot be read is left as it is, for a person to look at.
func (s server) saveInUse(l List, e *deploy.Environment) error {
	old, err := deploy.ReadRecord(e.Records, deploy.InUseFile, e.UID)
	if err == nil {
		_, err = deploy.ParseInUse(old)
	}
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("%s/%s cannot be read: %w", l.stateFolder(), deploy.InUseFile, err)
	}
	text, known := s.inUseNow(l)
	if !known || string(old) == text {
		return nil
	}
	return e.WriteInUse(text)
}

// recordWord is SHISO's word for a record that is not written or not read.
func recordWord(err error) string {
	if errors.Is(err, deploy.ErrDiskFull) {
		return deploy.ErrDiskFull.Code
	}
	return "bad_state"
}
