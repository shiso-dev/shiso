package release

import (
	"crypto/ed25519"
	"errors"
	"fmt"
	"strings"
	"testing"
)

func withTool(version, tool string) []byte {
	return []byte(strings.Replace(string(manifestFor(version, "linux", "amd64")), `"files": {`, `"files": {`+tool, 1))
}

func TestVerifyInstalledTakesExactlyTheInstalledRelease(t *testing.T) {
	pub, priv := newKey(t)
	_, other := newKey(t)
	good := fmt.Sprintf(`"restic-linux-amd64": {"sha256": %q, "size": 30},`, strings.Repeat("a", 64))
	for _, c := range []struct {
		name, installed, goarch string
		manifest                []byte
		want                    *Refusal
	}{
		{"the installed one", "0.2.0", "amd64", withTool("0.2.0", good), nil},
		{"a newer one: the agent is being updated", "0.1.0", "amd64", withTool("0.2.0", good), ErrOtherVersion},
		{"an older one, validly signed", "0.3.0", "amd64", withTool("0.2.0", good), ErrOtherVersion},
		{"the prerelease of the installed one", "0.2.0", "amd64", withTool("0.2.0-rc.1", good), ErrOtherVersion},
		{"an installed version that is none", "dev", "amd64", withTool("0.2.0", good), ErrOtherVersion},
		{"another processor", "0.2.0", "arm64", withTool("0.2.0", good), ErrWrongPlatform},
		{"a release without the program", "0.2.0", "amd64", manifestFor("0.2.0", "linux", "amd64"), ErrNoTool},
		{"only for another processor", "0.2.0", "amd64", withTool("0.2.0", strings.Replace(good, "amd64", "arm64", 1)), ErrNoTool},
		{"a digest that is none", "0.2.0", "amd64", withTool("0.2.0", strings.Replace(good, "aaa", "zzz", 1)), ErrNoTool},
		{"a size that is too large", "0.2.0", "amd64", withTool("0.2.0", strings.Replace(good, "30", "999999999999", 1)), ErrNoTool},
	} {
		m, err := VerifyInstalled(c.manifest, sign(priv, c.manifest), []ed25519.PublicKey{pub}, c.installed, "linux", c.goarch, "restic")
		if c.want == nil && (err != nil || m.Files["restic-linux-amd64"].Size != 30) || c.want != nil && !errors.Is(err, c.want) {
			t.Errorf("%s: %+v, %v", c.name, m, err)
		}
		if _, err := VerifyInstalled(c.manifest, sign(other, c.manifest), []ed25519.PublicKey{pub}, c.installed, "linux", c.goarch, "restic"); !errors.Is(err, ErrBadSignature) {
			t.Errorf("%s, signed by somebody else: %v", c.name, err)
		}
	}
	if _, err := VerifyInstalled(withTool("0.2.0", good), nil, nil, "0.2.0", "linux", "amd64", "restic"); !errors.Is(err, ErrNoKey) {
		t.Errorf("without a key: %v", err)
	}
}

// An agent from before the programs still takes a release that names them.
func TestAnUpdateAcceptsAReleaseWithMoreFiles(t *testing.T) {
	pub, priv := newKey(t)
	m := withTool("0.2.0", fmt.Sprintf(`"restic-linux-amd64": {"sha256": %q, "size": 30},`, strings.Repeat("a", 64)))
	if _, err := VerifyBundleKeys(m, sign(priv, m), []ed25519.PublicKey{pub}, "0.1.0", "linux", "amd64"); err != nil {
		t.Fatal(err)
	}
}
