// Package releases reads the releases of one environment. The place job makes each in one rename; everybody else
// only reads:
//
//	releases/<name>/release.json   its record, 0600, written before the rename: a release without one is not finished
//	releases/<name>/code/          the files of the commit
//	releases/<name>/python/        the packages, empty without any
package releases

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"syscall"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

var ErrBadRelease = &release.Refusal{Code: "bad_release", Msg: "the release is not as it was placed"}

const maxRecord = 1 << 20

// Record is what the place job found out about a release from its own copy. Every field is always written.
type Record struct {
	Version       int                   `json:"version"`
	Name          string                `json:"name"`
	Commit        string                `json:"commit"`
	ContentNumber string                `json:"content_number"` // of code/
	PythonNumber  *string               `json:"python_number"`  // of python/; null exactly when there are no packages
	Packages      []statement.Package   `json:"packages"`
	Enterprise    *statement.Enterprise `json:"enterprise"`
}

// Text is the one way to write a record.
func (r Record) Text() string {
	b, _ := json.Marshal(r) // strings, a number and lists of them always marshal
	return string(b) + "\n"
}

// Valid says whether every value has the form that an order can name.
func (r Record) Valid() bool {
	return r.Version == 1 && (r.PythonNumber != nil) == (len(r.Packages) > 0) &&
		(r.PythonNumber == nil || statement.ValidNumber(*r.PythonNumber)) &&
		statement.ValidRelease(r.Name, r.Commit, r.ContentNumber, r.Packages, r.Enterprise)
}

func refuse(format string, args ...any) error {
	return fmt.Errorf("%w: %s", ErrBadRelease, fmt.Sprintf(format, args...))
}

// Find reads the record of a finished release, in which, and on the way to which, only uid can write.
func Find(env *os.Root, name string, uid int) (Record, error) {
	folder, r, err := find(env, name, uid)
	if err == nil {
		folder.Close()
	}
	return r, err
}

// Check is Find, and calculates the numbers of the files again. It ends with ctx, also inside a large file.
func Check(ctx context.Context, env *os.Root, name string, uid int) (Record, error) {
	if err := ctx.Err(); err != nil {
		return Record{}, err
	}
	folder, r, err := find(env, name, uid)
	if err != nil {
		return Record{}, err
	}
	defer folder.Close()
	if err := numbered(ctx, folder, "code", &r.ContentNumber, uid); err != nil {
		return Record{}, err
	}
	return r, numbered(ctx, folder, "python", r.PythonNumber, uid)
}

func find(env *os.Root, name string, uid int) (*os.Root, Record, error) {
	if !statement.ValidName(name) {
		return nil, Record{}, refuse("%q is not the name of one", name)
	}
	all, err := Below(env, "releases", uid)
	if err != nil {
		return nil, Record{}, err
	}
	defer all.Close()
	folder, err := Below(all, name, uid)
	if err != nil {
		return nil, Record{}, err
	}
	raw, err := readRecord(folder, uid)
	var r Record
	if err == nil && (json.Unmarshal(raw, &r) != nil || !bytes.Equal([]byte(r.Text()), raw) || r.Name != name || !r.Valid()) {
		err = refuse("the record of %s does not have its form", name)
	}
	if err != nil {
		folder.Close()
		return nil, Record{}, err
	}
	return folder, r, nil
}

func readRecord(folder *os.Root, uid int) ([]byte, error) {
	info, err := folder.Lstat("release.json")
	if err != nil {
		return nil, refuse("it is not finished: %v", err)
	}
	if !info.Mode().IsRegular() {
		return nil, refuse("release.json is not a file")
	}
	f, err := Open(folder, "release.json", info, uid)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	raw, err := io.ReadAll(io.LimitReader(f, maxRecord+1))
	if err != nil || len(raw) > maxRecord {
		return nil, refuse("release.json cannot be read, or is too large")
	}
	return raw, nil
}

func numbered(ctx context.Context, folder *os.Root, part string, want *string, uid int) error {
	dir, err := Below(folder, part, uid)
	if err != nil {
		return err
	}
	defer dir.Close()
	if want == nil {
		if entries, err := list(dir); err != nil || len(entries) > 0 {
			return refuse("%s/ holds files that its record does not name", part)
		}
		return nil
	}
	files, err := read(ctx, dir, "", uid, nil)
	if err != nil {
		return err
	}
	if got, err := statement.ContentNumber(files); err != nil || got != *want {
		return refuse("the files in %s/ are not those that were placed", part)
	}
	return nil
}

// Read lists all files below a folder as the content number wants them. What the number cannot see it refuses:
// another owner, somebody else who may write, setuid and the like, a file with a second name, an empty folder and
// everything that is no file, folder or link.
func Read(dir *os.Root, uid int) ([]statement.File, error) {
	return read(context.Background(), dir, "", uid, nil)
}

func read(ctx context.Context, dir *os.Root, at string, uid int, files []statement.File) ([]statement.File, error) {
	entries, err := list(dir)
	if err != nil {
		return nil, refuse("%q: %v", at, err)
	}
	if len(entries) == 0 {
		return nil, refuse("the folder %q is empty", at)
	}
	for _, e := range entries {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		name := e.Name()
		full := path.Join(at, name)
		info, err := dir.Lstat(name)
		if err != nil {
			return nil, refuse("%q: %v", full, err)
		}
		file := statement.File{Path: full, Type: "file"}
		switch info.Mode().Type() {
		case os.ModeDir:
			sub, err := Below(dir, name, uid)
			if err != nil {
				return nil, err
			}
			files, err = read(ctx, sub, full, uid, files)
			sub.Close()
			if err != nil {
				return nil, err
			}
			continue
		case os.ModeSymlink:
			file.Type = "link"
			target, err := dir.Readlink(name)
			if err != nil || !Owned(info, uid) {
				return nil, refuse("the link %q", full)
			}
			sum := sha256.Sum256([]byte(target))
			file.SHA256 = hex.EncodeToString(sum[:])
		case 0:
			if info.Mode()&0o100 != 0 {
				file.Type = "program"
			}
			if file.SHA256, err = hash(ctx, dir, name, info, uid); err != nil {
				return nil, err
			}
		default:
			return nil, refuse("%q is no file, folder or link", full)
		}
		files = append(files, file)
	}
	return files, nil
}

func list(dir *os.Root) ([]os.DirEntry, error) {
	f, err := dir.Open(".")
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return f.ReadDir(-1)
}

func hash(ctx context.Context, dir *os.Root, name string, info os.FileInfo, uid int) (string, error) {
	f, err := Open(dir, name, info, uid)
	if err != nil {
		return "", err
	}
	defer f.Close()
	sum := sha256.New()
	if _, err := io.Copy(sum, Until(ctx, f)); err != nil {
		if ctx.Err() != nil {
			return "", ctx.Err()
		}
		return "", refuse("%q: %v", name, err)
	}
	return hex.EncodeToString(sum.Sum(nil)), nil
}

// Until reads from r as long as ctx has not ended. It hides what r could copy by itself, past that look.
func Until(ctx context.Context, r io.Reader) io.Reader { return until{ctx, r} }

type until struct {
	ctx context.Context
	r   io.Reader
}

func (u until) Read(p []byte) (int, error) {
	if err := u.ctx.Err(); err != nil {
		return 0, err
	}
	return u.r.Read(p)
}

// Open gives a file of uid's, with one name, through the handle that was looked at.
func Open(dir *os.Root, name string, info os.FileInfo, uid int) (*os.File, error) {
	f, err := dir.OpenFile(name, os.O_RDONLY|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrBadRelease, err) // the cause stays: a disk can give the file later
	}
	now, err := f.Stat()
	if err != nil || !os.SameFile(info, now) || !now.Mode().IsRegular() || !Owned(now, uid) {
		f.Close()
		return nil, refuse("%q belongs to somebody else, others can write it, or it has a second name", name)
	}
	return f, nil
}

// Below opens a folder of uid's below another one; a link is not followed.
func Below(dir *os.Root, name string, uid int) (*os.Root, error) {
	info, err := dir.Lstat(name)
	if err != nil {
		return nil, refuse("%v", err)
	}
	if !info.IsDir() {
		return nil, refuse("%q is not a folder", name)
	}
	sub, err := dir.OpenRoot(name)
	if err != nil {
		return nil, refuse("%v", err)
	}
	now, err := sub.Stat(".")
	if err != nil || !os.SameFile(info, now) || !Owned(now, uid) {
		return nil, errors.Join(refuse("the folder %q belongs to somebody else, or others can write there", name), sub.Close())
	}
	return sub, nil
}

// Owned: only uid can change it. A folder has more than one name by nature, and the mode of a link says nothing.
func Owned(info os.FileInfo, uid int) bool {
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int(st.Uid) != uid || !info.IsDir() && st.Nlink != 1 {
		return false
	}
	return info.Mode()&os.ModeSymlink != 0 || info.Mode()&(os.ModeSetuid|os.ModeSetgid|os.ModeSticky|0o022) == 0
}
