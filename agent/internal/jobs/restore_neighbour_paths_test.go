package jobs

// Which files of another Odoo a restore test names: only those below something that its unit puts into the test.

import (
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

func TestAnotherOdoosFilesOutsideTheTestAreNotNamed(t *testing.T) {
	for name, conf := range map[string]string{
		"its usual folders":            "",
		"a folder with a space":        "data_dir = /opt/b/run this now\n",
		"a folder of the system":       "data_dir = /usr\n",
		"its libraries":                "data_dir = /usr/lib\n",
		"a folder that holds the test": "data_dir = /lib\n",
	} {
		t.Run(name, func(t *testing.T) {
			w := restoreWorld(t)
			w.write("/var/lib/other/.local/share/Odoo/filestore/x", "")
			w.write("/opt/b/run this now/x", "")
			w.folder("/usr/lib", 0o755)
			w.folder("/lib", 0o755)
			w.neighbour("other", "[options]\n"+conf)
			seen := w.looks(restoreOf(codeFolder))
			text := strings.Join(seen[deploy.Text], "\n")
			if result(seen) != "ready" {
				t.Fatal(result(seen))
			}
			for _, not := range []string{"b.conf", "/var/lib/other", "run this now", "--closed /usr ", "--closed /usr/lib ", "--closed /lib "} {
				if strings.Contains(text, not) {
					t.Errorf("named: %s", not)
				}
			}
		})
	}
}

func TestAnotherOdoosFilesInsideTheTestAreClosed(t *testing.T) {
	for name, path := range map[string]string{"below /usr": "/usr/local/etc/b.conf", "beside the code": codeFolder + "/b.conf"} {
		t.Run(name, func(t *testing.T) {
			w := restoreWorld(t)
			w.write(path, "[options]\n")
			w.service("odoo-b.service", "other", "/usr/bin/odoo -c "+path)
			seen := w.looks(restoreOf(codeFolder))
			text := strings.Join(seen[deploy.Text], "\n")
			if result(seen) != "ready" || !strings.Contains(text, " -+"+path) || strings.Contains(text, "odoo-b") {
				t.Error(result(seen), text)
			}
		})
	}
}

func TestAnotherOdooThatNamesTheFolderOfCodeIsSaidOnTheServer(t *testing.T) {
	for name, path := range map[string]string{"the folder": codeFolder, "a folder above": "/opt/odoo", "a folder in it": codeFolder + "/addons"} {
		t.Run(name, func(t *testing.T) {
			w := restoreWorld(t)
			w.neighbour("other", "[options]\ndata_dir = "+path+"\n")
			seen := w.looks(restoreOf(codeFolder))
			got := result(seen)
			if !strings.HasPrefix(got, "refused") || !strings.Contains(got, "stays closed") || strings.Contains(got, "odoo-b") {
				t.Error(got)
			}
			if last := w.read(lastText); !strings.Contains(last, "odoo-b.service: "+path) {
				t.Error(last)
			}
		})
	}
}
