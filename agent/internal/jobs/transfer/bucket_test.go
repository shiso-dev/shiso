package transfer

import (
	"fmt"
	"net/http"
	"strings"
	"testing"
)

// restic makes a bucket that is not there when it makes a store, and says only "no store" about one that is gone. So the
// job asks the storage itself first.
func TestAMissingBucketIsSaidSoAndNoStoreIsMade(t *testing.T) {
	for _, isNew := range []bool{true, false} {
		r := newSendRig(t)
		r.q.Kind, r.q.Folder, r.q.Send.New = "s3", "", isNew
		r.code("cat", noStore)
		r.store.answer = func(w http.ResponseWriter, _ *http.Request) bool {
			w.WriteHeader(404)
			fmt.Fprint(w, "<Error><Code>NoSuchBucket</Code></Error>")
			return true
		}
		if l := r.send(); l.Error != storageSaid || l.Code != "no_bucket" {
			t.Errorf("new %v: %+v", isNew, l)
		}
		if strings.Contains(r.calls(), " init") || strings.Contains(r.calls(), " backup ") {
			t.Errorf("new %v:\n%s", isNew, r.calls())
		}
	}
}
