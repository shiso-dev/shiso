package backup

import (
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

// openFilestore opens the folder of one database, at path under data, a folder only root can change. The
// folders below that belong to Odoo's user, who can put a link there at any time, to another client's
// files too: each must be a real folder, and stay the one that was looked at.
func openFilestore(data, path string) (*os.Root, error) {
	root, err := os.OpenRoot(data)
	for _, name := range strings.Split(path, "/") {
		if err != nil {
			return nil, err
		}
		parent := root
		root, err = copydb.OpenFolder(parent, name)
		parent.Close()
	}
	return root, err
}

// openStored opens one attachment file for reading. The name comes from the database and is not
// trusted: only a regular file at exactly that place opens, through no link. gc is true when Odoo
// 20's cleanup has the file set aside as <name>.gc, which is where it renames it before deleting it.
func openStored(root *os.Root, name string) (f *os.File, gc bool, err error) {
	if !copydb.StoreName.MatchString(name) {
		return nil, false, copydb.ErrNotPlain
	}
	if dir, err := root.Lstat(filepath.Dir(name)); err != nil {
		return nil, false, err
	} else if !dir.IsDir() {
		return nil, false, copydb.ErrNotPlain
	}
	// The name twice: the cleanup may put the file back between the two looks.
	for _, try := range []string{name, name + ".gc", name} {
		if f, err = copydb.OpenFile(root, try); !errors.Is(err, fs.ErrNotExist) {
			return f, try != name, err
		}
	}
	return nil, false, err
}

// source reads a file, stops when the job does, and remembers a read error, which is about Odoo's
// files and not about the backup folder.
type source struct {
	ctx context.Context
	f   *os.File
	err error
}

func (s *source) Read(p []byte) (int, error) {
	if err := s.ctx.Err(); err != nil {
		return 0, err
	}
	n, err := s.f.Read(p)
	if err != nil && err != io.EOF {
		s.err = err
	}
	return n, err
}

// copied is what one copy found while reading.
type copied struct {
	copydb.Sum
	gc bool
}

// copyFile copies one attachment to dst below dir and hashes it on the way. Odoo's user can make the file larger at any
// time, so there must be room for it as it is now, and one byte more than that is enough to see that it grew.
func copyFile(ctx context.Context, root *os.Root, name string, dir *os.Root, dst string, roomFor func(size int64) error) (copied, error) {
	f, gc, err := openStored(root, name)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return copied{}, fs.ErrNotExist
	case errors.Is(err, copydb.ErrNotPlain):
		return copied{}, err
	case err != nil:
		return copied{}, &copydb.Error{Code: "files_unreadable", Detail: err.Error(), Files: []copydb.Problem{{Name: name, Problem: "unreadable"}}}
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return copied{}, &copydb.Error{Code: "files_unreadable", Detail: err.Error()}
	}
	if err := roomFor(info.Size()); err != nil {
		return copied{}, err
	}
	if err := dir.MkdirAll(filepath.Dir(dst), 0o770); err != nil {
		return copied{}, copydb.FolderError(err)
	}
	out, err := copydb.CreateFile(dir, dst)
	if err != nil {
		return copied{}, copydb.FolderError(err)
	}
	src := &source{ctx: ctx, f: f}
	h1, h256 := sha1.New(), sha256.New()
	n, err := io.Copy(io.MultiWriter(out, h1, h256), io.LimitReader(src, info.Size()+1))
	if closed := out.Close(); err == nil {
		err = closed
	}
	switch {
	case ctx.Err() != nil:
		return copied{}, ctx.Err()
	case src.err != nil:
		return copied{}, &copydb.Error{Code: "files_unreadable", Detail: src.err.Error(), Files: []copydb.Problem{{Name: name, Problem: "unreadable"}}}
	case err != nil:
		return copied{}, copydb.FolderError(err)
	}
	return copied{copydb.Sum{Size: n, SHA1: hex.EncodeToString(h1.Sum(nil)), SHA256: hex.EncodeToString(h256.Sum(nil))}, gc}, nil
}

// keepFree is the part of the disk a backup leaves alone: the folder is often on Odoo's own disk.
const keepFree = 10 // one part in ten

func fits(need, free, total uint64) bool {
	reserve := total / keepFree
	return free >= reserve && need <= free-reserve
}

// room is bytes and inodes: a disk is also full when it can hold no more files.
type room struct{ bytes, files uint64 }

// plus stops at the largest number: Odoo's user can give a file any size.
func (r room) plus(o room) room {
	add := func(a, b uint64) uint64 { return a + min(b, math.MaxUint64-a) }
	return room{add(r.bytes, o.bytes), add(r.files, o.files)}
}

func (r room) fits(free, total room) bool {
	return fits(r.bytes, free.bytes, total.bytes) && (total.files == 0 || fits(r.files, free.files, total.files)) // Btrfs counts none
}

func (j *Job) room() (free, total room, err error) {
	var s syscall.Statfs_t
	if err := syscall.Statfs(j.Folder, &s); err != nil {
		return room{}, room{}, err
	}
	free.files, total.files = s.Ffree, s.Files
	free.bytes, total.bytes, err = j.disk(j.Folder)
	return free, total, err
}

func (j *Job) roomFor(size int64) error {
	free, total, err := j.room()
	if err != nil {
		return copydb.FolderError(err)
	}
	if !(room{uint64(size), 1}).fits(free, total) {
		return &copydb.Error{Code: "storage_full"}
	}
	return nil
}

func diskSpace(path string) (free, total uint64, err error) {
	var s syscall.Statfs_t
	if err := syscall.Statfs(path, &s); err != nil {
		return 0, 0, err
	}
	return s.Bavail * uint64(s.Bsize), s.Blocks * uint64(s.Bsize), nil
}
