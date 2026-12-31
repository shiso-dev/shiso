// Package release verifies agent releases (decisions 0024 and 0033): a manifest signed with the
// release key, and the files it names. The agent uses it to decide whether to stage an update;
// the root updater uses it again, on its own copy of the files, before it swaps anything.
//
// The signature is Ed25519 over the raw bytes of manifest.json, never over a re-serialised form.
// manifest.json.sig is the standard Base64 of the 64-byte signature, with or without a newline.
package release

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"slices"
	"strings"
)

// PublicKey is the release public key: the standard Base64 of the 32 raw bytes, optionally
// followed by a comma and a second, offline spare key (REL-12: a release signed by either is
// accepted, so the current key can be rotated out without stranding the fleet). Builds made by
// `manage.py build_agent_dist` set it from agent/release-key.pub with
// -ldflags "-X github.com/shiso-dev/shiso/agent/internal/release.PublicKey=..." (a test key
// for dev and test builds). The default is not Base64, so a build that nobody gave a key never
// updates: it fails closed.
var PublicKey = "UNSET-PLACEHOLDER-NOT-A-KEY"

// The files of a release, as the platform serves them under /agent/v1/dist/.
const (
	AgentFile     = "shiso-agent-linux-amd64" // the amd64 names; BinaryFiles gives those of any host
	HelperFile    = "shiso-agent-helper-linux-amd64"
	ManifestFile  = "manifest.json"
	SignatureFile = "manifest.json.sig"

	MaxManifestBytes  = 64 << 10
	MaxSignatureBytes = 4 << 10
	MaxBinaryBytes    = 128 << 20
)

// BinaryFiles are the two programs a release replaces together on goos/goarch, in install order.
// A release names the files of every architecture it was built for; a host needs only its own.
func BinaryFiles(goos, goarch string) []string {
	return []string{"shiso-agent-" + goos + "-" + goarch, "shiso-agent-helper-" + goos + "-" + goarch}
}

// IsHelperFile says whether name is the helper binary of some architecture.
func IsHelperFile(name string) bool { return strings.HasPrefix(name, "shiso-agent-helper-") }

// Refusal is why a release was not accepted. Code is stable text for logs and last-update.json.
type Refusal struct{ Code, Msg string }

func (r *Refusal) Error() string { return r.Code + ": " + r.Msg }

var (
	ErrNoKey         = &Refusal{"no_release_key", "no valid release public key is compiled into this build"}
	ErrBadSignature  = &Refusal{"bad_signature", "the manifest signature does not verify"}
	ErrBadManifest   = &Refusal{"bad_manifest", "the manifest is not valid"}
	ErrNotNewer      = &Refusal{"not_newer", "the release is not newer than the installed version"}
	ErrWrongPlatform = &Refusal{"wrong_platform", "the release is for another os or architecture"}
	ErrFileMismatch  = &Refusal{"file_mismatch", "a file does not match the manifest"}
	ErrOtherVersion  = &Refusal{"other_version", "the release is not the installed version"}
	ErrNoTool        = &Refusal{"no_tool", "the release does not bring this program for this host"}
)

// CodeOf is the refusal code of err, or "error" when it is not a Refusal.
func CodeOf(err error) string {
	var r *Refusal
	if errors.As(err, &r) {
		return r.Code
	}
	return "error"
}

func refuse(base *Refusal, format string, args ...any) error {
	return fmt.Errorf("%w (%s)", base, fmt.Sprintf(format, args...))
}

// Key decodes the current (first) key of PublicKey; see ParseKey.
func Key() (ed25519.PublicKey, error) {
	keys, err := Keys()
	if err != nil {
		return nil, err
	}
	return keys[0], nil
}

// Keys decodes PublicKey; see ParseKeys.
func Keys() ([]ed25519.PublicKey, error) { return ParseKeys(PublicKey) }

// ParseKeys accepts one key, or two separated by a comma (the current key, then the spare). Three
// keys, an empty place or a bad key anywhere is ErrNoKey.
func ParseKeys(text string) ([]ed25519.PublicKey, error) {
	parts := strings.Split(text, ",")
	if len(parts) > 2 {
		return nil, ErrNoKey
	}
	keys := make([]ed25519.PublicKey, 0, 2)
	for _, part := range parts {
		k, err := ParseKey(part)
		if err != nil {
			return nil, err
		}
		keys = append(keys, k)
	}
	return keys, nil
}

// weakKeys are the points of low order in every spelling that crypto/ed25519 reads, without the top bit of the
// last byte. For such a key anybody can make signatures without a private one.
var weakKeys = []string{
	"0000000000000000000000000000000000000000000000000000000000000000",
	"0100000000000000000000000000000000000000000000000000000000000000",
	"26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05",
	"c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a",
	"ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
	"edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
	"eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
}

// ParseKey accepts exactly 32 bytes of standard Base64. Anything else is ErrNoKey, and so is a weak key.
func ParseKey(text string) (ed25519.PublicKey, error) {
	raw, err := base64.StdEncoding.Strict().DecodeString(strings.TrimSpace(text))
	if err != nil || len(raw) != ed25519.PublicKeySize {
		return nil, ErrNoKey
	}
	point := slices.Clone(raw)
	point[31] &= 0x7f
	if slices.Contains(weakKeys, hex.EncodeToString(point)) {
		return nil, ErrNoKey
	}
	return ed25519.PublicKey(raw), nil
}

// FileEntry is one file of the manifest.
type FileEntry struct {
	SHA256 string `json:"sha256"`
	Size   int64  `json:"size"`
	// Version is what a program that comes with the agent says about itself; empty for the agent and the helper.
	Version string `json:"version,omitempty"`
}

// Manifest is manifest.json. Parse it only from bytes whose signature has been verified.
type Manifest struct {
	Version string               `json:"version"`
	OS      string               `json:"os"`
	Arch    string               `json:"arch"` // set by old single-architecture releases only
	Files   map[string]FileEntry `json:"files"`
}

var sha256Re = regexp.MustCompile(`^[0-9a-f]{64}$`)

// VerifyBundle checks the signature over manifestRaw with key, parses the manifest, and requires
// it to be for goos/goarch and strictly newer than installed. It does not look at the binaries.
func VerifyBundle(manifestRaw, sig []byte, key ed25519.PublicKey, installed, goos, goarch string) (Manifest, error) {
	return VerifyBundleKeys(manifestRaw, sig, []ed25519.PublicKey{key}, installed, goos, goarch)
}

// VerifyBundleKeys is VerifyBundle for a release signed by any one of keys (the current and the
// spare). A key that is nil or not 32 bytes counts as no key.
func VerifyBundleKeys(manifestRaw, sig []byte, keys []ed25519.PublicKey, installed, goos, goarch string) (Manifest, error) {
	m, next, err := verifySigned(manifestRaw, sig, keys, goos, goarch)
	if err != nil {
		return Manifest{}, err
	}
	cur, err := ParseVersion(installed)
	if err != nil {
		return Manifest{}, refuse(ErrNotNewer, "the installed version %q is not a version: %v", installed, err)
	}
	if next.Compare(cur) <= 0 {
		return Manifest{}, refuse(ErrNotNewer, "release %s, installed %s", m.Version, installed)
	}
	return m, nil
}

// ToolFile is the name in a release of a program that comes with the agent, such as "restic".
func ToolFile(tool, goos, goarch string) string { return tool + "-" + goos + "-" + goarch }

// VerifyInstalled is for a program that comes with the agent and is installed after it: the
// release must be signed as an update is, bring tool for this host, and be exactly the installed
// version. An older one, although validly signed, could bring back a program with a known hole.
func VerifyInstalled(manifestRaw, sig []byte, keys []ed25519.PublicKey, installed, goos, goarch, tool string) (Manifest, error) {
	m, _, err := verifySigned(manifestRaw, sig, keys, goos, goarch)
	if err != nil {
		return Manifest{}, err
	}
	if m.Version != installed {
		return Manifest{}, refuse(ErrOtherVersion, "release %s, installed %s", m.Version, installed)
	}
	if name := ToolFile(tool, goos, goarch); !m.valid(name) {
		return Manifest{}, refuse(ErrNoTool, "no valid entry for %s", name)
	}
	return m, nil
}

func (m Manifest) valid(name string) bool {
	e, ok := m.Files[name]
	return ok && sha256Re.MatchString(e.SHA256) && e.Size > 0 && e.Size <= MaxBinaryBytes
}

// verifySigned is what every use of a release asks first: the signature, then its form and platform.
func verifySigned(manifestRaw, sig []byte, keys []ed25519.PublicKey, goos, goarch string) (Manifest, Version, error) {
	keys = slices.DeleteFunc(slices.Clone(keys), func(k ed25519.PublicKey) bool { return len(k) != ed25519.PublicKeySize })
	if len(keys) == 0 {
		return Manifest{}, Version{}, ErrNoKey
	}
	raw, err := base64.StdEncoding.Strict().DecodeString(strings.TrimSpace(string(sig)))
	if err != nil || len(raw) != ed25519.SignatureSize ||
		!slices.ContainsFunc(keys, func(k ed25519.PublicKey) bool { return ed25519.Verify(k, manifestRaw, raw) }) {
		return Manifest{}, Version{}, ErrBadSignature
	}
	var m Manifest
	if err := json.Unmarshal(manifestRaw, &m); err != nil {
		return Manifest{}, Version{}, refuse(ErrBadManifest, "%v", err)
	}
	next, err := ParseVersion(m.Version)
	if err != nil {
		return Manifest{}, Version{}, refuse(ErrBadManifest, "%v", err)
	}
	if len(m.Files) == 0 {
		return Manifest{}, Version{}, refuse(ErrBadManifest, "no files")
	}
	names := BinaryFiles(goos, goarch)
	_, hasAgent := m.Files[names[0]]
	_, hasHelper := m.Files[names[1]]
	if !hasAgent && !hasHelper {
		return Manifest{}, Version{}, refuse(ErrWrongPlatform, "the release has no files for %s/%s", goos, goarch)
	}
	for _, name := range names {
		if !m.valid(name) {
			return Manifest{}, Version{}, refuse(ErrBadManifest, "no valid entry for %s", name)
		}
	}
	if m.OS != goos || (m.Arch != "" && m.Arch != goarch) {
		return Manifest{}, Version{}, refuse(ErrWrongPlatform, "release %s/%s, this host %s/%s", m.OS, m.Arch, goos, goarch)
	}
	return m, next, nil
}

// Digest reads r (at most limit bytes; more is an error) and returns its SHA-256 and length.
func Digest(r io.Reader, limit int64) (string, int64, error) {
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(r, limit+1))
	if err != nil {
		return "", n, err
	}
	if n > limit {
		return "", n, refuse(ErrFileMismatch, "more than %d bytes", limit)
	}
	return hex.EncodeToString(h.Sum(nil)), n, nil
}

// CheckFile compares what Digest returned for the file called name with the manifest.
func (m Manifest) CheckFile(name, sum string, size int64) error {
	e, ok := m.Files[name]
	if !ok {
		return refuse(ErrFileMismatch, "%s is not in the manifest", name)
	}
	if size != e.Size || sum != e.SHA256 {
		return refuse(ErrFileMismatch, "%s has %d bytes and SHA-256 %s", name, size, sum)
	}
	return nil
}
