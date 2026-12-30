package backup

import (
	"path/filepath"
	"slices"
	"testing"
)

// The transfer's user can write nothing in a backup: the mark stands in the job's request folder.
func TestTheSendingMarkStandsInTheRequestFolder(t *testing.T) {
	j := foldersOf(t, first, second)
	write(t, filepath.Join(j.Request, SendingMark+first), "")
	write(t, filepath.Join(j.Request, "remove-"+first), "")
	if err := j.clear(); err != nil || j.removed != 0 || !slices.Equal(left(t, j), []string{first, second}) {
		t.Errorf("%v %d %v", err, j.removed, left(t, j))
	}
	if got := j.unsent(); got != second {
		t.Errorf("waiting: %q", got)
	}
}

func TestAMarkInsideABackupCountsForNothing(t *testing.T) {
	j := foldersOf(t, first)
	write(t, filepath.Join(j.Folder, first, "being-sent"), "")
	write(t, filepath.Join(j.Request, "remove-"+first), "")
	if err := j.clear(); err != nil || j.removed != 1 {
		t.Errorf("%v %d", err, j.removed)
	}
}
