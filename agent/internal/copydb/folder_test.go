package copydb

import (
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

// Whoever owns a backup folder can put anything in it at any time.
func TestReadersTakeOnlyPlainFiles(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "20260101T000000Z-aaaaaaaa")
	os.MkdirAll(dir, 0o755)
	manifest := filepath.Join(dir, ManifestFile)
	check := func(what string) {
		t.Helper()
		done := make(chan error, 1)
		go func() { _, err := Check(context.Background(), dir, "x", dir); done <- err }()
		select {
		case err := <-done:
			if code(err) != "check_failed" {
				t.Errorf("%s: %v", what, err)
			}
		case <-time.After(3 * time.Second):
			t.Errorf("%s: the check hangs", what)
			os.WriteFile(manifest, nil, 0o600) // lets it go
		}
	}
	syscall.Mkfifo(manifest, 0o666)
	check("a FIFO as the manifest")
	os.Remove(manifest)
	f, _ := os.Create(manifest)
	f.Truncate(1500 << 20) // no room on the disk, but it would be in memory
	f.Close()
	os.WriteFile("/proc/self/clear_refs", []byte("5"), 0)
	check("a huge manifest")
	b, _ := os.ReadFile("/proc/self/status")
	for _, l := range strings.Split(string(b), "\n") {
		if kb, ok := strings.CutPrefix(l, "VmHWM:"); ok && len(strings.TrimSpace(kb)) > len("99999 kB") {
			t.Errorf("a huge manifest took %s", strings.TrimSpace(kb))
		}
	}
}

// The file is opened after it was looked at. What came in between must not be opened, even a FIFO that got
// the number of the deleted file.
func TestOnlyThePlainFileThatWasSeenIsOpened(t *testing.T) {
	dir := t.TempDir()
	look := func(name string) os.FileInfo {
		info, err := os.Lstat(filepath.Join(dir, name))
		if err != nil {
			t.Fatal(err)
		}
		return info
	}
	write(t, filepath.Join(dir, "a"), "a")
	write(t, filepath.Join(dir, "b"), "b")
	syscall.Mkfifo(filepath.Join(dir, "fifo"), 0o600)
	if !samePlainFile(look("a"), look("a")) || samePlainFile(look("a"), look("b")) || samePlainFile(look("fifo"), look("fifo")) {
		t.Error("the wrong file is taken for the one that was seen")
	}

	root, _ := os.OpenRoot(dir)
	defer root.Close()
	os.Mkdir(filepath.Join(dir, "folder"), 0o700)
	os.Symlink("a", filepath.Join(dir, "link"))
	os.Symlink("folder", filepath.Join(dir, "folderlink"))
	for _, name := range []string{"link", "fifo", "folder"} {
		if _, err := OpenFile(root, name); !errors.Is(err, ErrNotPlain) {
			t.Errorf("%s: %v", name, err)
		}
	}
	for _, name := range []string{"folderlink", "a"} {
		if _, err := OpenFolder(root, name); !errors.Is(err, ErrNotPlain) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// The same while somebody swaps the file for a FIFO all the time.
func TestOpenFileWhileItIsSwapped(t *testing.T) {
	dir := t.TempDir()
	write(t, filepath.Join(dir, "a"), "a")
	syscall.Mkfifo(filepath.Join(dir, "fifo"), 0o600)
	root, _ := os.OpenRoot(dir)
	defer root.Close()
	stop, stopped := make(chan struct{}), make(chan error, 1)
	go func() {
		var err error
		for err == nil {
			select {
			case <-stop:
				stopped <- nil
				return
			default:
				err = unix.Renameat2(unix.AT_FDCWD, filepath.Join(dir, "a"), unix.AT_FDCWD, filepath.Join(dir, "fifo"), unix.RENAME_EXCHANGE)
			}
		}
		stopped <- err
	}()
	opened := 0
	for range 50000 {
		f, err := OpenFile(root, "a")
		if err != nil {
			continue
		}
		opened++
		if info, err := f.Stat(); err != nil || !info.Mode().IsRegular() {
			t.Fatalf("opened %v %v", info, err)
		}
		f.Close()
	}
	close(stop)
	if err := <-stopped; err != nil || opened == 0 {
		t.Errorf("%v, opened %d times", err, opened)
	}
}

// Whoever checks or sends a backup may read files that the owner of the folder may not. A link must not lead
// there, neither one in place of a file nor one in place of a folder.
func TestCheckFollowsNoLinkOutOfTheBackup(t *testing.T) {
	const data = "somebody's own file"
	sum1, sum256 := sha1.Sum([]byte(data)), sha256.Sum256([]byte(data))
	name := hex.EncodeToString(sum1[:1]) + "/" + hex.EncodeToString(sum1[:])
	file := File{Size: int64(len(data)), SHA1: hex.EncodeToString(sum1[:]), SHA256: hex.EncodeToString(sum256[:])}
	other := t.TempDir()
	write(t, filepath.Join(other, name), data)
	for what, link := range map[string]string{"dump": DumpFile, "file": filepath.Join(FilesDir, name), "folder": filepath.Join(FilesDir, filepath.Dir(name)), "files": FilesDir, "backup": ""} {
		t.Run(what, func(t *testing.T) {
			dir := filepath.Join(t.TempDir(), "20260101T000000Z-aaaaaaaa")
			real := dir
			if what == "backup" {
				real = filepath.Join(other, filepath.Base(dir))
			}
			write(t, filepath.Join(real, DumpFile), data)
			write(t, filepath.Join(real, FilesDir, name), data)
			m := Manifest{Format: 1, Complete: true, Dump: file, Files: []File{file}}
			m.Dump.Name, m.Files[0].Name = DumpFile, name
			b, _ := json.Marshal(m)
			write(t, filepath.Join(real, ManifestFile), string(b))
			target := map[string]string{"dump": name, "file": name, "folder": filepath.Dir(name), "files": "", "backup": filepath.Base(dir)}[what]
			os.RemoveAll(filepath.Join(dir, link))
			if err := os.Symlink(filepath.Join(other, target), filepath.Join(dir, link)); err != nil {
				t.Fatal(err)
			}
			h := sha256.Sum256(b)
			_, err := Check(t.Context(), dir, hex.EncodeToString(h[:]), t.TempDir())
			if code(err) != "check_failed" {
				t.Fatalf("a file outside the backup was read as part of it: %v", err)
			}
			if what == "folder" || what == "files" { // not even read
				if p := err.(*Error).Files; len(p) == 0 || p[0].Name != name || p[0].Problem != "missing" {
					t.Errorf("a file outside the backup was read: %+v", p)
				}
			}
		})
	}
}
