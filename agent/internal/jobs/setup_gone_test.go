package jobs

import (
	"io"
	"strings"
	"testing"
	"time"
)

// A job that is gone, by the typed command or after an answer that was lost, can still be taken away from SHISO: there
// is nothing left to do but the ticks.
func TestARemovalOfABackupThatIsGoneHasNothingToDo(t *testing.T) {
	for name, ticks := range map[string]bool{"no tick": false, "ticks left": true} {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			o := backupOf("prod")
			o.Control, o.Logs = ticks, ticks
			if r := w.setsUp(o); result(r) != "done" {
				t.Fatal(result(r))
			}
			w.nextNumber()
			if err := w.s.removeBackup(t.Context(), backupUnit{Name: "e41-d7"}, strings.NewReader("yes\n"), io.Discard); err != nil {
				t.Fatal(err)
			}
			after := w.s.now().Add(10*time.Minute + time.Millisecond) // a set-up waits this long after a typed removal
			w.s.now = func() time.Time { return after }
			if !ticks { // SHISO forgets the set-up with this answer
				if r := w.looks(noBackup()); result(r) != "nothing" {
					t.Fatal(result(r), r["reason"])
				}
			} else if r := w.setsUp(noBackup()); result(r) != "done" { // it looks first
				t.Fatal(result(r), r["reason"])
			}
			if control, logs := w.mayBe(odoo); control || logs {
				t.Error("the ticks stayed")
			}
		})
	}
}

func TestARemovalOfARestoreTestThatIsGoneHasNothingToDo(t *testing.T) {
	w := restoreWorld(t)
	if r := w.looks(noRestore()); result(r) != "nothing" {
		t.Fatal(result(r), r["reason"])
	}
}
