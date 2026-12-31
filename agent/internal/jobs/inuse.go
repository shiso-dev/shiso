package jobs

import (
	"os"
	"path"
	"slices"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/discover"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// inUseNow is the record of the releases in use as odoo.conf says now, with the way back of the one that is there.
// known is false when odoo.conf cannot be read, or what it says is not certain: then the old record stays.
func (s server) inUseNow(l List) (text string, known bool) {
	conf, err := s.readConf(l.Conf)
	if err != nil || discover.CheckOptions(conf) != nil {
		return "", false
	}
	var used deploy.InUse
	if raw, err := s.readOwn(l.stateFolder() + "/" + deploy.InUseFile); err == nil {
		old, err := deploy.ParseInUse(raw)
		if err == nil {
			used.Back = old.Back
		}
	}
	used.Version, used.Saved = 1, nil
	for _, folder := range strings.Split(discover.ParseOptions(conf)["addons_path"], ",") {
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
	return used.Text(), true
}

// saveInUse writes that record when it says something else than the one that is there. The lock is held.
func (s server) saveInUse(l List, e *deploy.Environment) error {
	text, known := s.inUseNow(l)
	if !known {
		return nil
	}
	old, err := deploy.ReadRecord(e.Records, deploy.InUseFile, e.UID)
	if err == nil && string(old) == text {
		return nil
	}
	return e.WriteInUse(text)
}
