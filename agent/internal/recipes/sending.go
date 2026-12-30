package recipes

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"regexp"

	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
)

// The mark of a backup that is being sent is the agent's: it stands in the backup job's request folder, and the backup
// job removes no backup that has one.

var environmentOfBackup = regexp.MustCompile(`^shiso-job-backup-e([1-9][0-9]{0,17})-d[1-9][0-9]*\.service$`)

// WhileSending marks the finished backup of that name for as long as send runs.
func WhileSending(folder, name string, send func() error) (err error) {
	if !backup.IsFinished(name) {
		return errors.New("this is not the name of a backup")
	}
	mark := filepath.Join(folder, backup.SendingMark+name)
	if err := os.WriteFile(mark, nil, 0o640); err != nil {
		return err
	}
	defer func() { err = errors.Join(err, os.Remove(mark)) }()
	return send()
}

// ClearSendingMarks removes the marks in folder when the transfer job is at rest: then no run sends anything, and a
// mark is one that a run left that was cut off. When nobody can say, they stay.
func ClearSendingMarks(ctx context.Context, h JobHost, transferUnit, folder string) error {
	marks, _ := filepath.Glob(filepath.Join(folder, backup.SendingMark+"*"))
	if len(marks) == 0 {
		return nil
	}
	p, err := properties(ctx, h, transferUnit)
	if err != nil || running(p) {
		return nil
	}
	var all []error
	for _, m := range marks {
		all = append(all, os.Remove(m))
	}
	return errors.Join(all...)
}
