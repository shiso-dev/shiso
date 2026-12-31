package jobs

import (
	"os"
	"strings"
	"testing"
)

func TestNoUnitIsWrittenForARecordThatCannotBeRead(t *testing.T) {
	w := allowed(t)
	w.write(run41, "{")
	os.Chmod(w.s.at(run41), 0o600)
	os.Remove(w.s.at(unit41))
	before := w.tree()
	for command, try := range map[string]func() (string, error){
		"allow":  func() (string, error) { return w.allow("yes", argsOf()) },
		"remove": func() (string, error) { return w.remove("yes") },
	} {
		if _, err := try(); err == nil || !strings.Contains(err.Error(), "cannot be read ("+run41+")") {
			t.Errorf("%s: %v", command, err)
		}
		if w.tree() != before {
			t.Fatal(command, "changed something")
		}
	}
}
