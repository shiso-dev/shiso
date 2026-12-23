package release

import (
	"crypto/sha256"
	"encoding/hex"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

// The flags of `manage.py build_agent_dist`, which is what builds a release (decision 0034).
func buildFlags(out, pkg string) []string {
	return []string{
		"build", "-trimpath", "-buildvcs=false", "-ldflags",
		"-buildid= -X main.version=0.9.9 -X github.com/shiso-dev/shiso/agent/internal/release.PublicKey=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
		"-o", out, pkg,
	}
}

// `go test` puts its own toolchain first on PATH.
func goTool() string {
	path, _ := exec.LookPath("go")
	return path
}

// copyModule copies the agent module to a new directory, so that the second build runs from
// another path (which -trimpath must make irrelevant).
func copyModule(t *testing.T) string {
	t.Helper()
	dst := filepath.Join(t.TempDir(), "elsewhere", "agent")
	err := filepath.WalkDir("../..", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel("../..", path)
		if d.IsDir() {
			return os.MkdirAll(filepath.Join(dst, rel), 0o755)
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		return os.WriteFile(filepath.Join(dst, rel), data, 0o644)
	})
	if err != nil {
		t.Fatal(err)
	}
	return dst
}

func buildOnce(t *testing.T, src, pkg, cache string) string {
	t.Helper()
	out := filepath.Join(t.TempDir(), filepath.Base(pkg))
	cmd := exec.Command(goTool(), buildFlags(out, pkg)...)
	cmd.Dir = src
	cmd.Env = append(os.Environ(), "CGO_ENABLED=0", "GOOS=linux", "GOARCH=amd64", "GOCACHE="+cache)
	if msg, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("go build %s: %v\n%s", pkg, err, msg)
	}
	raw, err := os.ReadFile(out)
	if err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

// Two builds of the same source give the same bytes, from different directories and different
// build caches (the second compiles everything from scratch): the claim "CI built this" can be
// checked by anyone with the source and the toolchain.
func TestTheBuildIsReproducible(t *testing.T) {
	if testing.Short() {
		t.Skip("compiles the agent twice")
	}
	if _, err := os.Stat(goTool()); err != nil {
		t.Skip("no go toolchain on PATH")
	}
	warm := os.Getenv("GOCACHE")
	if warm == "" {
		out, _ := exec.Command(goTool(), "env", "GOCACHE").Output()
		warm = string(out[:max(len(out)-1, 0)])
	}
	elsewhere := copyModule(t)
	for _, pkg := range []string{"./cmd/shiso-agent", "./cmd/shiso-agent-helper"} {
		first := buildOnce(t, "../..", pkg, warm)
		second := buildOnce(t, elsewhere, pkg, t.TempDir())
		if first != second {
			t.Errorf("%s: two builds differ: %s and %s", pkg, first, second)
		}
		t.Logf("%s sha256 %s (twice, from two directories)", pkg, first)
	}
}
