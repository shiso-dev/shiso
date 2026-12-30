package jobs

import (
	"net"
	"os"
	"path/filepath"
	"strconv"
	"testing"

	"golang.org/x/sys/unix"
)

const pgSocket = "/run/postgresql/.s.PGSQL.5432"

// listening puts a PostgreSQL that answers behind the socket of the world: this process, whose user is postgres
// there, with its data folder as the one it works in.
func (w *world) listening() (data string) {
	w.t.Helper()
	if err := os.Remove(w.s.at(pgSocket)); err != nil {
		w.t.Fatal(err)
	}
	l, err := net.Listen("unix", w.s.at(pgSocket))
	if err != nil {
		w.t.Fatal(err)
	}
	w.t.Cleanup(func() { l.Close() })
	data = "/var/lib/postgresql/16/main"
	w.write(data+"/PG_VERSION", "16\n")
	cwd := w.s.at("/proc/" + strconv.Itoa(os.Getpid()) + "/cwd")
	os.MkdirAll(filepath.Dir(cwd), 0o755)
	if err := os.Symlink(w.s.at(data), cwd); err != nil {
		w.t.Fatal(err)
	}
	return data
}

func TestTheFreeDiskOfTheDatabaseServer(t *testing.T) {
	w := allowed(t)
	data := w.listening()
	var disk unix.Statfs_t
	if err := unix.Statfs(w.s.at(data), &disk); err != nil {
		t.Fatal(err)
	}
	want := int64(disk.Bavail) * disk.Bsize >> 20
	r := w.checked()
	if len(r["free_mb"]) != 1 {
		t.Fatalf("no free disk: %v", r)
	}
	// Others write to the disk meanwhile.
	if got, err := strconv.ParseInt(r["free_mb"][0], 10, 64); err != nil || got < want-2048 || got > want+2048 {
		t.Errorf("%s MB, the disk has %d", r["free_mb"][0], want)
	}
}

// Nothing is said rather than something that may be wrong.
func TestTheFreeDiskIsLeftOutWhenNobodyCanSay(t *testing.T) {
	for what, change := range map[string]func(w *world){
		"no answer behind the socket": func(*world) {},
		"the program works elsewhere": func(w *world) { os.Remove(w.s.at(w.listening() + "/PG_VERSION")) },
		"another user answers": func(w *world) {
			w.listening()
			w.users["postgres"] = "4099 postgres"
		},
	} {
		w := allowed(t)
		change(w)
		if r := w.checked(); r["free_mb"] != nil {
			t.Errorf("%s: %v", what, r)
		}
	}
}
