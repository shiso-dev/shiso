package update

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"syscall"
)

// The root side reads and writes the agent's state directory, where the agent (or whoever
// compromised it) can plant symbolic links, FIFOs and swapped directories. os.Root keeps every
// operation inside the state directory; O_NOFOLLOW refuses a link as the last component, O_NONBLOCK
// keeps a FIFO from hanging the open, and the opened descriptor is judged, not the path.

// openRegular opens name below root for reading and requires a regular file of at most limit bytes.
func openRegular(root *os.Root, name string, limit int64) (*os.File, int64, error) {
	f, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, 0, err
	}
	fi, err := f.Stat()
	if err == nil && !fi.Mode().IsRegular() {
		err = fmt.Errorf("%s is not a regular file", name)
	}
	if err == nil && fi.Size() > limit {
		err = fmt.Errorf("%s has %d bytes, more than the %d allowed", name, fi.Size(), limit)
	}
	if err != nil {
		f.Close()
		return nil, 0, err
	}
	return f, fi.Size(), nil
}

// copyIn copies the regular file name (below root) to dst, a path in a root-only directory. dst
// is created fresh (mode 0600) and synced.
func copyIn(root *os.Root, name, dst string, limit int64) error {
	src, _, err := openRegular(root, name, limit)
	if err != nil {
		return err
	}
	defer src.Close()
	return writeNew(dst, io.LimitReader(src, limit+1), 0o600, limit)
}

// writeNew creates dst exclusively (it is removed first), writes at most limit bytes from r,
// syncs, and closes. More than limit bytes is an error and leaves nothing behind.
func writeNew(dst string, r io.Reader, mode os.FileMode, limit int64) (err error) {
	if err := os.Remove(dst); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	f, err := os.OpenFile(dst, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, mode)
	if err != nil {
		return err
	}
	defer func() {
		if err != nil {
			f.Close()
			os.Remove(dst)
		}
	}()
	n, err := io.Copy(f, r)
	if err != nil {
		return err
	}
	if n > limit {
		return fmt.Errorf("%s: more than %d bytes", filepath.Base(dst), limit)
	}
	if err = f.Chmod(mode); err != nil {
		return err
	}
	if err = f.Sync(); err != nil {
		return err
	}
	return f.Close()
}

func syncDir(path string) error {
	d, err := os.Open(path)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

// putRoot writes data to name below root: a fresh temporary file renamed over any existing entry
// (a planted link is replaced, never followed).
func putRoot(root *os.Root, name string, data []byte, mode os.FileMode) error {
	tmp := name + ".tmp"
	if err := root.Remove(tmp); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	f, err := root.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, mode)
	if err != nil {
		return err
	}
	// The mode is chmod-ed explicitly: the updater unit has UMask=0077, which would leave the files the
	// agent must read (probation.json, last-update.json) unreadable to it.
	if err = f.Chmod(mode); err == nil {
		_, err = f.Write(data)
	}
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		root.Remove(tmp)
		return err
	}
	return root.Rename(tmp, name)
}

// removeRoot removes name below root, ignoring a missing entry or any other failure: a leftover
// is overwritten by the next run.
func removeRoot(root *os.Root, name string) { _ = root.Remove(name) }
