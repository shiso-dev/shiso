//go:build realpg

package backup

// The backup folder and Odoo's files, which others may change while the job works, and a small disk.

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

func (w *world) partial() string {
	m, _ := filepath.Glob(filepath.Join(w.job.Folder, partialPrefix+"*"))
	if len(m) != 1 {
		w.t.Fatalf("unfinished folders: %v", m)
	}
	return m[0]
}

// A damaged file whose row is gone in the next attempt leaves nothing in the backup.
func TestPGDamagedCopyIsPruned(t *testing.T) {
	w := newWorld(t, 10)
	bad := w.names[5]
	write(t, w.path(bad), "content X")
	w.at("copied", 1, func() { sql(t, w.db, "DELETE FROM ir_attachment WHERE store_fname = '"+bad+"'") })
	dir, m := w.finished()
	if _, err := os.Stat(filepath.Join(dir, copydb.FilesDir, bad)); err == nil || m.Attempts != 2 {
		t.Errorf("the damaged file is in the backup: %v, %d attempts", err, m.Attempts)
	}
}

// A change of the dump while it is being checked never gets a valid hash.
func TestPGDumpChangedDuringItsCheck(t *testing.T) {
	w := newWorld(t, 2)
	w.at("hashed", 0, func() {
		f, err := os.OpenFile(filepath.Join(w.partial(), copydb.DumpFile), os.O_APPEND|os.O_WRONLY, 0)
		if err != nil {
			t.Fatal(err)
		}
		fmt.Fprint(f, "more")
		f.Close()
	})
	if err := w.run(); err != nil {
		t.Fatal(err, w.failure()) // pg_restore reads nothing behind the end, so only the hash can tell
	}
	l := w.last()
	if _, err := copydb.Check(t.Context(), filepath.Join(w.job.Folder, l.Backup), l.ManifestSHA256, t.TempDir()); code(err) != "check_failed" {
		t.Errorf("the changed dump passes: %v", err)
	}
}

// Whatever is put where the job is going to write, the job writes a file of its own.
func TestPGWritesThroughNoLink(t *testing.T) {
	for what, put := range map[string]func(w *world, target string){
		"the dump": func(w *world, target string) { os.Symlink(target, filepath.Join(w.partial(), copydb.DumpFile)) },
		"a file": func(w *world, target string) {
			path := filepath.Join(w.partial(), copydb.FilesDir, w.names[0])
			os.MkdirAll(filepath.Dir(path), 0o770)
			os.Symlink(target, path)
		},
		"the manifest": func(w *world, target string) { os.Symlink(target, filepath.Join(w.partial(), copydb.ManifestFile)) },
	} {
		t.Run(what, func(t *testing.T) {
			w := newWorld(t, 3)
			target := filepath.Join(t.TempDir(), "target")
			write(t, target, "somebody's own file")
			w.at("snapshot", 1, func() { put(w, target) })
			w.finished()
			if b, _ := os.ReadFile(target); string(b) != "somebody's own file" {
				t.Errorf("written through a link: %.40q", b)
			}
		})
	}
}

// The unfinished folder is the job's alone, and a folder put in its place is not reported as a backup.
func TestPGUnfinishedFolderIsPrivate(t *testing.T) {
	w := newWorld(t, 3)
	w.at("snapshot", 1, func() {
		if i, err := os.Stat(w.partial()); err != nil || i.Mode().Perm() != 0o700 {
			t.Errorf("%v %v", i.Mode(), err)
		}
	})
	w.finished()

	w = newWorld(t, 3)
	target := filepath.Join(t.TempDir(), "target")
	write(t, target, "somebody's own file")
	var away string
	w.at("snapshot", 1, func() {
		p := w.partial()
		away = filepath.Join(w.job.Folder, "moved")
		os.Rename(p, away)
		file := filepath.Join(p, copydb.FilesDir, w.names[0])
		os.MkdirAll(filepath.Dir(file), 0o770)
		os.Symlink(target, file)
	})
	if err := w.run(); code(err) != "folder_changed" || w.last().Event != "failed" {
		t.Errorf("%v %+v", err, w.last())
	}
	if b, _ := os.ReadFile(target); string(b) != "somebody's own file" {
		t.Errorf("written through a link: %.40q", b)
	}
	for _, e := range w.entries() {
		if finishedName.MatchString(e) {
			t.Errorf("%s looks like a backup", e)
		}
	}
}

// The failure's details replace whatever has their name.
func TestPGFailureFileIsAFileOfItsOwn(t *testing.T) {
	target := filepath.Join(t.TempDir(), "target")
	for what, put := range map[string]func(path string){
		"link": func(path string) { write(t, target, "somebody's own file"); os.Symlink(target, path) },
		"FIFO": func(path string) { syscall.Mkfifo(path, 0o660) },
	} {
		t.Run(what, func(t *testing.T) {
			w := newWorld(t, 3)
			w.at("fenced", 0, func() { put(filepath.Join(w.job.Folder, failureFile)); os.RemoveAll(w.store()) })
			w.out.Reset()
			done := make(chan error, 1)
			go func() { done <- w.job.Run(context.Background()) }()
			select {
			case err := <-done:
				if code(err) != "files_unreadable" || !strings.Contains(w.failure(), "files_unreadable") {
					t.Errorf("%v, the file says %s", err, w.failure())
				}
			case <-time.After(10 * time.Second):
				t.Fatal("the job hangs")
			}
			if b, err := os.ReadFile(target); what == "link" && string(b) != "somebody's own file" {
				t.Errorf("written through a link: %.40q %v", b, err)
			}
			if e := w.entries(); len(e) != 1 {
				t.Errorf("%v", e)
			}
		})
	}
}

// on puts the backup folder on one of the small disks that pg in backup_capture.sh makes.
func (w *world) on(disk string) {
	w.t.Helper()
	w.job.Folder = filepath.Join(disk, w.db)
	if err := os.Mkdir(w.job.Folder, 0o770); err != nil {
		w.t.Fatal(err)
	}
	w.t.Cleanup(func() { os.RemoveAll(w.job.Folder) })
}

// lowest watches how full a disk gets until the returned function is called.
func lowest(path string) func() (bytes, inodes uint64) {
	stop, out := make(chan struct{}), make(chan [2]uint64)
	go func() {
		low := [2]uint64{1 << 62, 1 << 62}
		for {
			var s syscall.Statfs_t
			syscall.Statfs(path, &s)
			low[0], low[1] = min(low[0], s.Bavail*uint64(s.Bsize)), min(low[1], s.Ffree)
			select {
			case <-stop:
				out <- low
				return
			case <-time.After(time.Millisecond):
			}
		}
	}()
	return func() (uint64, uint64) { close(stop); low := <-out; return low[0], low[1] }
}

// The part of the disk that belongs to others stays free, whatever Odoo's files do.
func TestPGSmallDisk(t *testing.T) {
	fails := func(w *world) {
		t.Helper()
		_, total, _ := diskSpace(w.job.Folder)
		end := lowest(w.job.Folder)
		w.failed("storage_full")
		if bytes, inodes := end(); bytes < total/20 || inodes < 20 {
			t.Errorf("only %d of %d bytes and %d inodes were left", bytes, total, inodes)
		}
	}
	w := newWorld(t, 2) // a file that grows after it was measured
	w.on("/small")
	w.at("snapshot", 1, func() { os.Truncate(w.path(w.names[0]), 10<<30) })
	fails(w)

	w = newWorld(t, 5) // sizes that add up past the largest number
	if out, err := exec.Command("cp", "-r", w.job.Data, "/small/data").CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	defer os.RemoveAll("/small/data")
	w.job.Data = "/small/data"
	w.on("/small")
	for _, n := range w.names[:2] {
		if err := os.Truncate(w.path(n), 1<<63-1); err != nil {
			t.Fatal(err)
		}
	}
	w.at("snapshot", 1, func() { t.Error("the run went on to write") })
	fails(w)

	w = newWorld(t, 400) // more files than the disk can hold, however small they are
	w.on("/few")
	w.at("snapshot", 1, func() { t.Error("the run went on to write") })
	fails(w)
}

// A file that grows while it is read is a damaged file, cut where it was when it was opened.
func TestPGGrowingFile(t *testing.T) {
	w := newWorld(t, 3)
	w.at("snapshot", 0, func() {
		f, _ := os.OpenFile(w.path(w.names[1]), os.O_APPEND|os.O_WRONLY, 0)
		fmt.Fprint(f, "more")
		f.Close()
	})
	w.notComplete(map[string]string{w.names[1]: "wrong_size"})
}
