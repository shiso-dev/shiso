package state

import (
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

func TestKeyIsCreatedOnceWithMode0600(t *testing.T) {
	path := filepath.Join(t.TempDir(), "agent.key")
	k1, created, err := LoadOrCreateKey(path)
	if err != nil || !created {
		t.Fatalf("first call: created=%v err=%v", created, err)
	}
	if runtime.GOOS != "windows" {
		if fi, _ := os.Stat(path); fi.Mode().Perm() != 0o600 {
			t.Fatalf("mode %v, want 0600", fi.Mode().Perm())
		}
	}
	k2, created, err := LoadOrCreateKey(path)
	if err != nil || created || string(k1) != string(k2) {
		t.Fatalf("second call must return the same key without creating: created=%v err=%v", created, err)
	}
	if len(PublicKey(k1)) != 44 {
		t.Fatalf("public key %q is not 44 characters", PublicKey(k1))
	}
}

func TestLoadKeyRefusesOpenModeAndGarbage(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "k")
	if err := os.WriteFile(path, []byte("not a key\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadKey(path); err == nil {
		t.Fatal("garbage key must be refused")
	}
	if runtime.GOOS == "windows" {
		return
	}
	key, _, _ := LoadOrCreateKey(filepath.Join(dir, "good"))
	_ = key
	if err := os.Chmod(filepath.Join(dir, "good"), 0o640); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadKey(filepath.Join(dir, "good")); err == nil {
		t.Fatal("a group-readable key file must be refused")
	}
}

func TestMachineID(t *testing.T) {
	dir := t.TempDir()
	sys := filepath.Join(dir, "machine-id-sys")
	fallback := filepath.Join(dir, "machine-id")
	const id = "0123456789abcdef0123456789abcdef"
	if err := os.WriteFile(sys, []byte(id+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got, err := machineID(sys, fallback); err != nil || got != id {
		t.Fatalf("system id: %q %v", got, err)
	}
	// Missing or malformed system file: a random ID is generated once and then stable.
	os.WriteFile(sys, []byte("NOT-HEX\n"), 0o644)
	a, err := machineID(sys, fallback)
	if err != nil || !machineIDRe.MatchString(a) {
		t.Fatalf("generated id %q %v", a, err)
	}
	if b, _ := machineID(sys, fallback); b != a {
		t.Fatalf("fallback id changed: %q then %q", a, b)
	}
}

func TestCreateKeyRefusesToOverwrite(t *testing.T) {
	path := filepath.Join(t.TempDir(), "k")
	if _, err := CreateKey(path); err != nil {
		t.Fatal(err)
	}
	if _, err := CreateKey(path); err == nil {
		t.Fatal("CreateKey must not replace an existing file")
	}
}

func TestEnrolmentRoundTripsAndIsReplacedAtomically(t *testing.T) {
	dir := t.TempDir()
	if _, err := LoadEnrolment(dir); !errors.Is(err, ErrNotEnrolled) {
		t.Fatalf("empty dir: %v", err)
	}
	a := Enrolment{AgentID: "00000000-0000-4000-8000-00000000000a", MachineID: "0123456789abcdef0123456789abcdef"}
	b := Enrolment{AgentID: "00000000-0000-4000-8000-00000000000b", MachineID: "fedcba9876543210fedcba9876543210"}
	for _, e := range []Enrolment{a, b} {
		if err := SaveEnrolment(dir, e); err != nil {
			t.Fatal(err)
		}
		if got, err := LoadEnrolment(dir); err != nil || got != e {
			t.Fatalf("got %+v %v, want %+v", got, err, e)
		}
	}
	if entries, _ := os.ReadDir(dir); len(entries) != 1 {
		t.Fatalf("temporary files left behind: %v", entries)
	}
	if runtime.GOOS != "windows" {
		if fi, _ := os.Stat(filepath.Join(dir, EnrolmentFile)); fi.Mode().Perm() != 0o600 {
			t.Fatalf("mode %v, want 0600", fi.Mode().Perm())
		}
	}
	os.WriteFile(filepath.Join(dir, EnrolmentFile), []byte(`{"agent_id":"x","machine_id":"short"}`), 0o600)
	if _, err := LoadEnrolment(dir); err == nil {
		t.Fatal("a malformed record must be refused")
	}
}
