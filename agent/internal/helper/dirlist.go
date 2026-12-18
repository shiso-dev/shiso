package helper

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
)

// MaxListEntries is the most entries a dir.list or systemd.list reply carries; Count says how many
// there were.
const MaxListEntries = 4096

// DirEntry is one name in a directory: metadata only, never content. Type is "file", "dir",
// "symlink" or "other"; a symlink is reported as a symlink and is not followed. Size is set for
// regular files; Mtime is seconds since the Unix epoch.
type DirEntry struct {
	Name  string `json:"name"`
	Type  string `json:"type"`
	Size  int64  `json:"size,omitempty"`
	Mtime int64  `json:"mtime"`
}

// dirLister serves dir.list. A directory is listable when its canonical path matches the directory
// part of an allow-list pattern that stands for a family of files (a glob in the file name or in the
// directory part). A pattern that names one file (/etc/crontab) lists nothing, so allowing a file in
// /etc never allows listing /etc. hook is a test seam, as in fileReader.
type dirLister struct {
	patterns []string // directory patterns, from dirPatterns
	hook     func(stage string)
}

const globChars = `*?[\`

// dirPatterns derives the listable directory patterns from the file allow-list.
func dirPatterns(allow []string) []string {
	var out []string
	for _, p := range allow {
		if d := filepath.Dir(p); strings.ContainsAny(filepath.Base(p), globChars) || strings.ContainsAny(d, globChars) {
			out = append(out, d)
		}
	}
	return out
}

func (l *dirLister) matches(p string) bool {
	for _, pat := range l.patterns {
		if ok, _ := filepath.Match(pat, p); ok {
			return true
		}
	}
	return false
}

func (l *dirLister) stage(name string) {
	if l.hook != nil {
		l.hook(name)
	}
}

// list returns the entries of the directory at path, sorted by name and cut at MaxListEntries, and
// the number of entries the directory has. The checks are those of file.read: a clean absolute path,
// every symlink resolved before the allow-list is consulted, then the opened descriptor judged
// (same device and inode as the directory just checked, /proc/self/fd/N equal to the resolved path)
// so a component swapped for a link after the check opens the wrong directory and is refused.
func (l *dirLister) list(path string) ([]DirEntry, int, *Error) {
	refused := &Error{CodeRefused, notAllowed}
	if !filepath.IsAbs(path) || filepath.Clean(path) != path || strings.ContainsRune(path, 0) || len(path) > 4096 {
		return nil, 0, refused
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil {
		if target, ok := missingTarget(path); errors.Is(err, fs.ErrNotExist) && ok && l.matches(target) {
			return nil, 0, &Error{CodeNotFound, "no such directory"}
		}
		return nil, 0, refused
	}
	if !l.matches(resolved) {
		return nil, 0, refused
	}
	l.stage("resolved")
	before, err := os.Lstat(resolved)
	if err != nil {
		return nil, 0, &Error{CodeNotFound, "no such directory"}
	}
	if !before.IsDir() {
		return nil, 0, &Error{CodeRefused, "not a directory"}
	}
	l.stage("checked")
	fd, err := syscall.Open(resolved, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC|syscall.O_NOCTTY, 0)
	if err != nil {
		return nil, 0, &Error{CodeRefused, "cannot open the directory safely"}
	}
	f := os.NewFile(uintptr(fd), resolved)
	defer f.Close()
	opened, err := f.Stat()
	if err != nil || !opened.IsDir() || !os.SameFile(before, opened) {
		return nil, 0, &Error{CodeRefused, "the directory changed while it was being opened"}
	}
	if real, err := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", fd)); err != nil || real != resolved {
		return nil, 0, &Error{CodeRefused, "the directory changed while it was being opened"}
	}
	names, err := f.ReadDir(-1)
	if err != nil {
		return nil, 0, &Error{CodeUnavailable, "cannot read the directory"}
	}
	slices.SortFunc(names, func(a, b fs.DirEntry) int { return strings.Compare(a.Name(), b.Name()) })
	count := len(names)
	if len(names) > MaxListEntries {
		names = names[:MaxListEntries]
	}
	out := make([]DirEntry, 0, len(names))
	for _, n := range names {
		e := DirEntry{Name: n.Name(), Type: "other"}
		switch m := n.Type(); {
		case m.IsRegular():
			e.Type = "file"
		case m.IsDir():
			e.Type = "dir"
		case m&fs.ModeSymlink != 0:
			e.Type = "symlink"
		}
		if info, err := n.Info(); err == nil { // lstat: a link is never followed
			e.Mtime = info.ModTime().Unix()
			if e.Type == "file" {
				e.Size = info.Size()
			}
		}
		out = append(out, e)
	}
	return out, count, nil
}
