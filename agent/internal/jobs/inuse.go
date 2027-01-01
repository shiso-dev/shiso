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

// errCannotFollow: an add-ons folder is written so that only Odoo can say which it is.
var errCannotFollow = errors.New("write its full path there, without $, ~ or a pattern, and set up this environment again in SHISO")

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
	for i, folder := range strings.Split(discover.ParseOptions(conf)["addons_path"], ",") {
		if strings.ContainsAny(folder, "$~*?[") {
			// By its place, never by its value: it can be anything of the file.
			return "", fmt.Errorf("only Odoo can say what add-ons folder %d in %s is: %w", i+1, l.Conf, errCannotFollow)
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
	return s.writeInUse(l, e, "")
}

// saveBack writes into that record that the release which runs now is the one to go back to.
func (s server) saveBack(l List, e *deploy.Environment) error {
	if e.State.Current == nil {
		return nil
	}
	return s.writeInUse(l, e, e.State.Current.Name)
}

// writeInUse is saveInUse; back, when there is one, is written also when odoo.conf cannot say which releases it names.
func (s server) writeInUse(l List, e *deploy.Environment, back string) error {
	old, err := deploy.ReadRecord(e.Records, deploy.InUseFile, e.UID)
	var used deploy.InUse
	if err == nil {
		used, err = deploy.ParseInUse(old)
	}
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("%s/%s cannot be read: %w", l.stateFolder(), deploy.InUseFile, err)
	}
	text, known := s.inUseNow(l)
	if back != "" {
		if known {
			if used, err = deploy.ParseInUse([]byte(text)); err != nil {
				return err
			}
		}
		used.Version, used.Back = 1, &back
		text, known = used.Text(), true
	}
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
