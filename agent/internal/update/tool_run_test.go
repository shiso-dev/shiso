package update

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Root asks the program for its version only after it compared its own copy with the signed list.
func TestAWrongFileIsNeverRun(t *testing.T) {
	w, p := toolWorld(t)
	ran := filepath.Join(t.TempDir(), "ran")
	wrong := "#!/bin/sh\ntouch '" + ran + "'\necho 'restic 0.20.0 x'\n"
	good := restic + "#" + strings.Repeat("x", len(wrong)) + "\n"
	wrong += "#" + strings.Repeat("x", len(good)-len(wrong)-2) + "\n" // the same size: only the sum tells
	publishTool(p, w.priv, "0.1.0", good, "0.20.0")
	if _, err := w.stager(p).Check(context.Background()); err != nil {
		t.Fatal(err)
	}
	must(t, os.WriteFile(filepath.Join(w.l.StateDir, stagedDir, toolName), []byte(wrong), 0o600))
	w.run(w.applier())
	if _, err := os.Stat(ran); !os.IsNotExist(err) {
		t.Fatalf("the wrong file was run\n%s", w.logs)
	}
	if _, err := os.Stat(w.l.Tool); !os.IsNotExist(err) {
		t.Fatalf("placed\n%s", w.logs)
	}
}
