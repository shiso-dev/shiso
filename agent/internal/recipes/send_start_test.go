package recipes

import (
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/transfer"
)

func sendRequestOf(r transfer.Request) transfer.Request {
	r.Send = &transfer.Send{Backup: aBackup}
	return r
}

func password(context.Context) (map[string]string, error) {
	return map[string]string{"STORE_PASSWORD": "planted"}, nil
}

// A send to a folder has one secret. The mark stays while the job may run and goes when the start certainly failed.
func TestASendMarksTheBackupAndTheMarkGoesOnlyWhenNothingStarted(t *testing.T) {
	for name, c := range map[string]struct {
		state string
		stays bool
	}{"refused": {"activating", false}, "started": {"inactive", true}} {
		h, folder, r := transferRig(t, "")
		marks := t.TempDir()
		h.state = c.state
		r = sendRequestOf(r)
		h.onStart = func(u *unitHost) {
			u.state = "active"
			u.say(transferUnit, runA, `{"v":1,"event":"started","id":"`+r.ID+`"}`)
		}
		// nobody takes the password here, so a start that is followed ends by its context
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		defer cancel()
		SendBackup(ctx, h, transferUnit, folder, marks, r, password, 500*time.Millisecond, time.Millisecond)
		if marked(marks) != c.stays {
			t.Error(name, "the mark stays is", marked(marks))
		}
	}
}

// Another run's mark is not this call's to take away.
func TestARefusedSendLeavesTheMarkOfAnotherRun(t *testing.T) {
	h, folder, r := transferRig(t, "")
	marks := t.TempDir()
	if _, err := markSending(marks, aBackup); err != nil {
		t.Fatal(err)
	}
	h.state = "active"
	out, err := SendBackup(context.Background(), h, transferUnit, folder, marks, sendRequestOf(r), password, time.Second, time.Millisecond)
	if err == nil || out["error"] != "busy" || !marked(marks) {
		t.Fatal(out, err, marked(marks))
	}
}

func TestCancellingATransferNamesTheRun(t *testing.T) {
	h, folder, _ := transferRig(t, "")
	out, err := CancelTransfer(context.Background(), h, transferUnit, runA, folder)
	if _, statErr := os.Stat(filepath.Join(folder, "cancel-"+runA)); err != nil || out["result"] != "asked" || statErr != nil {
		t.Fatal(out, err, statErr)
	}
	h.user = "odoo"
	if _, err := CancelTransfer(context.Background(), h, transferUnit, runA, folder); err == nil {
		t.Fatal("another user's job was asked")
	}
}
