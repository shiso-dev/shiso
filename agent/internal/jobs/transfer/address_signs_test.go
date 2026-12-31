package transfer

// A folder of a storage may hold any sign. restic reads its address as a URL, so the job writes it as one.

import (
	"context"
	"net/url"
	"os"
	"strings"
	"testing"
)

var signFolders = []string{"odoo#1", "odoo?x", "a%2fb", "%2e%2e", "50% off", "ä b"}

// pathOf is where restic goes with this address, as it reads it itself (internal/backend/s3).
func pathOf(t *testing.T, address string) string {
	t.Helper()
	u, err := url.Parse(strings.TrimPrefix(address, "s3:"))
	if err != nil {
		t.Fatalf("%q is no address: %v", address, err)
	}
	if u.Fragment != "" || u.RawQuery != "" {
		t.Fatalf("%q loses a part of the folder", address)
	}
	return u.Path
}

func TestTheTestLooksInTheFolderAsItIsWritten(t *testing.T) {
	for _, folder := range signFolders {
		r := newRig(t)
		r.place["folder"] = folder
		r.wants("tested", "", "")
		seen, _ := os.ReadFile(r.restic)
		_, rest, _ := strings.Cut(string(seen), "-r ")
		address, _, _ := strings.Cut(rest, " -o ")
		if got := pathOf(t, address); !strings.HasPrefix(got, "/backups/"+folder+"/shiso-test-") {
			t.Errorf("folder %q: restic goes to %q", folder, got)
		}
	}
}

func TestASendGoesToTheFolderAsItIsWritten(t *testing.T) {
	for _, folder := range signFolders {
		r := newSendRig(t)
		r.place["folder"] = folder
		r.q.Kind, r.q.Folder = s3Kind, ""
		repo, stop, err := r.job.repository(context.Background(), r.q)
		if err != nil {
			t.Fatal(err)
		}
		stop()
		if got := pathOf(t, repo.args[1]); got != "/backups/"+folder+"/"+storeAt {
			t.Errorf("folder %q: restic goes to %q", folder, got)
		}
	}
}
