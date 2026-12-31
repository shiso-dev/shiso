package jobs

// A removal that breaks off is repeated to its end, and leaves no tick behind.

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/statement"
)

func TestARemovalThatBreaksOffIsRepeatedToItsEnd(t *testing.T) {
	for part, c := range map[string]struct {
		world        func(*testing.T) *world
		allow, remve statement.Setup
		unit         string
	}{
		"backup":       {backupWorld, backupOf("prod"), noBackup(), backupE41},
		"restore test": {restoreWorld, restoreOf(codeFolder), noRestore(), restoreE41},
	} {
		for nth := 1; nth <= 4; nth++ {
			t.Run(fmt.Sprintf("%s, reload %d fails", part, nth), func(t *testing.T) {
				w := c.world(t)
				allow := c.allow
				allow.Control, allow.Logs = true, true
				if r := w.setsUp(allow); result(r) != "done" {
					t.Fatal(result(r))
				}
				run, reloads := w.s.run, 0
				w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
					if name == "systemctl" && args[0] == "daemon-reload" {
						if reloads++; reloads == nth {
							return "", errors.New("no answer")
						}
					}
					return run(ctx, uid, name, args...)
				}
				w.nextNumber()
				w.setsUp(c.remve)
				w.s.run = run
				if _, err := os.Lstat(w.s.at(c.unit)); err == nil {
					w.nextNumber()
					if r := w.setsUp(c.remve); result(r) != "done" {
						t.Fatal("repeated:", result(r))
					}
				}
				if _, err := os.Lstat(w.s.at(c.unit)); err == nil {
					t.Error("the unit is still there")
				}
				if control, logs := w.mayBe(odoo); control || logs {
					t.Error("ticks stayed:", control, logs)
				}
			})
		}
	}
}

func TestABackupKeepsItsUnitWhileItsRequestFolderStays(t *testing.T) {
	w := backupWorld(t)
	if r := w.setsUp(backupOf("prod")); result(r) != "done" {
		t.Fatal(result(r))
	}
	if err := os.RemoveAll(w.s.at(requestDir)); err != nil {
		t.Fatal(err)
	}
	w.write(requestDir, "no folder")
	u := backupUnit{Name: "e41-d7", Service: odoo, Database: "prod"}
	err := w.s.removeBackup(t.Context(), u, strings.NewReader("yes\n"), io.Discard)
	if _, gone := os.Lstat(w.s.at(backupE41)); err == nil || gone != nil {
		t.Error("removed:", err, gone)
	}
}
