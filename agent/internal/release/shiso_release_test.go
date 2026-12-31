package release

import (
	"errors"
	"os"
	"testing"
)

// SHISO's release.json is signed with the same keys as the agent's manifest. It must never pass for
// one: the document of scripts/release/assemble.py, correctly signed, is refused.
func TestASignedShisoReleaseIsNotAnAgentRelease(t *testing.T) {
	document, err := os.ReadFile("testdata/shiso_release.json")
	if err != nil {
		t.Fatal(err)
	}
	pub, priv := newKey(t)
	_, err = VerifyBundle(document, sign(priv, document), pub, "0.1.0", "linux", "amd64")
	if !errors.Is(err, ErrBadManifest) {
		t.Fatalf("got %v, want %v", err, ErrBadManifest)
	}
}
