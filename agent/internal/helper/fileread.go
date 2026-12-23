package helper

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

const notAllowed = "path not allowed" // the same words for every path outside the allow-list

// fileReader serves file.read. hook is a test seam called between the steps of one read, where a
// local attacker could swap a path component; it is nil in the helper.
type fileReader struct {
	patterns []string
	hook     func(stage string)
}

// missingTarget is where a missing path would be: its deepest existing ancestor, resolved, plus the
// components below it. Those components must not exist at all (not even as a dangling link), so
// none of them can lead elsewhere, and the answer never says whether something outside the
// allow-list exists. /etc/caddy/Caddyfile without /etc/caddy is therefore "not found", not refused.
func missingTarget(p string) (string, bool) {
	for d, rest := p, ""; d != "/"; d = filepath.Dir(d) {
		if _, err := os.Lstat(d); !errors.Is(err, fs.ErrNotExist) {
			return "", false
		}
		rest = filepath.Join(filepath.Base(d), rest)
		if real, err := filepath.EvalSymlinks(filepath.Dir(d)); err == nil {
			return filepath.Join(real, rest), true
		}
	}
	return "", false
}

func (r *fileReader) matches(p string) bool {
	for _, pat := range r.patterns {
		if ok, _ := filepath.Match(pat, p); ok {
			return true
		}
	}
	return false
}

func (r *fileReader) stage(name string) {
	if r.hook != nil {
		r.hook(name)
	}
}

// read returns the file at path if its canonical form is on the allow-list.
//
//  1. Lexical: absolute, no NUL, and already clean, so `..`, `.`, `//` and a trailing slash are
//     refused outright instead of being normalised into something allowed.
//  2. EvalSymlinks resolves every link; the resolved path must match an allow-listed pattern. A
//     link inside the allow-list that points outside it, or a linked parent directory, ends here.
//  3. Lstat of the resolved path: a regular file (no device, FIFO, socket, directory).
//  4. Open with O_NOFOLLOW|O_NONBLOCK (a FIFO cannot block the helper), then judge the descriptor,
//     not the path: it must be the very file step 3 saw (same device and inode), regular, within
//     the size cap, and /proc/self/fd/N (what the kernel really opened) must equal the resolved
//     path. A component swapped for a symlink after step 2 therefore opens something else and is
//     refused by the inode and /proc checks; O_NOFOLLOW (last component only) is defence in depth.
//
// A path outside the allow-list gets the same refusal whether it exists or not.
func (r *fileReader) read(path string) ([]byte, *Error) {
	f, opened, err := r.open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	tooBig := &Error{CodeTooLarge, fmt.Sprintf("file is larger than %d bytes", MaxFileBytes)}
	if opened.Size() > MaxFileBytes {
		return nil, tooBig
	}
	data, rerr := io.ReadAll(io.LimitReader(f, MaxFileBytes+1))
	if rerr != nil {
		return nil, &Error{CodeUnavailable, "cannot read the file"}
	}
	if len(data) > MaxFileBytes {
		return nil, tooBig
	}
	return data, nil
}

// open is steps 1 to 4 above: the caller gets the judged descriptor and its stat, and closes it.
func (r *fileReader) open(path string) (*os.File, os.FileInfo, *Error) {
	refused := &Error{CodeRefused, notAllowed}
	if !filepath.IsAbs(path) || filepath.Clean(path) != path || strings.ContainsRune(path, 0) || len(path) > 4096 {
		return nil, nil, refused
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil {
		// A missing file is "not found" only where the allow-list would have allowed it.
		if target, ok := missingTarget(path); errors.Is(err, fs.ErrNotExist) && ok && r.matches(target) {
			return nil, nil, &Error{CodeNotFound, "no such file"}
		}
		return nil, nil, refused
	}
	if !r.matches(resolved) {
		return nil, nil, refused
	}
	r.stage("resolved")
	before, err := os.Lstat(resolved)
	if err != nil {
		return nil, nil, &Error{CodeNotFound, "no such file"}
	}
	if !before.Mode().IsRegular() {
		return nil, nil, &Error{CodeRefused, "not a regular file"}
	}
	r.stage("checked")
	fd, err := syscall.Open(resolved, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC|syscall.O_NOCTTY, 0)
	if err != nil {
		return nil, nil, &Error{CodeRefused, "cannot open the file safely"}
	}
	f := os.NewFile(uintptr(fd), resolved)
	changed := &Error{CodeRefused, "the file changed while it was being opened"}
	opened, err := f.Stat()
	if err != nil || !opened.Mode().IsRegular() || !os.SameFile(before, opened) {
		f.Close()
		return nil, nil, changed
	}
	if real, err := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", fd)); err != nil || real != resolved {
		f.Close()
		return nil, nil, changed
	}
	return f, opened, nil
}
