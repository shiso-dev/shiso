package transfer

import (
	"fmt"
	"net/http"
	"os"
	"testing"
)

// restic says only that the upload failed; why, the job finds out by writing to the storage itself.
func TestAFailedUploadSaysWhy(t *testing.T) {
	for storage, want := range map[string]string{"AccessDenied": "login_refused", "NoSuchBucket": "no_bucket", "XMinioStorageFull": "full", "": ""} {
		r := newSendRig(t)
		r.q.Kind, r.q.Folder = "s3", ""
		r.code("backup", 1)
		if storage != "" {
			r.store.answer = func(w http.ResponseWriter, _ *http.Request) bool {
				w.WriteHeader(403)
				fmt.Fprintf(w, "<Error><Code>%s</Code></Error>", storage)
				return true
			}
		}
		word := uploadFailed
		if want != "" {
			word = storageSaid
		}
		if l := r.send(); l.Error != word || l.Code != want {
			t.Errorf("%q: %+v", storage, l)
		}
	}
}

func TestAFailedUploadToAFolderSaysWhy(t *testing.T) {
	r := newSendRig(t)
	r.code("backup", 1)
	r.fails(uploadFailed)
	r.job.free = func(int) (int64, error) { return 0, nil }
	if l := r.send(); l.Error != storageSaid || l.Code != "full" {
		t.Error(l)
	}
	r.job.free = nil
	if err := os.Chmod(r.store1(), 0o555); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Chmod(r.store1(), 0o755) })
	r.fails(cannotWrite)
}
