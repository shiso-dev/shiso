package transfer

import (
	"crypto/rand"
	"io"
	"os"
	"path"
	"slices"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"
)

// own is the environment's folder below a destination's folder, which the setup makes for its user alone: a folder
// destination can be shared by several environments, and none reads another's stores.
func (q Request) own() string {
	return path.Join(q.Folder, "e"+strconv.FormatInt(q.Environment, 10))
}

// testFolder writes into a folder of the server's own list. The folder is opened one part at a time, following no link,
// and everything after that happens in what was opened: swapping a name afterwards leads nowhere.
func (j Job) testFolder(q Request) error {
	allowed, err := j.List.Folders(q.Environment)
	if err != nil || !slices.Contains(allowed, q.Folder) {
		return &failure{word: notAllowed}
	}
	dir, err := j.open(q.own())
	if err != nil {
		return err
	}
	defer unix.Close(dir)
	if j.opened != nil {
		j.opened()
	}
	return writeAndRemove(dir)
}

// open gives the folder's descriptor. Only Owner may write any of its parents, or somebody else could put another
// folder in its place.
func (j Job) open(folder string) (int, error) {
	unsafe := &failure{word: folderUnsafe}
	const flags = unix.O_PATH | unix.O_DIRECTORY | unix.O_NOFOLLOW | unix.O_CLOEXEC
	dir, err := unix.Open(j.Base, flags, 0)
	if err != nil {
		return -1, unsafe
	}
	parts := strings.Split(strings.TrimPrefix(folder, "/"), "/")
	for i := 0; ; i++ {
		var st unix.Stat_t
		last := i == len(parts)
		if unix.Fstat(dir, &st) != nil || !last && (st.Uid != j.Owner || st.Mode&0o022 != 0) || last && st.Mode&0o002 != 0 {
			unix.Close(dir)
			return -1, unsafe
		}
		if last {
			return dir, nil
		}
		next, err := unix.Openat(dir, parts[i], flags, 0)
		unix.Close(dir)
		if err != nil {
			return -1, unsafe
		}
		dir = next
	}
}

func writeAndRemove(dir int) (err error) {
	file, data := name(), []byte(rand.Text())
	fd, err := unix.Openat(dir, file, unix.O_WRONLY|unix.O_CREAT|unix.O_EXCL|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return &failure{word: cannotWrite}
	}
	out := os.NewFile(uintptr(fd), file)
	defer func() {
		if unix.Unlinkat(dir, file, 0) != nil && err == nil {
			err = &failure{word: notRemoved}
		}
	}()
	_, werr := out.Write(data)
	serr := out.Sync()
	if cerr := out.Close(); werr != nil || serr != nil || cerr != nil {
		return &failure{word: cannotWrite}
	}
	fd, err = unix.Openat(dir, file, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return &failure{word: otherContent}
	}
	in := os.NewFile(uintptr(fd), file)
	defer in.Close()
	if found, err := io.ReadAll(io.LimitReader(in, int64(len(data))+1)); err != nil || string(found) != string(data) {
		return &failure{word: otherContent}
	}
	return nil
}
