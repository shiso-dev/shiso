//go:build realpg

package backup

// Tables that change after the snapshot and before pg_dump has locked them. PostgreSQL shows an older snapshot
// a rewritten table without rows, and pg_dump finds tables and columns by their names of now.

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

const orders = `CREATE TABLE sale_order (id serial, name text, note text); INSERT INTO sale_order (name, note) SELECT 'order ' || g, 'note ' || g FROM generate_series(1, 100) g;
 CREATE SCHEMA shop; CREATE TABLE shop.visit AS SELECT g AS id FROM generate_series(1, 50) g; `

// same compares the rows of a table in the dump with those in the database.
func (w *world) same(l Line, schema, table string) {
	w.t.Helper()
	bin, _ := pg(w.t)
	dump, err := exec.Command(filepath.Join(bin, "pg_restore"), "--data-only", "--schema="+schema, "--table="+table, "--file=-",
		filepath.Join(w.job.Folder, l.Backup, copydb.DumpFile)).Output()
	if err != nil {
		w.t.Fatal(err)
	}
	_, rows, _ := strings.Cut(string(dump), "FROM stdin;\n")
	rows, _, _ = strings.Cut(rows, "\\.\n")
	got, want := strings.Split(strings.TrimSpace(rows), "\n"), strings.Split(sql(w.t, w.db, "COPY "+schema+"."+table+" TO STDOUT"), "\n")
	slices.Sort(got)
	slices.Sort(want)
	if !slices.Equal(got, want) {
		w.t.Errorf("%s.%s: %d rows in the dump, first %q; %d in the database, first %q", schema, table, len(got), got[0], len(want), want[0])
	}
}

func TestPGTableChangesBeforeTheDump(t *testing.T) {
	for what, change := range map[string]string{
		"emptied and filled again": "CREATE TEMP TABLE keep AS TABLE sale_order; TRUNCATE sale_order RESTART IDENTITY; INSERT INTO sale_order SELECT * FROM keep",
		"another type of a column": "ALTER TABLE sale_order ALTER id TYPE bigint",
		"made again":               "DROP TABLE shop.visit; CREATE TABLE shop.visit AS SELECT g AS id FROM generate_series(1, 50) g",
		"another under its name":   "ALTER TABLE sale_order RENAME TO sale_order_old; CREATE TABLE sale_order AS TABLE sale_order_old",
		"another schema's":         "ALTER SCHEMA shop RENAME TO old; CREATE SCHEMA shop; CREATE TABLE shop.visit AS TABLE old.visit",
		"a column made again":      "ALTER TABLE sale_order RENAME name TO name_moved0; ALTER TABLE sale_order ADD name text; UPDATE sale_order SET name = name_moved0",
		"two columns' names":       "ALTER TABLE sale_order RENAME name TO x; ALTER TABLE sale_order RENAME note TO name; ALTER TABLE sale_order RENAME x TO note",
		"a column dropped":         "ALTER TABLE sale_order DROP name",
		"dropped":                  "DROP TABLE shop.visit; CREATE TABLE shop.visit ()",
		"a right given":            "GRANT SELECT ON sale_order TO PUBLIC", // harmless, but it cannot be told from a name that was gone and is back
	} {
		t.Run(what, func(t *testing.T) {
			w := newWorld(t, 5)
			sql(t, w.db, orders)
			w.at("snapshot", 1, func() { sql(t, w.db, change) })
			if err := w.run(); err != nil {
				t.Fatal(err, w.failure())
			}
			l := w.last()
			if l.Event != "done" || l.Attempt != 2 || l.Files != 5 {
				t.Errorf("%+v", l)
			}
			w.same(l, "public", "sale_order")
			w.same(l, "public", "ir_attachment")
			w.same(l, "shop", "visit")
			w.restore(l, true)
		})
	}
}

// The same without a hook: the change is running when the backup starts, and pg_dump waits for it.
func TestPGTableChangesWhileTheBackupStarts(t *testing.T) {
	for table, column := range map[string]string{"sale_order": "id", "ir_attachment": "file_size"} {
		t.Run(table, func(t *testing.T) {
			w := newWorld(t, 5)
			sql(t, w.db, orders)
			go trySQL(t, w.db, "BEGIN; ALTER TABLE "+table+" ALTER "+column+" TYPE bigint; SELECT pg_sleep(4); COMMIT")
			time.Sleep(time.Second)
			if err := w.run(); err != nil {
				t.Fatal(err, w.failure())
			}
			l := w.last()
			if l.Files != 5 {
				t.Errorf("%+v", l)
			}
			w.same(l, "public", table)
			w.restore(l, true)
		})
	}
}

// What cannot be shown to be whole is not reported as done, and the good backup of before stays.
func TestPGTableChangesInEveryAttempt(t *testing.T) {
	w := newWorld(t, 2)
	sql(t, w.db, orders)
	dir, _ := w.finished()
	w.at("snapshot", 0, func() { sql(t, w.db, "TRUNCATE sale_order; INSERT INTO sale_order (name) VALUES ('new')") })
	if err := w.run(); code(err) != "table_changed" || w.last().Error != "table_changed" || !strings.Contains(w.failure(), "public.sale_order") {
		t.Errorf("%v %+v %s", err, w.last(), w.failure())
	}
	if _, err := os.Stat(dir); err != nil {
		t.Error("the older backup is gone")
	}
}

// An attempt that did not see the list of the files says nothing about them.
func TestPGOldGapWhileTheListOfFilesChanges(t *testing.T) {
	w := newWorld(t, 5)
	os.Remove(w.path(w.names[0]))
	go trySQL(t, w.db, "BEGIN; ALTER TABLE ir_attachment ALTER file_size TYPE bigint; SELECT pg_sleep(3); COMMIT")
	time.Sleep(time.Second)
	_, m := w.notComplete(map[string]string{w.names[0]: "missing"})
	if len(m.Files) != 4 {
		t.Errorf("%d files", len(m.Files))
	}
}

// What touches neither the name, the columns nor the file of a table costs no second attempt.
func TestPGHarmlessChangesBeforeTheDump(t *testing.T) {
	w := newWorld(t, 3)
	sql(t, w.db, orders+`CREATE MATERIALIZED VIEW mv AS SELECT count(*) FROM sale_order; CREATE INDEX i ON sale_order (name)`)
	w.at("snapshot", 1, func() {
		for _, q := range []string{"VACUUM sale_order", "ANALYZE", "REINDEX TABLE sale_order", "REFRESH MATERIALIZED VIEW mv", "CREATE INDEX i2 ON sale_order (id)", "CREATE TABLE later AS SELECT 1 AS x",
			"SELECT nextval('sale_order_id_seq')", "ALTER SEQUENCE sale_order_id_seq RESTART 500",
			"DELETE FROM sale_order", "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS 'SELECT 1'"} {
			sql(t, w.db, q)
		}
	})
	if _, m := w.finished(); m.Attempts != 1 {
		t.Errorf("%d attempts", m.Attempts)
	}
}

// slow makes the dump of a database last some seconds: public.large comes before the schema shop, zz.large after it.
const slow = `CREATE TABLE large AS SELECT g, repeat(md5(g::text), 20) AS x FROM generate_series(1, 200000) g; CREATE SCHEMA zz; CREATE TABLE zz.large AS SELECT * FROM large LIMIT 50000; `

// dumpHas waits until pg_dump has locked a relation.
func (w *world) dumpHas(relation string) {
	for range 1000 {
		if sql(w.t, w.db, "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a USING (pid) WHERE a.application_name = '"+dumpApp+"' AND l.granted AND l.relation = '"+relation+"'::regclass") != "0" {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	w.t.Errorf("pg_dump never used %s", relation)
}

// stopDump stops pg_dump where it is until resume is called: on a fast computer it would be done before the change comes.
func (w *world) stopDump() (resume func()) {
	stats, _ := filepath.Glob("/proc/[0-9]*/stat")
	for _, f := range stats {
		var pid, parent int
		var name, state string
		b, _ := os.ReadFile(f)
		fmt.Sscan(string(b), &pid, &name, &state, &parent)
		if name == "(pg_dump)" && parent == os.Getpid() {
			syscall.Kill(pid, syscall.SIGSTOP)
			return func() { syscall.Kill(pid, syscall.SIGCONT) }
		}
	}
	w.t.Error("no pg_dump runs")
	return func() {}
}

// Changes that wait for the dump, and come as soon as that ends, take nothing from it. shop has no other table
// than visit.
func TestPGChangesThatWaitedForTheDump(t *testing.T) {
	w := newWorld(t, 2)
	sql(t, w.db, orders+slow+"CREATE TABLE numbered (id serial)")
	changes := []string{"TRUNCATE large", "DROP TABLE shop.visit", "TRUNCATE numbered RESTART IDENTITY"}
	changed := make(chan error, len(changes))
	w.at("dumping", 1, func() {
		w.dumpHas("numbered")
		time.Sleep(1500 * time.Millisecond) // the job has seen the locks too
		for _, q := range changes {
			go func() { _, err := trySQL(t, w.db, q); changed <- err }()
		}
	})
	if err := w.run(); err != nil {
		t.Fatal(err, w.failure())
	}
	if l := w.last(); l.Attempt != 1 {
		t.Errorf("%+v", l)
	}
	for range changes {
		if err := <-changed; err != nil {
			t.Error(err)
		}
	}
}

// Names that no lock on a table keeps: that of a schema, by which pg_dump finds a table when its turn comes, and
// that of a sequence, which it reads by name and without waiting for the tables' rows (from 18 on by number). In
// the later cases of each everything has its old name again, or is gone, when the dump has ended.
func TestPGNamesThatChangeDuringTheDump(t *testing.T) {
	const (
		schema   = "ALTER SCHEMA shop RENAME TO old; CREATE SCHEMA shop; CREATE TABLE shop.visit (id int); "
		sequence = "ALTER SEQUENCE sale_order_id_seq RENAME TO old; CREATE SEQUENCE sale_order_id_seq"
	)
	// Short names: they are part of the path of the restored server's socket, which has room for 107 characters.
	for what, c := range map[string]struct{ point, now, used, then string }{
		"schema":             {"dumping", schema, "large", "SELECT 1"},
		"schema and back":    {"dumping", schema, "shop.visit", "ALTER SCHEMA shop RENAME TO x; ALTER SCHEMA old RENAME TO shop"},
		"schema old dropped": {"dumping", schema + "INSERT INTO shop.visit SELECT generate_series(1, 50)", "shop.visit", "DROP SCHEMA old CASCADE"},
		"sequence dropped":   {"snapshot", "DROP SEQUENCE lone", "large", "SELECT 1"},
		"sequence":           {"snapshot", sequence, "large", "SELECT 1"},
		"sequence and back":  {"snapshot", sequence, "large", "SELECT pg_sleep(0.7); ALTER SEQUENCE sale_order_id_seq RENAME TO x; ALTER SEQUENCE old RENAME TO sale_order_id_seq"},
	} {
		t.Run(what, func(t *testing.T) {
			w := newWorld(t, 2)
			sql(t, w.db, orders+slow+"CREATE SEQUENCE lone; SELECT setval('lone', 77)")
			then := make(chan error, 1)
			w.job.hook = func(point string, attempt int) {
				if attempt != 1 {
					return
				}
				if point == "dumping" && c.point == point {
					w.dumpHas("large")
					defer w.stopDump()()
					time.Sleep(1500 * time.Millisecond) // the job's first look is over
				}
				if point == c.point {
					sql(t, w.db, c.now)
				}
				if point == "dumping" {
					go func() {
						w.dumpHas(c.used)
						_, err := trySQL(t, w.db, c.then)
						then <- err
					}()
				}
			}
			if err := w.run(); err != nil {
				t.Fatal(err, w.failure())
			}
			l := w.last()
			// a third one when the name came back during the second
			if back := strings.HasSuffix(what, "and back"); l.Event != "done" || l.Attempt != 2 && !(back && l.Attempt == 3) {
				t.Errorf("%+v", l)
			}
			if err := <-then; err != nil {
				t.Error(err)
			}
			w.same(l, "shop", "visit")
			bin, _ := pg(t)
			dump, _ := exec.Command(filepath.Join(bin, "pg_restore"), "--data-only", "--file=-", filepath.Join(w.job.Folder, l.Backup, copydb.DumpFile)).Output()
			if want := "setval('public.sale_order_id_seq', " + sql(t, w.db, "SELECT last_value FROM sale_order_id_seq") + ","; !strings.Contains(string(dump), want) {
				t.Errorf("the dump has no %s", want)
			}
			w.restore(l, true)
		})
	}
}

// A table that lost its name before pg_dump locked it, and gets it back the moment the dump ends: the one that
// was dumped never was the snapshot's.
func TestPGTableIsBackAfterTheDump(t *testing.T) {
	for i := range 3 {
		w := newWorld(t, 2)
		sql(t, w.db, orders+slow)
		back := make(chan error, 1)
		w.job.hook = func(point string, attempt int) {
			switch {
			case attempt == 1 && point == "snapshot":
				sql(t, w.db, "ALTER TABLE sale_order RENAME TO kept; CREATE TABLE sale_order (id int, name text, note text)")
			case attempt == 1 && point == "dumping":
				go func() {
					w.dumpHas("sale_order")
					_, err := trySQL(t, w.db, "BEGIN; DROP TABLE sale_order; ALTER TABLE kept RENAME TO sale_order; COMMIT")
					back <- err
				}()
			}
		}
		if err := w.run(); err != nil {
			t.Fatal(err, w.failure())
		}
		if err := <-back; err != nil {
			t.Error(err)
		}
		if l := w.last(); l.Attempt != 2 {
			t.Errorf("run %d: %+v", i, l)
		}
		w.same(w.last(), "public", "sale_order")
	}
}

// What pg_dump finds by its number, inside the snapshot, needs no look: a large object. And the database keeps
// its name as long as somebody is connected to it.
func TestPGLargeObjectAndDatabaseDuringTheDump(t *testing.T) {
	w := newWorld(t, 2)
	oid := sql(t, w.db, "SELECT lo_from_bytea(0, 'a large object')")
	sql(t, w.db, slow)
	w.at("dumping", 1, func() {
		w.dumpHas("large")
		sql(t, w.db, "SELECT lo_unlink("+oid+"); SELECT lo_from_bytea("+oid+", 'another')")
		if _, err := trySQL(t, "postgres", "ALTER DATABASE "+w.db+" RENAME TO "+w.db+"_moved"); err == nil {
			t.Error("the database could be renamed")
		}
	})
	dir, m := w.finished()
	if m.Attempts != 1 {
		t.Errorf("%d attempts", m.Attempts)
	}
	copied := w.db + "_r"
	sql(t, "postgres", "CREATE DATABASE "+copied+" OWNER "+owner)
	defer trySQL(t, "postgres", "DROP DATABASE "+copied)
	bin, sock := pg(t)
	if out, err := exec.Command(filepath.Join(bin, "pg_restore"), "-h", sock, "-U", owner, "-d", copied, "--exit-on-error", filepath.Join(dir, copydb.DumpFile)).CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	if got := sql(t, copied, "SELECT convert_from(lo_get("+oid+"), 'UTF8')"); got != "a large object" {
		t.Errorf("restored %q", got)
	}
}
