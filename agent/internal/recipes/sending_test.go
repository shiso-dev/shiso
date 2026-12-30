package recipes

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
)

const aBackup = "20260101T000000Z-abcdefgh"

func marked(folder string) bool {
	_, err := os.Lstat(filepath.Join(folder, backup.SendingMark+aBackup))
	return err == nil
}

func TestAMarkStandsAroundATransfer(t *testing.T) {
	folder := t.TempDir()
	failed := errors.New("cut off")
	err := WhileSending(folder, aBackup, func() error {
		if !marked(folder) {
			t.Error("no mark while it is sent")
		}
		return failed
	})
	if !errors.Is(err, failed) || marked(folder) {
		t.Error(err, marked(folder))
	}
	for _, name := range []string{"", "../x", ".partial-abc"} {
		if err := WhileSending(folder, name, func() error { t.Error("sent", name); return nil }); err == nil {
			t.Error("taken for a backup:", name)
		}
	}
}

// A run that was cut off leaves its mark, which would keep the backup for ever.
func TestMarksThatWereLeftAreClearedOnlyWhenTheTransferJobIsAtRest(t *testing.T) {
	for state, stays := range map[string]bool{"inactive": false, "failed": false, "active": true, "activating": true, "": true} {
		h, folder := &unitHost{state: state}, t.TempDir()
		if err := os.WriteFile(filepath.Join(folder, backup.SendingMark+aBackup), nil, 0o600); err != nil {
			t.Fatal(err)
		}
		ClearSendingMarks(context.Background(), h, transferUnit, folder)
		if marked(folder) != stays {
			t.Errorf("state %q: the mark stays is %v", state, marked(folder))
		}
	}
}
