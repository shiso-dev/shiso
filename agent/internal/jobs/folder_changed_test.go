package jobs

// A link to a folder of code that is changed while the setup looks: the folder it leads to is asked about too.

import (
	"io/fs"
	"os"
	"strings"
	"testing"
)

func TestAFolderOfCodeIsAskedAboutWhereItLeads(t *testing.T) {
	w := restoreWorld(t)
	w.folder("/srv/open", 0o755)
	w.folder("/srv/closed/code", 0o755)
	w.link("../../srv/open", "/opt/links/code")
	w.s.reach = func(_ accountOf, path string) error {
		if strings.HasPrefix(path, "/srv/closed") {
			return fs.ErrPermission
		}
		if path == "/opt/links/code" { // changed right after the answer
			if err := os.Remove(w.s.at(path)); err != nil {
				t.Fatal(err)
			}
			w.link("../../srv/closed/code", path)
		}
		return nil
	}
	if got := result(w.looks(restoreOf("/opt/links/code"))); !strings.HasPrefix(got, "refused") {
		t.Error(got)
	}
}
