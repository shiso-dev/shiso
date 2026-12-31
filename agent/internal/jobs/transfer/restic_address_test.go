package transfer

import (
	"encoding/json"
	"os"
	"testing"
)

// The same cases hold SHISO's own reading of a store (platform/backup/tests/test_look.py).
func TestResticAddress(t *testing.T) {
	text, err := os.ReadFile("testdata/restic_addresses.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct{ Folder, Escaped string }
	if err := json.Unmarshal(text, &cases); err != nil || len(cases) == 0 {
		t.Fatal("no cases:", err)
	}
	for _, one := range cases {
		c := &client{host: "s3.example.com", bucket: "backups", folder: one.Folder}
		if got, want := c.resticAddress("store"), "s3:https://s3.example.com/backups/"+one.Escaped+"/store"; got != want {
			t.Errorf("%q: %s, not %s", one.Folder, got, want)
		}
	}
}
