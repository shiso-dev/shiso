package parts

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

var ours = regexp.MustCompile(`/(?:etc|var/lib|run|opt|usr/local/bin)/[A-Za-z0-9/._-]*shiso[A-Za-z0-9/._-]*`)

// Every path of SHISO's that the installer or the agent names belongs to a part, so that nothing can be
// forgotten when an agent is taken off a server.
func TestTheListIsComplete(t *testing.T) {
	files := []string{"../../../platform/fleet/agents/scripts/install.sh"}
	err := filepath.WalkDir("..", func(path string, _ os.DirEntry, err error) error {
		if strings.HasSuffix(path, ".go") && !strings.HasSuffix(path, "_test.go") && filepath.Base(path) != "parts.go" {
			files = append(files, path)
		}
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	seen := 0
	for _, file := range files {
		text, err := os.ReadFile(file)
		if err != nil {
			t.Fatal(err)
		}
		for _, path := range ours.FindAllString(string(text), -1) {
			seen++
			if !Named(strings.TrimRight(path, "/.")) {
				t.Errorf("%s names %s, which no part has", file, path)
			}
		}
	}
	if seen < 30 {
		t.Errorf("only %d paths were found: the search is broken", seen)
	}
}

func TestNamed(t *testing.T) {
	for path, want := range map[string]bool{
		"/etc/shiso-agent/enrolled.json":                    true,
		"/etc/shiso-agent":                                  true,
		"/var/lib/shiso-agent-new":                          true,
		"/usr/local/bin/shiso-agent-helper.prev":            true,
		"/etc/systemd/system/shiso-job-backup-acme.service": true,
		"/opt/shiso/envs/41/current":                        true,
		"/var/lib/shiso-other":                              false,
		"/etc/systemd/system/shiso-other.service":           false,
	} {
		if Named(path) != want {
			t.Errorf("Named(%s) = %v", path, !want)
		}
	}
}

func TestEveryPartSaysWhatHappensToIt(t *testing.T) {
	for _, p := range All {
		if p.Name == "" || len(p.Deleted)+len(p.Stays) == 0 || len(p.Stays) > 0 && p.Why == "" {
			t.Errorf("%+v", p)
		}
	}
}
