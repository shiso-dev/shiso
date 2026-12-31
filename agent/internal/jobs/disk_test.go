package jobs

import (
	"context"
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

// freeDisk says nothing where another than PostgreSQL's user answers, or the database server is elsewhere. It is
// asked here by itself: a whole look refuses such a server before it gets there.
func TestWhoAnswersForTheFreeDisk(t *testing.T) {
	w := allowed(t)
	w.listening()
	l, err := w.s.readList("acme-prod")
	if err != nil {
		t.Fatal(err)
	}
	says := func() bool { _, ok := w.s.freeDisk(context.Background(), l); return ok }
	if !says() {
		t.Fatal("PostgreSQL's user answers, and nothing is said")
	}
	w.users["postgres"] = "4099 postgres"
	if says() {
		t.Error("another user answers")
	}
	w.users["postgres"] = strconv.Itoa(os.Getuid()) + " postgres"
	// A server elsewhere: whatever listens in a folder of that name here is not it.
	w.folder("/db.example.com", 0o755)
	if err := os.Rename(w.s.at(pgSocket), w.s.at("/db.example.com/.s.PGSQL.5432")); err != nil {
		t.Fatal(err)
	}
	if l.Socket = "/db.example.com"; !says() {
		t.Fatal("the folder of the socket is not looked at")
	}
	if l.Socket = "db.example.com"; says() {
		t.Error("a database server elsewhere")
	}
}

// The free disk is of the database server that was allowed: where Odoo uses another now, nothing is said.
func TestNoFreeDiskForAServerThatIsNotTheAllowedOne(t *testing.T) {
	for what, conf := range map[string]string{"another port": "db_port = 5433\n", "another folder": "db_host = /srv/friend\n"} {
		w := allowed(t)
		w.listening() // the one that was allowed still answers
		w.socket("/srv/friend", 5432)
		w.socket("/run/postgresql", 5433)
		w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\n"+conf)
		if r := w.checked(); r["result"][0] != "checked" || r["changed"] == nil || r["free_mb"] != nil {
			t.Errorf("%s: %v", what, r)
		}
	}
}
