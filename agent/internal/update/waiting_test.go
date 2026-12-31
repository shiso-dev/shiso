package update

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// The updater waits while a deploy is under way, says so once at each end, and then applies the release.
func TestTheUpdaterWaitsUntilTheDeployHasEnded(t *testing.T) {
	w := newWorld(t)
	w.stage(rel{})
	a := w.applier()
	_, closed := w.deployFolders(a)
	mark := filepath.Join(closed, "systemd:odoo.service")
	must(t, os.WriteFile(mark, nil, 0o644))
	tries := 0
	res, err := a.ApplyWhenFree(context.Background(), func(_ context.Context, d time.Duration) error {
		if d != waitBetween {
			t.Errorf("waits %s", d)
		}
		if tries++; tries == 3 {
			must(t, os.Remove(mark))
		}
		return nil
	})
	if err != nil || res.Outcome != OutcomeCommitted || tries != 3 {
		t.Fatalf("%+v after %d tries: %v\n%s", res, tries, err, w.logs)
	}
	for _, line := range []string{"waits for a deploy to end", "no deploy is under way any more"} {
		if n := strings.Count(w.logs.String(), line); n != 1 {
			t.Errorf("%q is logged %d times:\n%s", line, n, w.logs)
		}
	}
}
