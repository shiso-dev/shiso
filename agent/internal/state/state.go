// Package state holds what the agent keeps on disk: the Ed25519 key, the machine ID and the
// enrolment record. The key file is the standard Base64 of the 32-byte seed plus a newline, mode
// 0600.
package state

import (
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
)

// SystemMachineID is where the operating system keeps the machine ID.
const SystemMachineID = "/etc/machine-id"

// ErrMalformedKey: the key file is empty, cut off or not a key at all.
var ErrMalformedKey = errors.New("not a Base64 Ed25519 seed")

var machineIDRe = regexp.MustCompile(`^[0-9a-f]{32}$`)

// LoadKey reads the key file and refuses one that anyone but the owner can access.
func LoadKey(path string) (ed25519.PrivateKey, error) {
	if runtime.GOOS != "windows" {
		fi, err := os.Stat(path)
		if err != nil {
			return nil, err
		}
		if fi.Mode().Perm()&0o077 != 0 {
			return nil, fmt.Errorf("%s has mode %04o; the key file must be 0600", path, fi.Mode().Perm())
		}
	}
	text, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	seed, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(text)))
	if err != nil || len(seed) != ed25519.SeedSize {
		return nil, fmt.Errorf("%s: %w", path, ErrMalformedKey)
	}
	return ed25519.NewKeyFromSeed(seed), nil
}

// LoadOrCreateKey returns the key at path, generating it first when the file does not exist.
// created reports whether a new key was written. An existing key is never overwritten.
func LoadOrCreateKey(path string) (key ed25519.PrivateKey, created bool, err error) {
	if _, statErr := os.Stat(path); statErr == nil {
		key, err = LoadKey(path)
		return key, false, err
	} else if !errors.Is(statErr, os.ErrNotExist) {
		return nil, false, statErr
	}
	key, err = CreateKey(path)
	return key, err == nil, err
}

// CreateKey generates a key and writes it to a file that must not exist yet (mode 0600).
// When it returns, the file survives a power loss.
func CreateKey(path string) (ed25519.PrivateKey, error) {
	_, key, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		return nil, err
	}
	// O_EXCL: two writers racing cannot replace each other's key.
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return nil, err
	}
	_, werr := f.WriteString(base64.StdEncoding.EncodeToString(key.Seed()) + "\n")
	if werr == nil {
		werr = f.Sync()
	}
	if cerr := f.Close(); werr == nil {
		werr = cerr
	}
	if werr == nil {
		werr = SyncDir(filepath.Dir(path))
	}
	if werr != nil {
		os.Remove(path) // never leave a half-written key behind
		return nil, werr
	}
	return key, nil
}

// SyncDir writes a folder's entries to disk, so that a file just created or renamed in it is still
// there after a power loss. Windows, where only tests run, cannot sync a folder.
func SyncDir(dir string) error {
	if runtime.GOOS == "windows" {
		return nil
	}
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

// PublicKey is the raw 32-byte public key as standard padded Base64 (44 characters).
func PublicKey(key ed25519.PrivateKey) string {
	return base64.StdEncoding.EncodeToString(key.Public().(ed25519.PublicKey))
}

// MachineID is /etc/machine-id when it holds 32 lowercase hex characters, otherwise a random ID
// stored as <stateDir>/machine-id (agent-v1.md section 8).
func MachineID(stateDir string) (string, error) { return MachineIDAt(SystemMachineID, stateDir) }

// MachineIDAt is MachineID with the system file's location given (tests use another one).
func MachineIDAt(systemPath, stateDir string) (string, error) {
	return machineID(systemPath, filepath.Join(stateDir, "machine-id"))
}

func machineID(systemPath, fallbackPath string) (string, error) {
	for _, p := range []string{systemPath, fallbackPath} {
		if b, err := os.ReadFile(p); err == nil {
			if id := strings.TrimSpace(string(b)); machineIDRe.MatchString(id) {
				return id, nil
			}
		}
	}
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	id := hex.EncodeToString(b)
	return id, os.WriteFile(fallbackPath, []byte(id+"\n"), 0o600)
}

// Enrolment is what the agent keeps of its enrolment: the agent ID the platform chose and the
// machine ID it enrolled with, which `run` compares with the host's current one (section 8).
type Enrolment struct {
	AgentID   string `json:"agent_id"`
	MachineID string `json:"machine_id"`
}

// EnrolmentFile is the record's name inside the state directory.
const EnrolmentFile = "enrolment.json"

// ErrNotEnrolled means the state directory has no enrolment record.
var ErrNotEnrolled = errors.New("this agent is not enrolled (no enrolment record); run `shiso-agent enroll` first")

func LoadEnrolment(stateDir string) (Enrolment, error) {
	path := filepath.Join(stateDir, EnrolmentFile)
	b, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return Enrolment{}, ErrNotEnrolled
	} else if err != nil {
		return Enrolment{}, err
	}
	var e Enrolment
	if err := json.Unmarshal(b, &e); err != nil || e.AgentID == "" || !machineIDRe.MatchString(e.MachineID) {
		return Enrolment{}, fmt.Errorf("%s is not a valid enrolment record", path)
	}
	return e, nil
}

// SaveEnrolment replaces the record atomically (temporary file in the same directory, then rename).
func SaveEnrolment(stateDir string, e Enrolment) error {
	b, err := json.Marshal(e)
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(stateDir, EnrolmentFile+".tmp-*") // mode 0600
	if err != nil {
		return err
	}
	_, werr := tmp.Write(append(b, '\n'))
	if werr == nil {
		werr = tmp.Sync()
	}
	if cerr := tmp.Close(); werr == nil {
		werr = cerr
	}
	if werr == nil {
		werr = os.Rename(tmp.Name(), filepath.Join(stateDir, EnrolmentFile))
	}
	if werr != nil {
		os.Remove(tmp.Name())
	}
	return werr
}
