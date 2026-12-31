package jobs

import (
	"strings"
	"testing"
)

// A backup that was allowed by the typed command has another first line and is otherwise the unit that a setup
// writes. It goes on starting (nothing that runs it reads a comment), and it stays the service's own backup:
// were it a stranger, a look at this Odoo would report it as something else that runs as Odoo's user.
func TestABackupThatWasTypedIsStillOurOwn(t *testing.T) {
	_, rest, _ := strings.Cut(good().render(), "\n")
	typed := "# Made by \"shiso-agent job allow backup\". Run that command again to change it.\n" + rest
	if u, ok := parseBackupUnit(good().Name, typed); !ok || u != good() {
		t.Error("the typed unit is not taken as ours", u, ok)
	}
	if _, ok := parseBackupUnit(good().Name, "# Made by hand.\n"+rest); ok {
		t.Error("a unit that somebody else wrote is not ours")
	}
}
