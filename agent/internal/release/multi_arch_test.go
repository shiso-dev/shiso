package release

import (
	"errors"
	"fmt"
	"strings"
	"testing"
)

// OPS-8: one signed manifest names the files of every architecture; a host needs its own.
func combinedManifest(version string) []byte {
	entry := strings.Repeat("a", 64)
	return []byte(fmt.Sprintf(`{
  "version": %q,
  "os": "linux",
  "files": {
    "shiso-agent-linux-amd64": {"sha256": %q, "size": 10},
    "shiso-agent-helper-linux-amd64": {"sha256": %q, "size": 20},
    "shiso-agent-linux-arm64": {"sha256": %q, "size": 11},
    "shiso-agent-helper-linux-arm64": {"sha256": %q, "size": 21}
  }
}
`, version, entry, entry, entry, entry))
}

func TestVerifyBundleAcceptsACombinedManifestOnBothArchitectures(t *testing.T) {
	pub, priv := newKey(t)
	m := combinedManifest("0.2.0")
	for _, arch := range []string{"amd64", "arm64"} {
		got, err := VerifyBundle(m, sign(priv, m), pub, "0.1.0", "linux", arch)
		if err != nil || got.Version != "0.2.0" {
			t.Fatalf("%s: %+v, %v", arch, got, err)
		}
	}
}

func TestVerifyBundleRefusesAnArchitectureTheManifestDoesNotBuild(t *testing.T) {
	pub, priv := newKey(t)
	m := combinedManifest("0.2.0")
	if _, err := VerifyBundle(m, sign(priv, m), pub, "0.1.0", "linux", "riscv64"); !errors.Is(err, ErrWrongPlatform) {
		t.Fatalf("riscv64: %v", err)
	}
	amdOnly := manifestFor("0.2.0", "linux", "amd64")
	amdOnly = []byte(strings.Replace(string(amdOnly), `"arch": "amd64",`, "", 1)) // as an old build with no arch field
	if _, err := VerifyBundle(amdOnly, sign(priv, amdOnly), pub, "0.1.0", "linux", "arm64"); err == nil {
		t.Fatal("an arm64 host accepted a manifest with no arm64 files")
	}
}
