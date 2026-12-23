package copydb

import (
	"errors"
	"io/fs"
	"os"
	"syscall"
)

// The one way to open what another user can change: the backup folder and Odoo's filestore belong to Odoo's
// user, who can swap a file for a link or a FIFO at any moment.

// ErrNotPlain is a link, a FIFO, a device, or something that was swapped while it was being opened.
var ErrNotPlain = errors.New("not a plain file or folder")

// OpenFolder opens a real folder directly inside parent, never through a link.
func OpenFolder(parent *os.Root, name string) (*os.Root, error) {
	before, err := parent.Lstat(name)
	if err != nil {
		return nil, err
	}
	if !before.IsDir() {
		return nil, ErrNotPlain
	}
	root, err := parent.OpenRoot(name)
	if err != nil {
		return nil, err
	}
	if after, err := root.Stat("."); err != nil || !os.SameFile(before, after) {
		root.Close()
		return nil, ErrNotPlain
	}
	return root, nil
}

// OpenFile opens a regular file below root for reading, not through a link and never waiting for a writer.
// What is read must come from this one opened file: the name may stand for another file a moment later.
func OpenFile(root *os.Root, name string) (*os.File, error) {
	before, err := root.Lstat(name)
	if err != nil {
		return nil, err
	}
	if !before.Mode().IsRegular() {
		return nil, ErrNotPlain
	}
	f, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	if after, err := f.Stat(); err != nil || !samePlainFile(before, after) {
		f.Close()
		return nil, ErrNotPlain
	}
	return f, nil
}

// CreateFile makes a new file below root in place of whatever has that name, and never writes through a link.
func CreateFile(root *os.Root, name string) (*os.File, error) {
	if err := root.Remove(name); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return nil, err
	}
	return root.OpenFile(name, os.O_RDWR|os.O_CREATE|os.O_EXCL, 0o660)
}

// samePlainFile: a FIFO made right after a file was deleted can get that file's number.
func samePlainFile(before, after os.FileInfo) bool {
	return after.Mode().IsRegular() && os.SameFile(before, after)
}
