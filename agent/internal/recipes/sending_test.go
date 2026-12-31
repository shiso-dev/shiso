package recipes

import (
	"context"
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
