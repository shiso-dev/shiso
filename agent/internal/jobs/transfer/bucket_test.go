package transfer

import (
	"fmt"
	"net/http"
	"testing"
)

// restic may make a bucket that is not there, and does not say that one is missing. So the job asks the storage itself
// before restic runs.
func TestAMissingBucketIsSaidSoAndNoStoreIsMade(t *testing.T) {
	for _, isNew := range []bool{true, false} {
		r := newSendRig(t)
		r.q.Kind, r.q.Folder, r.q.Send.New = "s3", "", isNew
		r.store.answer = func(w http.ResponseWriter, _ *http.Request) bool {
			w.WriteHeader(404)
			fmt.Fprint(w, "<Error><Code>NoSuchBucket</Code></Error>")
			return true
		}
		if l := r.send(); l.Error != storageSaid || l.Code != "no_bucket" {
			t.Errorf("new %v: %+v", isNew, l)
		}
		if r.calls() != "" { // restic would try again for minutes, or make the bucket
			t.Errorf("new %v:\n%s", isNew, r.calls())
		}
	}
}
