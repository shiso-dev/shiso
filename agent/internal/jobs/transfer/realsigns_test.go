package transfer

// The real restic and storage (CI job `storage`), with a folder whose signs mean something in a URL.

import (
	"bytes"
	"context"
	"strings"
	"testing"
)

func TestRealSendToAFolderWithSigns(t *testing.T) {
	r := newRealRun(t, "plain")
	manifest, _ := captureOf(t, r.Backups, firstBackup, megabytes)
	q := sendOf(firstBackup, manifest, newStorePath(), true)
	out := &bytes.Buffer{}
	job := r.job(t, 7, realPassword, out)
	plain := job.Secrets
	job.Secrets = func(names ...string) (map[string]string, error) {
		values, err := plain(names...)
		values[placeName] = strings.Replace(values[placeName], `"folder":"odoo"`, `"folder":"odoo#1 50%"`, 1)
		return values, err
	}
	if l := lastLine(t, job, out, q); l.Event != "stored" {
		t.Fatalf("got %+v", l)
	}
	repo, stop, err := job.repository(context.Background(), q)
	if err != nil {
		t.Fatal(err)
	}
	defer stop()
	// The store is where SHISO has it on record.
	found, err := repo.s3.ask(context.Background(), "HEAD", "odoo#1 50%/"+q.Send.Store+"/config", "", nil, nil)
	if err != nil || found.status != 200 {
		t.Fatalf("no store below the folder: %+v %v", found, err)
	}
}
