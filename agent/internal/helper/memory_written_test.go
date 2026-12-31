package helper

import (
	"context"
	"os"
	"path/filepath"
	"testing"
)

// A limit that SHISO's own file holds is SHISO's own, whatever else was added to the unit.
func TestJobMemoryKnowsTheValueItWroteItself(t *testing.T) {
	const (
		own    = "/run/systemd/system.control/" + backupJob + ".d/50-MemoryMax.conf"
		theirs = "/etc/systemd/system/" + backupJob + ".d/override.conf"
	)
	for _, c := range []struct {
		name, written string
		want          int
	}{
		{"the value shown", "[Service]\nMemoryMax=268435456\n", 2048},
		{"another value", "[Service]\nMemoryMax=1073741824\n", 256},
		{"a longer number", "[Service]\nMemoryMax=2684354560\n", 256},
	} {
		root := t.TempDir()
		if err := os.MkdirAll(filepath.Join(root, filepath.Dir(own)), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(root, own), []byte(c.written), 0o600); err != nil {
			t.Fatal(err)
		}
		shown := idle + `DropInPaths=` + own + " " + theirs + `\nMemoryMax=268435456\n`
		ctl := serviceCtl{allowUnits: []string{backupJob}, root: root, systemctl: fakeSystemctl(t,
			`if [ "$3" = show ]; then printf '`+shown+`' `+backupJob+` `+backupJob+`; fi`)}
		resp := ctl.memory(context.Background(), Request{Type: TypeJobMemory, Unit: backupJob, Limit: 2048})
		if !resp.OK || resp.MemoryMB != c.want {
			t.Errorf("%s: %+v", c.name, resp)
		}
	}
}
