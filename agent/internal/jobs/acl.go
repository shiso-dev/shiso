package jobs

import (
	"cmp"
	"encoding/binary"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
	"github.com/shiso-dev/shiso/agent/internal/jobs/restoretest"
)

// Reading a folder of code for one more user, and nobody else: an entry in the access list of each file that not
// everybody can read already. It is done here and not with setfacl, which goes by names: the folder belongs to Odoo's
// user, who can put a link in place of a file while root works in it.

const aclName = "system.posix_acl_access"

// Tags of the entries of an access list, in the order the kernel wants them (linux/posix_acl.h).
const (
	aclOwner, aclUser, aclGroup, aclNamedGroup, aclMask, aclOther = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20

	aclVersion = 2
	aclNobody  = ^uint32(0) // the ID of an entry that names nobody
)

var (
	errNoLists     = errors.New("its disk has no access lists")
	errThroughLink = errors.New("goes through a link")
)

type aclEntry struct {
	Tag, Perm uint16
	ID        uint32
}

// withReader adds uid with the rights perm. The list has a mask from then on, which is what ls shows as the rights of the
// group: the group itself keeps what it had. A mask that is there already belongs to others, and is not opened for us.
// Ours of an earlier time goes first: chmod may have changed it since.
func withReader(list []aclEntry, uid uint32, perm uint16) ([]aclEntry, error) {
	list, _ = withoutReader(list, uid)
	list = slices.Clone(list)
	masked, group := false, uint16(0)
	for _, e := range list {
		switch e.Tag {
		case aclMask:
			if masked = true; e.Perm&perm != perm {
				return nil, errors.New("its access list has a mask that does not let the test read")
			}
		case aclGroup:
			group = e.Perm
		}
	}
	list = append(list, aclEntry{aclUser, perm, uid})
	if !masked {
		list = append(list, aclEntry{aclMask, group | perm, aclNobody})
	}
	slices.SortStableFunc(list, func(a, b aclEntry) int { return cmp.Or(cmp.Compare(a.Tag, b.Tag), cmp.Compare(a.ID, b.ID)) })
	return list, nil
}

// withoutReader is the list without uid, and without the mask when nobody else needs one: the kernel then keeps no
// list, and the file has its old mode again. chmod changes the mask and not the entry of the group, so the group keeps
// only what the mask lets through: what somebody took away since stays away. changed is false when uid was not in it.
func withoutReader(list []aclEntry, uid uint32) (left []aclEntry, changed bool) {
	left = slices.DeleteFunc(slices.Clone(list), func(e aclEntry) bool { return e.Tag == aclUser && e.ID == uid })
	if len(left) == len(list) {
		return list, false
	}
	if !slices.ContainsFunc(left, func(e aclEntry) bool { return e.Tag == aclUser || e.Tag == aclNamedGroup }) {
		if i := slices.IndexFunc(left, func(e aclEntry) bool { return e.Tag == aclMask }); i >= 0 {
			mask := left[i].Perm
			left = slices.Delete(left, i, i+1)
			for i := range left {
				if left[i].Tag == aclGroup {
					left[i].Perm &= mask
				}
			}
		}
	}
	return left, true
}

func getACL(f *os.File) ([]aclEntry, error) {
	raw := make([]byte, 64<<10) // the kernel's largest
	n, err := unix.Fgetxattr(int(f.Fd()), aclName, raw)
	if errors.Is(err, unix.ENODATA) {
		info, err := f.Stat()
		if err != nil {
			return nil, err
		}
		mode := uint16(info.Mode().Perm())
		return []aclEntry{{aclOwner, mode >> 6 & 7, aclNobody}, {aclGroup, mode >> 3 & 7, aclNobody}, {aclOther, mode & 7, aclNobody}}, nil
	}
	if errors.Is(err, unix.EOPNOTSUPP) {
		return nil, errNoLists
	}
	if err != nil {
		return nil, err
	}
	if n < 4 || (n-4)%8 != 0 || binary.LittleEndian.Uint32(raw) != aclVersion {
		return nil, errors.New("its access list has an unknown form")
	}
	list := make([]aclEntry, (n-4)/8)
	_, err = binary.Decode(raw[4:n], binary.LittleEndian, list)
	return list, err
}

func setACL(f *os.File, list []aclEntry) error {
	raw := binary.LittleEndian.AppendUint32(nil, aclVersion)
	raw, err := binary.Append(raw, binary.LittleEndian, list)
	if err != nil {
		return err
	}
	return unix.Fsetxattr(int(f.Fd()), aclName, raw, 0)
}

// listWrite is asked about one file: the access list it has, and the one that it should have.
type listWrite func(path string, f *os.File, was, list []aclEntry) error

// stored writes the list when it is another one.
func stored(path string, f *os.File, was, list []aclEntry) error {
	if slices.Equal(was, list) {
		return nil
	}
	if err := setACL(f, list); err != nil {
		return fmt.Errorf("%s cannot be opened for the test: %w", path, err)
	}
	return nil
}

// share gives write every file below folder that not everybody can read, except the paths that stay closed: with it
// the list that lets uid read it.
func share(folder string, uid uint32, closed []string, write listWrite) error {
	return eachFile(folder, func(path string, f *os.File, info fs.FileInfo) error {
		if slices.Contains(closed, path) {
			return nil
		}
		need := uint16(4)
		if info.IsDir() || info.Mode()&0o100 != 0 {
			need = 5
		}
		if uint16(info.Mode())&need == need {
			return nil
		}
		was, err := getACL(f)
		var list []aclEntry
		if err == nil {
			list, err = withReader(was, uid, need)
		}
		if err != nil {
			return fmt.Errorf("%s cannot be opened for the test: %w", path, err)
		}
		return write(path, f, was, list)
	})
}

// unshare gives write every file that share gave something, with the list without it. A folder that is gone has
// nothing to take away.
func unshare(folder string, uid uint32, write listWrite) error {
	err := eachFile(folder, func(path string, f *os.File, _ fs.FileInfo) error {
		list, err := getACL(f)
		if errors.Is(err, errNoLists) {
			return nil
		}
		if err != nil {
			return fmt.Errorf("%s: %w", path, err)
		}
		if left, changed := withoutReader(list, uid); changed {
			return write(path, f, list, left)
		}
		return nil
	})
	return gone(err)
}

// eachFile opens every folder and plain file of the code in path, and path itself, and never through a link.
func eachFile(path string, do func(path string, f *os.File, info fs.FileInfo) error) error {
	parent, err := os.OpenRoot(filepath.Dir(path))
	if err != nil {
		return err
	}
	defer parent.Close()
	f, err := parent.Open(".")
	if err != nil {
		return err
	}
	defer f.Close()
	if at, err := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", f.Fd())); err != nil || at != filepath.Dir(path) {
		return fmt.Errorf("the way to %s %w", path, errThroughLink)
	}
	return eachBelow(parent, filepath.Base(path), path, do)
}

func eachBelow(parent *os.Root, name, path string, do func(string, *os.File, fs.FileInfo) error) error {
	info, err := parent.Lstat(name)
	if err != nil {
		return err
	}
	if info.Mode().IsRegular() {
		f, err := copydb.OpenFile(parent, name)
		if err != nil {
			return err
		}
		defer f.Close()
		return do(path, f, info)
	}
	if !info.IsDir() {
		return nil
	}
	folder, err := copydb.OpenFolder(parent, name)
	if err != nil {
		return err
	}
	defer folder.Close()
	f, err := folder.Open(".")
	if err != nil {
		return err
	}
	defer f.Close()
	if err := do(path, f, info); err != nil {
		return err
	}
	names, err := f.Readdirnames(-1)
	f.Close() // not one open file more for every level
	if err != nil {
		return err
	}
	for _, n := range names {
		if restoretest.NotCode(n) {
			continue
		}
		if err := gone(eachBelow(folder, n, filepath.Join(path, n), do)); err != nil {
			return err
		}
	}
	return nil
}
