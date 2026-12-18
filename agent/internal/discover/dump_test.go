package discover

import (
	"context"
	"os"
	"path/filepath"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
)

// With SHISO_DUMP_DISCOVER=<dir> this writes the outputs of the four observations on the fake F1 to F6
// hosts as <host>-<type>.json: sample documents for the schemas and for the platform's ingestion tests.
func TestDumpOutputsForTheSchemas(t *testing.T) {
	dir := os.Getenv("SHISO_DUMP_DISCOVER")
	if dir == "" {
		t.Skip("set SHISO_DUMP_DISCOVER=<dir> to write the sample outputs")
	}
	os.MkdirAll(dir, 0o755)
	hosts := map[string]*fakeHost{"debian": debianHost(t), "ubuntu": ubuntuHost(t), "compose": composeHost(t)}
	for name, h := range hosts {
		for task, f := range map[string]func(context.Context, Env) (M, error){"systemd": Systemd, "compose": Compose, "odoo_files": OdooFiles, "edge": Edge} {
			b, err := canonicaljson.Marshal(run(t, f, h.env()))
			if err != nil {
				t.Fatal(err)
			}
			os.WriteFile(filepath.Join(dir, name+"-"+task+".json"), b, 0o644)
		}
	}
}
