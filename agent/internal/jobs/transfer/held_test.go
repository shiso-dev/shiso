package transfer

// The job opens restic once. Nobody can make it wait for the file, and one run uses one version of it.

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestALockOfSomebodyElseDoesNotHoldARunBack(t *testing.T) {
	r := newSendRig(t)
	f, err := os.Open(r.job.Restic)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	r.request(r.q)
	done := make(chan struct{})
	go func() {
		defer close(done)
		r.job.Run(context.Background())
	}()
	select {
	case <-done:
	case <-time.After(20 * time.Second):
		t.Fatalf("the run waits for the lock: %s", r.out)
	}
	if !strings.Contains(r.out.String(), `"stored"`) {
		t.Fatal(r.out)
	}
}

func TestARunKeepsTheVersionItBeganWith(t *testing.T) {
	r := newSendRig(t)
	// The first call of restic puts another file in its place, as an update does.
	next := filepath.Join(r.bin, "next")
	if err := os.WriteFile(next, []byte("#!/bin/sh\nexit 1\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	put(t, r.job.Restic, strings.Replace(fake, "case \"$cmd\" in", "[ -f \"$here/next\" ] && mv \"$here/next\" \"$here/restic\"\ncase \"$cmd\" in", 1))
	if l := r.send(); l.Event != "stored" {
		t.Fatalf("got %+v\n%s", l, r.calls())
	}
	if _, err := os.Stat(next); !os.IsNotExist(err) {
		t.Fatal("restic was not replaced")
	}
}
