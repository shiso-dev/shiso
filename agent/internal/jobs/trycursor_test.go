package jobs

import (
	"context"
	"slices"
	"strings"
	"testing"
)

// journalctl of systemd 252 and 255, asked for what follows a cursor with a filter, leaves out the first entry that
// matches: the job's own first line when the cursor is another unit's entry and only the job's lines match.
func TestTheTrialKeepsTheFirstLineAfterTheCursor(t *testing.T) {
	w := allowedWorld(t)
	plain := w.s.run
	w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		switch {
		case name == "journalctl" && strings.HasPrefix(args[0], "--lines"):
			return "a message\n-- cursor: s=1;i=2\n", nil
		case name == "journalctl" && args[0] != "--sync":
			entries := []string{`{"v":1,"event":"started"}`, `{"v":1,"event":"part","n":1,"key":"result","value":"passed"}`, `{"v":1,"event":"done","parts":1}`}
			if slices.Contains(args, "--unit="+tryUnit41) { // which has what systemd says of the unit too
				entries = append([]string{"Starting " + tryUnit41 + "..."}, entries...)
			}
			return strings.Join(entries[1:], "\n"), nil
		case name == "systemctl" && args[0] == "start":
			return "", nil
		}
		return plain(ctx, uid, name, args...)
	}
	if got := w.s.trial(context.Background(), w.list()); got != "passed" {
		t.Errorf("%q, want passed", got)
	}
}
