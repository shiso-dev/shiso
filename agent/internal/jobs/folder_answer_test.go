package jobs

// A folder of code that is not there gets the same answer as one that Odoo's user cannot reach.

import (
	"errors"
	"io/fs"
	"os"
	"strings"
	"testing"
)

func TestOneAnswerForAFolderOfCodeThatOdooCannotReach(t *testing.T) {
	for name, c := range map[string][2]string{
		"a folder of root's":     {"/root/there", "/root/missing"},
		"a closed folder":        {"/srv/closed/there", "/srv/closed/missing"},
		"a link to root's":       {"/opt/links/a", "/opt/links/b"},
		"a link to a closed one": {"/opt/links/c", "/opt/links/d"},
		"a file that is closed":  {"/srv/closed/file", "/srv/closed/missing"},
	} {
		t.Run(name, func(t *testing.T) {
			w := restoreWorld(t)
			w.folder("/root/there", 0o755)
			w.folder("/srv/closed/there", 0o755)
			w.write("/srv/closed/file", "")
			for link, target := range map[string]string{"a": "root/there", "b": "root/missing", "c": "srv/closed/there", "d": "srv/closed/missing"} {
				w.link("../../"+target, "/opt/links/"+link)
			}
			w.s.reach = func(_ accountOf, path string) error {
				if strings.HasPrefix(path, "/opt/odoo") {
					return nil
				}
				if _, err := os.Stat(w.s.at(path)); errors.Is(err, fs.ErrNotExist) {
					return fs.ErrNotExist
				}
				return fs.ErrPermission
			}
			var said [2]string
			for i, path := range c {
				said[i] = strings.ReplaceAll(result(w.looks(restoreOf(path))), path, "FOLDER")
			}
			if said[0] != said[1] || !strings.HasPrefix(said[0], "refused") {
				t.Errorf("\n%s\n%s", said[0], said[1])
			}
		})
	}
}
