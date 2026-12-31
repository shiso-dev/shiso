package update

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/parts"
)

const (
	restic    = "#!/bin/sh\necho 'restic 0.20.0 compiled with go'\n"
	toolName  = "restic-linux-amd64"
	transfers = "shiso-job-transfer-e7.service"
)

// toolWorld is a server whose agent is the release's version and whose setup of backups is there.
func toolWorld(t *testing.T) (*world, *platform) {
	t.Helper()
	w := newWorld(t)
	dir := t.TempDir()
	w.l.Tool, w.l.Units = filepath.Join(dir, "shiso-agent-restic"), t.TempDir()
	must(t, os.WriteFile(filepath.Join(w.l.Units, transfers), nil, 0o644))
	p := newPlatform(t, rel{}, w.priv)
	publishTool(p, w.priv, "0.1.0", restic, "0.20.0")
	return w, p
}

func publishTool(p *platform, key ed25519.PrivateKey, agent, program, named string) {
	sum := sha256.Sum256([]byte(program))
	m := []byte(fmt.Sprintf(`{"version": %q, "os": "linux", "files": {"shiso-agent-linux-amd64": {"sha256": %q, "size": 1}, "shiso-agent-helper-linux-amd64": {"sha256": %q, "size": 1}, %q: {"sha256": %q, "size": %d, "version": %q}}}`,
		agent, hex.EncodeToString(sum[:]), hex.EncodeToString(sum[:]), toolName, hex.EncodeToString(sum[:]), len(program), named))
	p.mu.Lock()
	defer p.mu.Unlock()
	p.files = map[string][]byte{"manifest.json": m, "manifest.json.sig": []byte(base64.StdEncoding.EncodeToString(ed25519.Sign(key, m))), toolName: []byte(program)}
}

func (w *world) checkAndPlace(t *testing.T, p *platform) {
	t.Helper()
	if _, err := w.stager(p).Check(context.Background()); err != nil {
		t.Fatal(err, w.logs)
	}
	w.run(w.applier())
	w.requestGone()
}

func TestRootPutsTheProgramInPlace(t *testing.T) {
	w, p := toolWorld(t)
	w.checkAndPlace(t, p)
	info, err := os.Stat(w.l.Tool)
	if err != nil || info.Mode().Perm() != 0o755 || w.read(w.l.Tool) != restic {
		t.Fatalf("%v %v\n%s", info, err, w.logs)
	}
	if calls := w.sys.callList(); calls != "" {
		t.Errorf("the services were touched: %s", calls)
	}
	// A new version that SHISO names replaces it.
	publishTool(p, w.priv, "0.1.0", "#!/bin/sh\necho 'restic 0.21.0 x'\n", "0.21.0")
	w.checkAndPlace(t, p)
	if w.read(w.l.Tool) == restic {
		t.Fatalf("not replaced\n%s", w.logs)
	}
}

func TestNothingIsPlacedThatIsNotWhatTheReleaseSays(t *testing.T) {
	_, other, _ := ed25519.GenerateKey(nil)
	for name, spoil := range map[string]func(*world, *platform){
		"signed by another key": func(_ *world, p *platform) { publishTool(p, other, "0.1.0", restic, "0.20.0") },
		"another content":       func(_ *world, p *platform) { p.files[toolName] = []byte("#!/bin/sh\necho 'restic 0.20.0 x'\n") },
		"no setup of backups":   func(w *world, _ *platform) { os.Remove(filepath.Join(w.l.Units, transfers)) },
	} {
		t.Run(name, func(t *testing.T) {
			w, p := toolWorld(t)
			if name == "an older agent release" {
				publishTool(p, w.priv, "0.0.9", restic, "0.20.0")
			} else {
				spoil(w, p)
			}
			w.stager(p).Check(context.Background())
			w.run(w.applier())
			if _, err := os.Stat(w.l.Tool); !os.IsNotExist(err) {
				t.Fatalf("placed\n%s", w.logs)
			}
		})
	}
}

func TestAProgramThatSaysAnotherVersionIsNotPlaced(t *testing.T) {
	w, p := toolWorld(t)
	publishTool(p, w.priv, "0.1.0", restic, "0.21.0")
	w.checkAndPlace(t, p)
	if _, err := os.Stat(w.l.Tool); !os.IsNotExist(err) {
		t.Fatalf("placed\n%s", w.logs)
	}
}

// Root believes its own copy: the agent's files can change after it looked.
func TestRootChecksItsOwnCopy(t *testing.T) {
	w, p := toolWorld(t)
	if _, err := w.stager(p).Check(context.Background()); err != nil {
		t.Fatal(err)
	}
	must(t, os.WriteFile(filepath.Join(w.l.StateDir, stagedDir, toolName), []byte("#!/bin/sh\necho 'restic 0.20.0 y'\n"), 0o600))
	w.run(w.applier())
	if _, err := os.Stat(w.l.Tool); !os.IsNotExist(err) {
		t.Fatalf("placed\n%s", w.logs)
	}
}

func TestATransferThatRunsKeepsItsProgram(t *testing.T) {
	w, p := toolWorld(t)
	must(t, os.WriteFile(w.l.Tool, []byte("old"), 0o755))
	held, err := parts.Hold(w.l.Tool, syscall.LOCK_SH)
	must(t, err)
	// staged before the transfer began
	held.Close()
	if _, err := w.stager(p).Check(context.Background()); err != nil {
		t.Fatal(err)
	}
	held, err = parts.Hold(w.l.Tool, syscall.LOCK_SH)
	must(t, err)
	defer held.Close()
	w.run(w.applier())
	if w.read(w.l.Tool) != "old" {
		t.Fatalf("replaced while in use\n%s", w.logs)
	}
	p.paths = nil
	w.stager(p).Check(context.Background())
	for _, path := range p.paths {
		if filepath.Base(path) == toolName {
			t.Error("downloaded again while in use")
		}
	}
}

func TestTheProgramGoesWithTheSetup(t *testing.T) {
	w, p := toolWorld(t)
	w.checkAndPlace(t, p)
	must(t, os.Remove(filepath.Join(w.l.Units, transfers)))
	p.mu.Lock()
	p.files = nil // SHISO is not needed for it
	p.mu.Unlock()
	w.checkAndPlace(t, p)
	if _, err := os.Stat(w.l.Tool); !os.IsNotExist(err) {
		t.Fatalf("stayed\n%s", w.logs)
	}
}

func TestWithoutUpdatesTheProgramStillArrivesAndNoAgent(t *testing.T) {
	w, p := toolWorld(t)
	s := w.stager(p)
	s.NoUpdates = true
	publishTool(p, w.priv, "0.1.0", restic, "0.20.0")
	if _, err := s.Check(context.Background()); err != nil {
		t.Fatal(err)
	}
	w.run(w.applier())
	if w.read(w.l.Tool) != restic {
		t.Fatalf("missing\n%s", w.logs)
	}
}
