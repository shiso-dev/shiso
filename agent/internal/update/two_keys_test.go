package update

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"os"
	"path/filepath"
	"testing"
)

// REL-12: a release signed by the offline spare key is accepted, one signed by nobody known is not.
func TestAReleaseSignedByTheSpareKeyIsAccepted(t *testing.T) {
	w := newWorld(t)
	sparePub, sparePriv, _ := ed25519.GenerateKey(rand.Reader)
	rotated := func() *platform { return serve(t, w, releaseFiles("0.2.0", sparePriv)) }

	s := w.stager(rotated())
	if staged, _ := s.Check(context.Background()); staged != "" {
		t.Fatal("staged a release signed by a key this agent does not know")
	}
	s.NextKey = sparePub
	if staged, err := s.Check(context.Background()); err != nil || staged != "0.2.0" {
		t.Fatalf("%q %v\n%s", staged, err, w.logs)
	}
	a := w.applier()
	a.NextKey = sparePub
	if res := w.run(a); res.Outcome != OutcomeCommitted {
		t.Fatalf("%+v\n%s", res, w.logs)
	}
}

func TestTheUpdaterWithoutTheSpareKeyRefusesAReleaseSignedByIt(t *testing.T) {
	w := newWorld(t)
	_, sparePriv, _ := ed25519.GenerateKey(rand.Reader)
	f := releaseFiles("0.2.0", sparePriv)
	dir := filepath.Join(w.l.StateDir, "update", "staged")
	for name, data := range f {
		must(t, os.WriteFile(filepath.Join(dir, name), data, 0o600))
	}
	must(t, os.WriteFile(filepath.Join(dir, "request.json"), []byte(`{"version":"0.2.0"}`), 0o600))
	before := w.snapshotState()
	if res := w.run(w.applier()); res.Outcome != OutcomeRefused {
		t.Fatalf("%+v", res)
	}
	w.assertUntouched(before, "signed by an unknown key")
}

func TestAThirdKeyIsRefusedEvenWhenTheSpareKeyIsSet(t *testing.T) {
	w := newWorld(t)
	sparePub, _, _ := ed25519.GenerateKey(rand.Reader)
	_, strangerPriv, _ := ed25519.GenerateKey(rand.Reader)
	s := w.stager(serve(t, w, releaseFiles("0.2.0", strangerPriv)))
	s.NextKey = sparePub
	if staged, _ := s.Check(context.Background()); staged != "" || len(w.stagedNames()) != 0 {
		t.Fatalf("staged %q, left %v", staged, w.stagedNames())
	}
}
