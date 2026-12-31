package jobs

// A tick that another environment has is refused, also when no line would be added.

import (
	"strings"
	"testing"
)

func TestATickOfAnotherEnvironmentIsNotNothingToDo(t *testing.T) {
	w := readyWorld(t)
	w.byHand(controlList)
	w.write(linesPath, string(recordText([]tickLine{{40, odoo, controlList}})))
	if got := result(w.looks(ticked(true, false))); !strings.HasPrefix(got, "refused") || !strings.Contains(got, "environment 40") {
		t.Error(got)
	}
}
