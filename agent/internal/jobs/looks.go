package jobs

// What a run of a deploy looks at, beside what the check of the order says, before Odoo would be stopped. Everything
// here may refuse the run and nothing here changes anything.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// The words that end a run here.
const (
	wordNotBuilt  = "not_built"
	setUpAgain    = "set_up_again"
	folderMissing = "folder_missing"
	timeLimit     = "time_limit"
	jobRunning    = "job_running"
	backupMissing = "backup_missing"
	backupChanged = "backup_changed"
)

const (
	beforeStopLimit = 10 * time.Minute // of all looks together
	manifestMost    = 64 << 20
)

// lookBeforeStop is beforeOdoo with one end for all of it.
func (s server) lookBeforeStop(l List, e *deploy.Environment, order statement.Statement) (word, database string, err error) {
	begin := s.looks
	if begin == nil {
		begin = func(ctx context.Context) (context.Context, context.CancelFunc) {
			return context.WithTimeout(ctx, beforeStopLimit)
		}
	}
	ctx, stop := begin(context.Background())
	defer stop()
	word, database, err = s.beforeOdoo(ctx, l, e, order)
	// Whatever a look said that the end cut off is not to be believed.
	if ctx.Err() != nil {
		return timeLimit, "", fmt.Errorf("looking at the server took more than %d minutes: see what makes it slow, then deploy again", int(beforeStopLimit.Minutes()))
	}
	return word, database, err
}

// cancelAsked: the agent left the cancel file of this run, and Odoo is not closed yet.
func (s server) cancelAsked(l List, run deploy.Run) bool {
	id := os.Getenv("INVOCATION_ID")
	if run.Phase != deploy.RunAccepted || !backup.InvocationID.MatchString(id) {
		return false
	}
	_, err := os.Lstat(s.at(RequestFolder(l.unitName()+".service") + "/cancel-" + id))
	return !errors.Is(err, fs.ErrNotExist) // a look that fails is not "nobody asked"
}

// dropInAsNow is an error unless the drop-in that keeps a closed Odoo closed is there, and systemd has read it.
func (s server) dropInAsNow(ctx context.Context, l List) error {
	path := dropInPath(l.systemd())
	if text, err := s.readOwn(path); err != nil || string(text) != dropIn(l.systemd(), l.pythonPath(), true) {
		return errors.Join(fmt.Errorf("%s is not as this version of the agent writes it", path), err)
	}
	if unread, err := s.unread(ctx, l.systemd()); err != nil || unread {
		return errors.Join(fmt.Errorf("systemd has not read %s as it stands on the disk", path), err)
	}
	return s.conditionKept(ctx, l.systemd())
}

var emptyCondition = regexp.MustCompile(`(?m)^[ \t]*Condition\w*[ \t]*=[ \t\r]*$`)

// conditionKept is an error when a drop-in that systemd reads after ours, by its name, empties the conditions: any empty
// Condition line clears all of them, the one that keeps a closed Odoo closed too.
func (s server) conditionKept(ctx context.Context, unit string) error {
	units, err := s.units(ctx, unit)
	if err != nil {
		return err
	}
	for _, path := range strings.Fields(units[0].one("DropInPaths")) {
		if filepath.Base(path) <= filepath.Base(dropInPath(unit)) {
			continue
		}
		if text, _, err := s.readSmall(path, 0); err != nil || emptyCondition.Match(text) {
			return errors.Join(fmt.Errorf("%s empties the conditions of %s, or cannot be read: take its empty Condition line out", path, unit), err)
		}
	}
	return nil
}

var restoreDescription = regexp.MustCompile(`^SHISO restore test of (.*): environment ([0-9]+)$`)

// busy refuses while a job runs that opens a database of this environment or of this Odoo, also one named by hand:
// its connection would spoil a copy. A unit counts as ended only when systemd says so, and one that nobody can say
// whose it is counts as this Odoo's.
func (s server) busy(ctx context.Context, l List) (word string, err error) {
	lists, err := s.lists()
	if err != nil {
		return "cannot_judge", err
	}
	ofHere := map[string]func() bool{}
	always := func() bool { return true }
	ofHere[factsName(l.Environment)+".service"] = always
	for _, other := range lists {
		if other.systemd() == l.systemd() {
			ofHere[factsName(other.Environment)+".service"] = always
		}
	}
	// installed() takes a folder that cannot be listed for one without jobs.
	if _, err := os.ReadDir(s.at(unitDir)); err != nil {
		return "cannot_judge", fmt.Errorf("%s cannot be listed: %w", unitDir, err)
	}
	environment := strconv.FormatInt(l.Environment, 10)
	for _, j := range s.installed() {
		if name, ok := strings.CutPrefix(j.unit, "shiso-job-backup-"); ok {
			ofHere[j.unit+".service"] = func() bool {
				u, ok := s.backupUnitOf(name)
				return !ok || u.Service == l.systemd() || strings.HasPrefix(name, "e"+environment+"-d")
			}
		} else if strings.HasPrefix(j.unit, "shiso-job-restoretest-") {
			ofHere[j.unit+".service"] = func() bool {
				m := restoreDescription.FindStringSubmatch(j.description)
				return m == nil || m[1] == l.systemd() || m[2] == environment
			}
		}
	}
	for unit, here := range ofHere {
		state, err := s.activeState(ctx, unit)
		if err != nil {
			return "cannot_judge", fmt.Errorf("systemd does not say whether %s runs: %w", unit, err)
		}
		if state != "inactive" && state != "failed" && here() {
			return jobRunning, fmt.Errorf("%s runs: deploy again when it has ended", unit)
		}
	}
	return "", nil
}

// backupUnitOf is the unit of the backup job with this name, as `job allow backup` or a setup wrote it.
func (s server) backupUnitOf(name string) (backupUnit, bool) {
	text, err := s.readOwn(unitDir + "/shiso-job-backup-" + name + ".service")
	if err != nil {
		return backupUnit{}, false
	}
	return parseBackupUnit(name, string(text))
}

// backups looks for every backup that the order names in the folder of that database's own backup job: one of this
// environment, whose name the setup gave. database is the one that the word is about.
func (s server) backups(ctx context.Context, l List, d []statement.Backup) (word, database string, err error) {
	own := regexp.MustCompile(fmt.Sprintf(`^shiso-job-backup-(e%d-d[0-9]+)$`, l.Environment))
	for _, b := range d {
		word, err = backupMissing, errors.New("no backup job of this environment holds it")
		for _, j := range s.installed() {
			name := own.FindStringSubmatch(j.unit)
			if name == nil {
				continue
			}
			u, ok := s.backupUnitOf(name[1])
			if !ok || u.Service != l.systemd() || u.Database != b.Database {
				continue
			}
			if word, err = s.backup(ctx, u.Folder, b); word != backupMissing {
				break
			}
		}
		if word != "" {
			return word, b.Database, fmt.Errorf("the backup %s of the database %s: %w. Make a new backup, or set its backup up again, then deploy", b.ID, b.Database, err)
		}
	}
	return "", "", nil
}

// backup compares one backup in folder with what the order says of it. The job's user writes there, so no link is
// followed, and nothing is made of the manifest before its bytes are the signed ones.
func (s server) backup(ctx context.Context, folder string, b statement.Backup) (word string, err error) {
	raw, err := untilDone(ctx, func() ([]byte, error) {
		if s.parents(folder) != nil {
			return nil, errNotRootsWay
		}
		return readManifest(ctx, s.at(folder), b.ID)
	})
	switch {
	case errors.Is(err, errNotRootsWay):
		return backupMissing, err
	case err != nil: // what the system says can name folders
		return backupMissing, errors.New("there is no such backup, or its manifest cannot be read")
	}
	if sum := sha256.Sum256(raw); hex.EncodeToString(sum[:]) != b.ManifestSHA256 {
		return backupChanged, errors.New("its manifest is not the one that was approved")
	}
	var m struct {
		Complete bool `json:"complete"`
		Database struct {
			Name string `json:"name"`
		} `json:"database"`
	}
	if json.Unmarshal(raw, &m) != nil || m.Database.Name != b.Database || m.Complete == strings.HasSuffix(b.ID, ".not-complete") {
		return backupChanged, errors.New("its manifest is of another database, or says otherwise whether it is complete")
	}
	return "", nil
}

var (
	errNotPlain    = errors.New("a link, or not what it has to be")
	errNotRootsWay = errors.New("the way to its folder is not root's alone")
)

// readManifest reads <folder>/<id>/manifest.json without following a link.
func readManifest(ctx context.Context, folder, id string) ([]byte, error) {
	info, err := os.Lstat(folder)
	if err != nil || !info.IsDir() {
		return nil, errors.Join(errNotPlain, err)
	}
	top, err := os.OpenRoot(folder)
	if err != nil {
		return nil, err
	}
	defer top.Close()
	if info, err = top.Lstat(id); err != nil || !info.IsDir() {
		return nil, errors.Join(errNotPlain, err)
	}
	in, err := top.OpenRoot(id)
	if err != nil {
		return nil, err
	}
	defer in.Close()
	if now, err := in.Stat("."); err != nil || !os.SameFile(info, now) {
		return nil, errors.Join(errNotPlain, err)
	}
	return readWholeManifest(ctx, in)
}

func readWholeManifest(ctx context.Context, in *os.Root) ([]byte, error) {
	seen, err := in.Lstat("manifest.json")
	if err != nil || !plainManifest(seen) {
		return nil, errors.Join(errNotPlain, err)
	}
	f, err := in.OpenFile("manifest.json", os.O_RDONLY|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	if now, err := f.Stat(); err != nil || !os.SameFile(seen, now) || !plainManifest(now) {
		return nil, errors.Join(errNotPlain, err)
	}
	raw, err := io.ReadAll(io.LimitReader(releases.Until(ctx, f), manifestMost+1))
	if err == nil && len(raw) > manifestMost {
		err = errNotPlain
	}
	return raw, err
}

func plainManifest(info fs.FileInfo) bool {
	return info.Mode().IsRegular() && info.Size() <= manifestMost
}

// inTime is untilDone for a look that only says what is wrong.
func inTime(ctx context.Context, look func() error) error {
	_, err := untilDone(ctx, func() (struct{}, error) { return struct{}{}, look() })
	return err
}

// untilDone waits for a read no longer than ctx: a disk that does not answer is left behind for the end of this process.
func untilDone[T any](ctx context.Context, read func() (T, error)) (T, error) {
	type answer struct {
		value T
		err   error
	}
	done := make(chan answer, 1)
	go func() {
		value, err := read()
		done <- answer{value, err}
	}()
	select {
	case a := <-done:
		return a.value, a.err
	case <-ctx.Done():
		return *new(T), errNoAnswer
	}
}
