package update

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"fmt"
	"strings"
	"testing"
)

// releaseFiles is one signed manifest naming the files of both architectures, as a release built
// for amd64 and arm64 serves them (OPS-8).
func releaseFiles(version string, key ed25519.PrivateKey) map[string][]byte {
	files := map[string][]byte{
		"shiso-agent-linux-amd64":        []byte("new-good-amd64-agent"),
		"shiso-agent-helper-linux-amd64": []byte("new-helper-amd64"),
		"shiso-agent-linux-arm64":        []byte("new-good-arm64-agent"),
		"shiso-agent-helper-linux-arm64": []byte("new-helper-arm64"),
	}
	var entries []string
	for _, name := range []string{"shiso-agent-linux-amd64", "shiso-agent-helper-linux-amd64", "shiso-agent-linux-arm64", "shiso-agent-helper-linux-arm64"} {
		s := sha256.Sum256(files[name])
		entries = append(entries, fmt.Sprintf(`    %q: {"sha256": "%x", "size": %d}`, name, s, len(files[name])))
	}
	manifest := []byte(fmt.Sprintf("{\n  \"version\": %q,\n  \"os\": \"linux\",\n  \"files\": {\n%s\n  }\n}\n", version, strings.Join(entries, ",\n")))
	files["manifest.json"] = manifest
	files["manifest.json.sig"] = []byte(base64.StdEncoding.EncodeToString(ed25519.Sign(key, manifest)) + "\n")
	return files
}

func serve(t *testing.T, w *world, files map[string][]byte) *platform {
	t.Helper()
	p := newPlatform(t, rel{}, w.priv)
	p.mu.Lock()
	p.files = files
	p.mu.Unlock()
	return p
}

func TestAnArm64AgentStagesAndInstallsOnlyTheArm64Files(t *testing.T) {
	w := newWorld(t)
	p := serve(t, w, releaseFiles("0.2.0", w.priv))
	s := w.stager(p)
	s.GOARCH = "arm64"
	if staged, err := s.Check(context.Background()); err != nil || staged != "0.2.0" {
		t.Fatalf("%q %v\n%s", staged, err, w.logs)
	}
	for _, path := range p.paths {
		if strings.Contains(path, "amd64") {
			t.Fatalf("an arm64 host asked for %s", path)
		}
	}
	a := w.applier()
	a.GOARCH = "arm64"
	if res := w.run(a); res.Outcome != OutcomeCommitted {
		t.Fatalf("%+v\n%s", res, w.logs)
	}
	if got := w.read(w.l.AgentBin); got != "new-good-arm64-agent" {
		t.Fatalf("installed %q", got)
	}
	if got := w.read(w.l.HelperBin); got != "new-helper-arm64" {
		t.Fatalf("installed helper %q", got)
	}
}

func TestAnAmd64AgentStillGetsTheAmd64FilesFromACombinedRelease(t *testing.T) {
	w := newWorld(t)
	p := serve(t, w, releaseFiles("0.2.0", w.priv))
	if staged, err := w.stager(p).Check(context.Background()); err != nil || staged != "0.2.0" {
		t.Fatalf("%q %v\n%s", staged, err, w.logs)
	}
	for _, path := range p.paths {
		if strings.Contains(path, "arm64") {
			t.Fatalf("an amd64 host asked for %s", path)
		}
	}
	if res := w.run(w.applier()); res.Outcome != OutcomeCommitted || w.read(w.l.AgentBin) != "new-good-amd64-agent" {
		t.Fatalf("%+v\n%s", res, w.logs)
	}
}
