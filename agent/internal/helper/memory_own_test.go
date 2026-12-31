package helper

import (
	"context"
	"testing"
)

// An administrator may give a job less memory than its unit says. That limit stands: the helper never
// puts more in its place, and answers what systemd shows.
func TestJobMemoryLeavesALowerLimitOfTheAdministrators(t *testing.T) {
	const (
		own    = "/run/systemd/system.control/" + backupJob + ".d/50-MemoryMax.conf"
		theirs = "/etc/systemd/system/" + backupJob + ".d/override.conf"
		half   = "536870912"
	)
	for _, c := range []struct {
		name, dropIns, shown string
		asked, want          int
		changes              bool
	}{
		{"lower", theirs, half, 2048, 512, false},
		{"lower, beside SHISO's own file", own + " " + theirs, half, 2048, 512, false},
		{"less is asked than they allow", theirs, half, 256, 256, true},
		{"a drop-in about something else", theirs, "2147483648", 1024, 1024, true},
		{"a drop-in and no limit", theirs, "infinity", 2048, 2048, true},
		{"SHISO's own earlier value", own, half, 2048, 2048, true},
	} {
		sock, changed, _ := memoryHelper(t, idle+`DropInPaths=`+c.dropIns+`\nMemoryMax=`+c.shown+`\n`, backupJob)
		set, limit, err := Client{Socket: sock}.JobMemory(context.Background(), backupJob, c.asked)
		if err != nil || set != c.want || limit != 2048 || (changed() != "") != c.changes {
			t.Errorf("%s: set %d of %d, changed %q, %v", c.name, set, limit, changed(), err)
		}
	}
}
