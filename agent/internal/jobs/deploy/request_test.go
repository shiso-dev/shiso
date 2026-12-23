package deploy

import (
	"os"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/release"
)

// Rule 2, the last part: the file is changed between the first look and the last.
func TestARequestThatChangesWhileItIsRead(t *testing.T) {
	defer func() { whileReading = func() {} }()
	for what, change := range map[string]func(at string){
		"longer":           func(at string) { f, _ := os.OpenFile(at, os.O_APPEND|os.O_WRONLY, 0); f.WriteString("x"); f.Close() },
		"the same length":  func(at string) { f, _ := os.OpenFile(at, os.O_WRONLY, 0); f.WriteString("x"); f.Close() },
		"a second name":    func(at string) { os.Link(at, at+"x") },
		"another in place": func(at string) { os.WriteFile(at+"x", []byte(NewCheck(id)), 0o644); os.Rename(at+"x", at) },
	} {
		dir := t.TempDir()
		at := dir + "/" + RequestFile
		root, err := os.OpenRoot(dir)
		if err != nil {
			t.Fatal(err)
		}
		defer root.Close()
		os.WriteFile(at, []byte(NewCheck(id)), 0o644)
		whileReading = func() {}
		if r, found, err := Take(root); err != nil || !found || r.ID != id {
			t.Fatalf("a good one: %v %v %v", r, found, err)
		}
		os.WriteFile(at, []byte(NewCheck(id)), 0o644)
		whileReading = func() { change(at) }
		if _, found, err := Take(root); !found || release.CodeOf(err) != "bad_request" {
			t.Errorf("%s: %v %v", what, found, err)
		}
		if _, err := os.Lstat(at); err == nil {
			t.Errorf("%s: still there", what)
		}
	}
}
