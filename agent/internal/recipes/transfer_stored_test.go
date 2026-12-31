package recipes

import (
	"context"
	"strings"
	"testing"
	"time"
)

func TestAStoredBackupIsSaidWithItsSnapshot(t *testing.T) {
	h, _, _ := transferRig(t, "")
	snapshot := strings.Repeat("a", 64)
	h.say(transferUnit, runA, `{"v":1,"event":"stored","snapshot":"`+snapshot+`"}`)
	out, err := TransferStatus(context.Background(), h, transferUnit, runA, "", time.Millisecond)
	if err != nil || out["state"] != "done" || out["snapshot"] != snapshot {
		t.Fatal(out, err)
	}
}
