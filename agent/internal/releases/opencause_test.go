package releases

import (
	"errors"
	"io/fs"
	"os"
	"testing"
)

// What the disk says about a file that is there and cannot be opened stays in the error.
func TestOpenKeepsTheCauseOfTheDisk(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(dir+"/record", nil, 0o600); err != nil {
		t.Fatal(err)
	}
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	info, err := root.Lstat("record")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(dir + "/record"); err != nil { // gone between the look and the opening
		t.Fatal(err)
	}
	_, err = Open(root, "record", info, os.Getuid())
	if !errors.Is(err, fs.ErrNotExist) || !errors.Is(err, ErrBadRelease) {
		t.Errorf("%v", err)
	}
}
