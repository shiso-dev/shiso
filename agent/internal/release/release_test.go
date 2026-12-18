package release

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Sign is the test signer: what scripts/sign_release.py does.
func sign(key ed25519.PrivateKey, manifest []byte) []byte {
	return []byte(base64.StdEncoding.EncodeToString(ed25519.Sign(key, manifest)))
}

func manifestFor(version, goos, goarch string) []byte {
	sum := hex.EncodeToString(sha256.New().Sum(nil))
	return []byte(fmt.Sprintf(`{
  "version": %q,
  "os": %q,
  "arch": %q,
  "files": {
    "shiso-agent-linux-amd64": {"sha256": %q, "size": 10},
    "shiso-agent-helper-linux-amd64": {"sha256": %q, "size": 20}
  }
}
`, version, goos, goarch, sum, sum))
}

func newKey(t *testing.T) (ed25519.PublicKey, ed25519.PrivateKey) {
	t.Helper()
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return pub, priv
}

func TestVerifyBundleAcceptsANewerSignedReleaseForThisPlatform(t *testing.T) {
	pub, priv := newKey(t)
	m := manifestFor("0.2.0", "linux", "amd64")
	got, err := VerifyBundle(m, append(sign(priv, m), '\n'), pub, "0.1.0", "linux", "amd64")
	if err != nil || got.Version != "0.2.0" {
		t.Fatalf("got %+v, %v", got, err)
	}
}

func TestVerifyBundleRefusals(t *testing.T) {
	pub, priv := newKey(t)
	_, otherPriv := newKey(t)
	good := manifestFor("0.2.0", "linux", "amd64")
	tampered := bytes.Replace(good, []byte(`"size": 10`), []byte(`"size": 11`), 1)
	cases := []struct {
		name      string
		manifest  []byte
		sig       []byte
		key       ed25519.PublicKey
		installed string
		goarch    string
		want      *Refusal
	}{
		{"signed by another key", good, sign(otherPriv, good), pub, "0.1.0", "amd64", ErrBadSignature},
		{"tampered manifest bytes", tampered, sign(priv, good), pub, "0.1.0", "amd64", ErrBadSignature},
		{"signature is not Base64", good, []byte("%%%"), pub, "0.1.0", "amd64", ErrBadSignature},
		{"signature of the wrong length", good, []byte(base64.StdEncoding.EncodeToString([]byte("short"))), pub, "0.1.0", "amd64", ErrBadSignature},
		{"empty signature", good, nil, pub, "0.1.0", "amd64", ErrBadSignature},
		{"same version (replay)", good, sign(priv, good), pub, "0.2.0", "amd64", ErrNotNewer},
		{"older version, validly signed (downgrade)", manifestFor("0.1.0", "linux", "amd64"), nil, pub, "0.2.0", "amd64", ErrNotNewer},
		{"release below its own prerelease", manifestFor("0.2.0-rc.1", "linux", "amd64"), nil, pub, "0.2.0", "amd64", ErrNotNewer},
		{"wrong arch", manifestFor("0.2.0", "linux", "arm64"), nil, pub, "0.1.0", "amd64", ErrWrongPlatform},
		{"installed version is not a version", good, sign(priv, good), pub, "dev", "amd64", ErrNotNewer},
		{"no key", good, sign(priv, good), nil, "0.1.0", "amd64", ErrNoKey},
		{"no file entries", []byte(`{"version":"0.2.0","os":"linux","arch":"amd64","files":{}}`), nil, pub, "0.1.0", "amd64", ErrBadManifest},
		{"not JSON", []byte("not json"), nil, pub, "0.1.0", "amd64", ErrBadManifest},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			sig := c.sig
			if sig == nil && c.name != "empty signature" {
				sig = sign(priv, c.manifest)
			}
			_, err := VerifyBundle(c.manifest, sig, c.key, c.installed, "linux", c.goarch)
			if !errors.Is(err, c.want) || CodeOf(err) != c.want.Code {
				t.Fatalf("want %s, got %v", c.want.Code, err)
			}
		})
	}
}

func TestThePlaceholderAndWeakKeysAreNoKey(t *testing.T) {
	if _, err := Key(); !errors.Is(err, ErrNoKey) {
		t.Fatalf("the shipped default must be no key at all, got %v", err)
	}
	zero := base64.StdEncoding.EncodeToString(make([]byte, 32))
	short := base64.StdEncoding.EncodeToString(make([]byte, 31))
	for _, text := range []string{"", "UNSET-PLACEHOLDER-NOT-A-KEY", zero, short, strings.Repeat("A", 44)} {
		if _, err := ParseKey(text); !errors.Is(err, ErrNoKey) {
			t.Errorf("ParseKey(%q) = %v, want ErrNoKey", text, err)
		}
	}
	pub, _ := newKey(t)
	if _, err := ParseKey(base64.StdEncoding.EncodeToString(pub) + "\n"); err != nil {
		t.Fatalf("a real key is accepted: %v", err)
	}
}

func TestCheckFileAndDigest(t *testing.T) {
	data := []byte("some binary")
	sum, n, err := Digest(bytes.NewReader(data), 100)
	if err != nil || n != int64(len(data)) {
		t.Fatalf("%v %d", err, n)
	}
	m := Manifest{Files: map[string]FileEntry{AgentFile: {SHA256: sum, Size: n}}}
	if err := m.CheckFile(AgentFile, sum, n); err != nil {
		t.Fatal(err)
	}
	for name, args := range map[string][3]any{
		"other bytes":   {AgentFile, strings.Repeat("0", 64), n},
		"other size":    {AgentFile, sum, n + 1},
		"unknown file":  {"evil", sum, n},
		"dot-dot style": {"../shiso-agent", sum, n},
	} {
		if err := m.CheckFile(args[0].(string), args[1].(string), args[2].(int64)); !errors.Is(err, ErrFileMismatch) {
			t.Errorf("%s: %v", name, err)
		}
	}
	if _, _, err := Digest(bytes.NewReader(data), 5); !errors.Is(err, ErrFileMismatch) {
		t.Fatalf("a file over the limit is refused: %v", err)
	}
}

func TestVersionOrder(t *testing.T) {
	ordered := []string{"0.1.0-dev", "0.1.0-rc.2", "0.1.0-rc.10", "0.1.0-rc.10.1", "0.1.0", "0.1.1", "0.2.0-ci.9", "0.2.0", "1.0.0", "10.0.0"}
	for i, a := range ordered {
		for j, b := range ordered {
			va, err := ParseVersion(a)
			vb, err2 := ParseVersion(b)
			if err != nil || err2 != nil {
				t.Fatal(err, err2)
			}
			want := 0
			if i < j {
				want = -1
			} else if i > j {
				want = 1
			}
			if got := va.Compare(vb); got != want {
				t.Errorf("Compare(%s, %s) = %d, want %d", a, b, got, want)
			}
		}
	}
	for _, bad := range []string{"", "1.2", "v1.2.3", "1.2.3+build", "1.2.3-", "01.2.3x", "99999999999.0.0"} {
		if _, err := ParseVersion(bad); err == nil {
			t.Errorf("%q must not parse", bad)
		}
	}
}

// testdata/ holds a manifest signed by scripts/sign_release.py with a throwaway key whose private
// half was discarded. The Python side verifies the same files (platform/tests/test_agent_release.py),
// so a signature made by the script is proved to verify here, byte for byte.
func TestASignatureMadeByTheSigningScriptVerifies(t *testing.T) {
	read := func(name string) []byte {
		b, err := os.ReadFile(filepath.Join("testdata", name))
		if err != nil {
			t.Fatal(err)
		}
		return b
	}
	key, err := ParseKey(string(read("release-key.pub")))
	if err != nil {
		t.Fatal(err)
	}
	manifest, sig := read("manifest.json"), read("manifest.json.sig")
	m, err := VerifyBundle(manifest, sig, key, "0.1.0", "linux", "amd64")
	if err != nil || m.Version != "0.2.0" {
		t.Fatalf("%+v %v", m, err)
	}
	if _, err := VerifyBundle(append([]byte(nil), append(manifest, ' ')...), sig, key, "0.1.0", "linux", "amd64"); !errors.Is(err, ErrBadSignature) {
		t.Fatalf("a changed byte must not verify: %v", err)
	}
}
