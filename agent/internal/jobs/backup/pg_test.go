//go:build realpg

package backup

// The engine against a real PostgreSQL and a small table set shaped like Odoo's. Build with
//   go test -c -tags realpg,realodoo ./internal/jobs/backup
// and run with -test.run '^TestPG' as an ordinary user where /usr/lib/postgresql/<major>/bin has a
// server: scripts/acceptance/backup_capture.sh pg does both in a throwaway container.

import (
	"bytes"
	"context"
	"crypto/sha1"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

const helperEnv = "BACKUP_CAPTURE_KILLED_JOB" // set: this process is the job that a test kills

func TestMain(m *testing.M) {
	if spec := os.Getenv(helperEnv); spec != "" {
		killedJob(spec)
	}
	code := m.Run()
	if server.stop != nil {
		server.stop()
	}
	os.Exit(code)
}

var server struct {
	once sync.Once
	bin  string
	sock string
	stop func()
	err  error
}

func pg(t *testing.T) (bin, sock string) {
	t.Helper()
	server.once.Do(func() {
		dirs, _ := filepath.Glob("/usr/lib/postgresql/*/bin")
		if len(dirs) == 0 {
			server.err = fmt.Errorf("no PostgreSQL server here")
			return
		}
		server.bin = dirs[len(dirs)-1]
		server.sock, _ = os.MkdirTemp("/tmp", "pg")
		data := filepath.Join(server.sock, "data")
		if out, err := exec.Command(filepath.Join(server.bin, "initdb"), "-D", data, "-U", "odoo", "--auth=trust", "--encoding=UTF8", "--locale=C", "--no-sync").CombinedOutput(); err != nil {
			server.err = fmt.Errorf("initdb: %v %s", err, out)
			return
		}
		out, err := exec.Command(filepath.Join(server.bin, "pg_ctl"), "-D", data, "-w", "-l", filepath.Join(server.sock, "log"),
			"-o", "-c listen_addresses= -c fsync=off -k "+server.sock, "start").CombinedOutput()
		if err != nil {
			server.err = fmt.Errorf("pg_ctl: %v %s", err, out)
		} else if out, err := exec.Command(filepath.Join(server.bin, "createuser"), "-h", server.sock, "-U", "odoo", owner).CombinedOutput(); err != nil {
			server.err = fmt.Errorf("createuser: %v %s", err, out)
		}
		server.stop = func() {
			exec.Command(filepath.Join(server.bin, "pg_ctl"), "-D", data, "-m", "immediate", "stop").Run()
			os.RemoveAll(server.sock)
		}
	})
	if server.err != nil {
		t.Fatal(server.err)
	}
	return server.bin, server.sock
}

// owner is the ordinary role that owns every test database, as on a real server. The job, and all the
// SQL of the tests in such a database, runs as this role; only SQL in the database postgres does not.
const owner = "client"

func trySQL(t *testing.T, db, sql string) (string, error) {
	t.Helper()
	bin, sock := pg(t)
	role := owner
	if db == "postgres" {
		role = "odoo"
	}
	out, err := exec.Command(filepath.Join(bin, "psql"), "-X", "-A", "-t", "-q", "-v", "ON_ERROR_STOP=1", "-h", sock, "-U", role, "-d", db, "-c", sql).CombinedOutput()
	return strings.TrimSpace(string(out)), err
}

func sql(t *testing.T, db, q string) string {
	t.Helper()
	out, err := trySQL(t, db, q)
	if err != nil {
		t.Fatalf("%s: %v %s", q, err, out)
	}
	return out
}

const schema = `
CREATE TABLE ir_cron (id serial PRIMARY KEY, name text);
CREATE TABLE ir_cron_trigger (cron_id int REFERENCES ir_cron);
CREATE TABLE ir_model_data (module text, name text, model text, res_id int);
CREATE TABLE ir_config_parameter (key text, value text);
CREATE TABLE ir_module_module (name text, latest_version text, state text);
CREATE TABLE res_company (id serial, create_date timestamp, write_date timestamp);
CREATE TABLE res_users (id serial, create_date timestamp, write_date timestamp);
CREATE TABLE res_partner (id serial, create_date timestamp, write_date timestamp);
INSERT INTO res_users (create_date) VALUES ('2026-01-01'), ('2026-01-02');
INSERT INTO res_partner (create_date, write_date) VALUES ('2026-01-01', '2026-02-03 04:05:06');
CREATE TABLE ir_attachment (create_date timestamp, write_date timestamp, id serial PRIMARY KEY, name text, type text DEFAULT 'binary', store_fname text, db_datas bytea, file_size int, checksum text, index_content text);
INSERT INTO ir_cron (name) VALUES ('other'), ('autovacuum');
INSERT INTO ir_model_data VALUES ('base', 'autovacuum_job', 'ir.cron', 2), ('mail', 'autovacuum_job', 'ir.cron', 1);
INSERT INTO ir_config_parameter VALUES ('database.uuid', 'uuid-1');
INSERT INTO ir_module_module VALUES ('base', '17.0.1.3', 'installed'), ('sale', '17.0.1.2', 'installed'), ('crm', NULL, 'uninstalled');
INSERT INTO ir_attachment (name, db_datas) VALUES ('in the database', 'bytes');
INSERT INTO ir_attachment (name, type) VALUES ('a link', 'url');
`

type world struct {
	t     *testing.T
	db    string
	job   *Job
	out   *bytes.Buffer
	names []string
}

var worlds int

// newWorld is a database with n files of its own (the second one shared by two rows).
func newWorld(t *testing.T, n int) *world {
	bin, sock := pg(t)
	_ = bin
	worlds++
	w := &world{t: t, db: fmt.Sprintf("w%d_%d", os.Getpid(), worlds), out: &bytes.Buffer{}}
	sql(t, "postgres", "CREATE DATABASE "+w.db+" OWNER "+owner)
	t.Cleanup(func() { trySQL(t, "postgres", "DROP DATABASE "+w.db+" WITH (FORCE)") })
	sql(t, w.db, schema)
	base := t.TempDir()
	w.job = &Job{
		DB:   copydb.Conn{Host: sock, Port: 5432, Role: owner, Name: w.db},
		Data: filepath.Join(base, "data"), Filestore: "filestore", Request: filepath.Join(base, "request"), Folder: filepath.Join(base, "folder"),
		InvocationID: strings.Repeat("ab", 16), Out: w.out, fenceWait: 10 * time.Second, retryPause: time.Millisecond, limit: time.Minute,
	}
	for _, d := range []string{w.store(), w.job.Request, w.job.Folder} {
		os.MkdirAll(d, 0o700)
	}
	var values []string
	for i := range n {
		data := fmt.Sprintf("content %d", i)
		name, h := w.put(data)
		values = append(values, fmt.Sprintf("('attachment-name-%d', '%s', %d, '%s')", i, name, len(data), h))
	}
	if n > 0 {
		sql(t, w.db, "INSERT INTO ir_attachment (name, store_fname, file_size, checksum) VALUES "+strings.Join(values, ","))
	}
	if n > 1 {
		sql(t, w.db, "INSERT INTO ir_attachment (name, store_fname, file_size, checksum) SELECT 'shared', store_fname, file_size, checksum FROM ir_attachment WHERE name = 'attachment-name-1'")
	}
	return w
}

// put writes a file the way Odoo stores it.
func (w *world) put(data string) (name, h string) {
	sum := sha1.Sum([]byte(data))
	h = hex.EncodeToString(sum[:])
	name = h[:2] + "/" + h
	write(w.t, w.path(name), data)
	w.names = append(w.names, name)
	return name, h
}

func (w *world) add(data string) string {
	name, h := w.put(data)
	sql(w.t, w.db, fmt.Sprintf("INSERT INTO ir_attachment (name, store_fname, file_size, checksum) VALUES ('attachment-name-%d', '%s', %d, '%s')", len(w.names)-1, name, len(data), h))
	return name
}

func (w *world) path(name string) string { return filepath.Join(w.store(), name) }

func (w *world) store() string { return filepath.Join(w.job.Data, "filestore", w.db) }

func (w *world) run() error { w.t.Helper(); w.out.Reset(); return w.job.Run(w.t.Context()) }

// last is the last output line, strictly decoded; every line is checked for names and size.
func (w *world) last() Line {
	w.t.Helper()
	var l Line
	lines := strings.Split(strings.TrimSuffix(w.out.String(), "\n"), "\n")
	for i, s := range lines {
		l = Line{}
		d := json.NewDecoder(strings.NewReader(s))
		d.DisallowUnknownFields()
		if err := d.Decode(&l); err != nil || len(s) > 2048 {
			w.t.Fatalf("bad output line %q: %v", s, err)
		}
		if (l.Event == "started") != (i == 0) || (l.InvocationID == w.job.InvocationID) != (i == 0) {
			w.t.Errorf("line %d: %s", i, s) // the first line, and only that, names the run
		}
		for _, private := range append([]string{"attachment-name", "filestore", w.db}, w.names...) {
			if strings.Contains(s, private) {
				w.t.Errorf("the output names %q: %s", private, s)
			}
		}
	}
	return l
}

func (w *world) entries() []string {
	list, _ := os.ReadDir(w.job.Folder)
	var out []string
	for _, e := range list {
		out = append(out, e.Name())
	}
	return out
}

// finished runs the job to a complete backup and restores it.
func (w *world) finished() (string, *copydb.Manifest) {
	w.t.Helper()
	if err := w.run(); err != nil {
		w.t.Fatalf("%v %s %v", err, w.out, w.failure())
	}
	l := w.last()
	if l.Event != "done" || l.Complete == nil || !*l.Complete || l.Missing+l.Damaged != 0 || strings.Contains(l.Backup, "not-complete") {
		w.t.Fatalf("%+v", l)
	}
	return w.restore(l, true)
}

func (w *world) restore(l Line, complete bool) (string, *copydb.Manifest) {
	w.t.Helper()
	dir := filepath.Join(w.job.Folder, l.Backup)
	m, err := copydb.Check(w.t.Context(), dir, l.ManifestSHA256, w.t.TempDir())
	if err != nil {
		w.t.Fatalf("restore: %v %+v", err, err)
	}
	if m.Complete != complete {
		w.t.Fatalf("complete: %v", m.Complete)
	}
	return dir, m
}

func (w *world) failure() string {
	b, _ := os.ReadFile(filepath.Join(w.job.Folder, failureFile))
	return string(b)
}

// failed runs the job and expects the typed failure, with nothing finished and nothing half-done left.
func (w *world) failed(want string) Line {
	w.t.Helper()
	err := w.run()
	l := w.last()
	if code(err) != want || l.Event != "failed" || l.Error != want {
		w.t.Fatalf("want %s: %v %+v %s", want, err, l, w.failure())
	}
	for _, e := range w.entries() {
		if e != failureFile {
			w.t.Errorf("%s left in the folder", e)
		}
	}
	w.fenceIsFree()
	return l
}

func (w *world) fenceIsFree() {
	w.t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for {
		_, err := trySQL(w.t, w.db, "SELECT 1 FROM ir_cron WHERE id = 2 FOR NO KEY UPDATE NOWAIT")
		n := sql(w.t, "postgres", "SELECT count(*) FROM pg_stat_activity WHERE datname = '"+w.db+"'")
		if err == nil && n == "0" {
			return
		}
		if time.Now().After(deadline) {
			w.t.Fatalf("after 5 s: lock error %v, %s sessions", err, n)
		}
		time.Sleep(50 * time.Millisecond)
	}
}

func (w *world) at(point string, attempt int, do func()) {
	w.job.hook = func(p string, n int) {
		if p == point && (attempt == 0 || n == attempt) {
			do()
		}
	}
}

// A whole backup with every field of its manifest, files kept in the database and large objects.
func TestPGCompleteBackup(t *testing.T) {
	w := newWorld(t, 30)
	oid := sql(t, w.db, "SELECT lo_from_bytea(0, 'a large object')")
	before := time.Now().Add(-time.Second)
	dir, m := w.finished()

	if m.Odoo.MajorVersion != "17.0" || m.Odoo.VersionSource == "" || m.Odoo.Modules["sale"] != "17.0.1.2" || len(m.Odoo.Modules) != 2 {
		t.Errorf("odoo: %+v", m.Odoo)
	}
	if m.Database.Name != w.db || m.Database.UUID != "uuid-1" || m.Database.PostgresVersionNum < 120000 {
		t.Errorf("database: %+v", m.Database)
	}
	if m.Cutoff.Before(before) || m.Cutoff.After(time.Now()) || m.Method != "copy" || m.Fence.CronID != 2 || m.Fence.AcquiredAt.After(m.Cutoff) || m.InvocationID != w.job.InvocationID {
		t.Errorf("%+v", m)
	}
	if strings.Join(m.NotChecked, " ") != copydb.ExtensionMembers+" "+copydb.ChangedDefinitions {
		t.Errorf("not checked: %v", m.NotChecked)
	}
	if len(m.Files) != 30 || m.Attachments.Rows != 33 || m.Attachments.InDatabase != 1 || m.Attachments.InFilestore != 31 || m.Attempts != 1 {
		t.Errorf("%d files, %+v", len(m.Files), m.Attachments)
	}
	for _, f := range m.Files {
		if f.Size == 0 || len(f.SHA1) != 40 || len(f.SHA256) != 64 || len(f.Attachments) == 0 {
			t.Errorf("%+v", f)
		}
	}
	copied := w.db + "_r"
	sql(t, "postgres", "CREATE DATABASE "+copied+" OWNER "+owner)
	defer trySQL(t, "postgres", "DROP DATABASE "+copied)
	bin, sock := pg(t)
	if out, err := exec.Command(filepath.Join(bin, "pg_restore"), "-h", sock, "-U", owner, "-d", copied, "--exit-on-error", filepath.Join(dir, copydb.DumpFile)).CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	if got := sql(t, copied, "SELECT convert_from(lo_get("+oid+"), 'UTF8') || '/' || (SELECT convert_from(db_datas, 'UTF8') FROM ir_attachment WHERE db_datas IS NOT NULL)"); got != "a large object/bytes" {
		t.Errorf("restored %q", got)
	}
}

// The lock itself; the Odoo tests prove the fence with the real scheduler.
func TestPGFence(t *testing.T) {
	w := newWorld(t, 3)
	held := 0
	w.at("copied", 0, func() {
		held++
		if _, err := trySQL(t, w.db, "SELECT 1 FROM ir_cron WHERE id = 2 FOR NO KEY UPDATE NOWAIT"); err == nil {
			t.Error("the cleanup row is free during the backup")
		}
		sql(t, w.db, "SELECT 1 FROM ir_cron WHERE id = 1 FOR UPDATE NOWAIT") // other scheduled actions run
		sql(t, w.db, "SET lock_timeout = '1s'; INSERT INTO ir_cron_trigger VALUES (2)")
		w.add("uploaded during the backup")
	})
	_, m := w.finished()
	w.fenceIsFree()
	if held != 1 || len(m.Files) != 3 {
		t.Errorf("held %d, %d files", held, len(m.Files))
	}
}

// busyCleanup holds the row the way a running cleanup does.
func (w *world) busyCleanup(d time.Duration) (wait func()) {
	done := make(chan struct{})
	go func() {
		trySQL(w.t, w.db, fmt.Sprintf("BEGIN; SELECT 1 FROM ir_cron WHERE id = 2 FOR NO KEY UPDATE; SELECT pg_sleep(%f); COMMIT", d.Seconds()))
		close(done)
	}()
	for range 100 {
		if _, err := trySQL(w.t, w.db, "SELECT 1 FROM ir_cron WHERE id = 2 FOR NO KEY UPDATE NOWAIT"); err != nil {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	return func() { <-done }
}

func TestPGWaitsForARunningCleanup(t *testing.T) {
	w := newWorld(t, 3)
	wait := w.busyCleanup(4 * time.Second)
	start := time.Now()
	w.finished()
	if d := time.Since(start); d < 3*time.Second {
		t.Errorf("did not wait: %v", d)
	}
	wait()
}

func TestPGGivesUpOnABusyCleanup(t *testing.T) {
	w := newWorld(t, 3)
	w.job.fenceWait = time.Second
	wait := w.busyCleanup(6 * time.Second)
	if err := w.run(); code(err) != "cleanup_busy" || w.last().Error != "cleanup_busy" || len(w.entries()) != 0 {
		t.Fatalf("%v %v", err, w.entries())
	}
	wait()
}

func TestPGNoCleanupJob(t *testing.T) {
	w := newWorld(t, 1)
	sql(t, w.db, "DELETE FROM ir_model_data WHERE module = 'base'")
	w.failed("cleanup_not_found")
}

func TestPGNotAnOdooDatabase(t *testing.T) {
	w := newWorld(t, 1)
	sql(t, w.db, "DROP TABLE ir_model_data")
	w.failed("not_an_odoo_database")
}

func TestPGDatabaseUnreachable(t *testing.T) {
	w := newWorld(t, 1)
	name := w.job.DB.Name
	w.job.DB.Name = "no_such_database"
	if err := w.run(); code(err) != "database_unreachable" {
		t.Fatal(err)
	}
	w.job.DB.Name = name
}

// killedJob is the child process of TestPGKilledJob: it stops at a point and waits to be killed.
func killedJob(spec string) {
	var s struct {
		Point    string
		Job      Job
		LockWait time.Duration
	}
	if err := json.Unmarshal([]byte(spec), &s); err != nil {
		panic(err)
	}
	s.Job.Out, s.Job.fenceWait, s.Job.limit, s.Job.lockWait = os.Stderr, 10*time.Second, time.Minute, s.LockWait
	s.Job.hook = func(p string, _ int) {
		if p == s.Point {
			fmt.Println("ready")
			select {}
		}
	}
	fmt.Println(s.Job.Run(context.Background()))
	os.Exit(1)
}

func dumps() (pids []int) {
	list, _ := filepath.Glob("/proc/[0-9]*/comm")
	for _, p := range list {
		if b, _ := os.ReadFile(p); strings.TrimSpace(string(b)) == "pg_dump" {
			var pid int
			fmt.Sscanf(p, "/proc/%d/comm", &pid)
			if stat, _ := os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid)); !strings.Contains(string(stat), ") Z ") {
				pids = append(pids, pid)
			}
		}
	}
	return pids
}

// Only the job's own process is killed, not its group.
func TestPGKilledJob(t *testing.T) {
	for _, point := range []string{"fenced", "snapshot", "dumping", "copied", "checked"} {
		t.Run(point, func(t *testing.T) {
			w := newWorld(t, 5)
			if point == "dumping" { // pg_dump waits for this table: it is alive when the job dies
				go trySQL(t, w.db, "BEGIN; LOCK ir_cron_trigger; SELECT pg_sleep(30)")
				time.Sleep(300 * time.Millisecond)
			}
			spec, _ := json.Marshal(map[string]any{"Point": point, "Job": w.job, "LockWait": 3 * time.Second})
			cmd := exec.Command(os.Args[0])
			cmd.Env = append(os.Environ(), helperEnv+"="+string(spec))
			cmd.Stderr = os.Stderr
			out, _ := cmd.StdoutPipe()
			if err := cmd.Start(); err != nil {
				t.Fatal(err)
			}
			line := make([]byte, 64)
			n, _ := out.Read(line)
			if string(line[:n]) != "ready\n" {
				t.Fatalf("child: %q", line[:n])
			}
			if point == "dumping" {
				time.Sleep(500 * time.Millisecond)
				if len(dumps()) != 1 {
					t.Fatalf("pg_dump is not running: %v", dumps())
				}
			}
			cmd.Process.Signal(syscall.SIGKILL)
			cmd.Wait()
			if point == "dumping" {
				wait := 5 * time.Second
				if sql(t, "postgres", "SELECT count(*) FROM pg_settings WHERE name = 'client_connection_check_interval'") == "0" {
					wait = 3*time.Second + lockEnd + 2*time.Second // this server only knows its own limit for the lock
				}
				deadline := time.Now().Add(wait)
				for len(dumps()) > 0 || sql(t, "postgres", "SELECT count(*) FROM pg_stat_activity WHERE datname = '"+w.db+"' AND application_name LIKE 'shiso-backup%'") != "0" {
					if time.Now().After(deadline) {
						t.Fatalf("too long after the kill: pg_dump %v and its session are still there", dumps())
					}
					time.Sleep(50 * time.Millisecond)
				}
				sql(t, "postgres", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '"+w.db+"'")
			}
			w.fenceIsFree()
			for _, e := range w.entries() {
				if !strings.HasPrefix(e, partialPrefix) {
					t.Errorf("%s in the folder", e)
				}
			}
			w.finished()
			if e := w.entries(); len(e) != 1 {
				t.Errorf("the next run did not clear the rest: %v", e)
			}
		})
	}
}

func TestPGKilledDump(t *testing.T) {
	w := newWorld(t, 5)
	w.at("dumping", 0, func() {
		for _, pid := range dumps() {
			syscall.Kill(pid, syscall.SIGKILL)
		}
	})
	w.failed("dump_failed")
}

// What exists is backed up, under a result of
// its own, only when the same files had the same problem in every attempt.
func (w *world) notComplete(want map[string]string) (string, *copydb.Manifest) {
	w.t.Helper()
	err := w.run()
	l := w.last()
	if code(err) != "not_complete" || l.Event != "not_complete" || l.Complete == nil || *l.Complete || l.Missing+l.Damaged != len(want) || !strings.HasSuffix(l.Backup, ".not-complete") {
		w.t.Fatalf("%v %+v %s", err, l, w.failure())
	}
	if strings.Contains(w.out.String(), `"done"`) || strings.Contains(w.out.String(), `"complete":true`) {
		w.t.Error("the output says done")
	}
	dir, m := w.restore(l, false)
	if len(m.Problems) != len(want) || m.Attempts != maxAttempts {
		w.t.Errorf("manifest: %d problems, %d attempts", len(m.Problems), m.Attempts)
	}
	for _, p := range m.Problems {
		if want[p.Name] != p.Problem || len(p.Attachments) == 0 {
			w.t.Errorf("%+v", p)
		}
		if storeName := strings.Contains(p.Name, "/") && p.Problem != "unsupported_storage"; storeName && p.ExpectedSHA1 != filepath.Base(p.Name) {
			w.t.Errorf("expected SHA-1: %+v", p)
		}
		if damaged := strings.HasPrefix(p.Problem, "wrong_"); damaged != (len(p.StoredSHA256) == 64) {
			w.t.Errorf("SHA-256 of what is stored: %+v", p)
		}
	}
	return dir, m
}

func TestPGMissingBeforeTheBackup(t *testing.T) {
	w := newWorld(t, 10)
	complete, _ := w.finished()
	os.Remove(w.path(w.names[1])) // the file two rows share
	os.Remove(w.path(w.names[4]))
	w.out.Reset()
	dir, m := w.notComplete(map[string]string{w.names[1]: "missing", w.names[4]: "missing"})
	if len(m.Files) != 8 || m.Attachments.InFilestore != 11 {
		t.Errorf("%d files", len(m.Files))
	}
	for i, n := range w.names {
		if _, err := os.Stat(filepath.Join(dir, "files", n)); (err == nil) == (i == 1 || i == 4) {
			t.Errorf("file %d: %v", i, err)
		}
	}
	if _, err := os.Stat(filepath.Join(complete, copydb.ManifestFile)); err != nil {
		t.Errorf("a backup that is not complete replaced a complete one: %v", err)
	}
}

func TestPGDamagedFiles(t *testing.T) {
	w := newWorld(t, 10)
	write(t, w.path(w.names[2]), "content X") // same size
	write(t, w.path(w.names[3]), "short")
	dir, m := w.notComplete(map[string]string{w.names[2]: "wrong_hash", w.names[3]: "wrong_size"})
	if len(m.Files) != 10 {
		t.Errorf("%d files", len(m.Files))
	}
	if b, _ := os.ReadFile(filepath.Join(dir, "files", w.names[3])); string(b) != "short" {
		t.Errorf("the damaged file is not kept as it was: %q", b)
	}
}

// Lost during the copy, with its row deleted after the snapshot: a fresh snapshot settles it.
func TestPGLostDuringTheCopyIsRetried(t *testing.T) {
	w := newWorld(t, 10)
	gone := w.names[5]
	w.at("snapshot", 1, func() {
		sql(t, w.db, "DELETE FROM ir_attachment WHERE store_fname = '"+gone+"'")
		os.Remove(w.path(gone))
	})
	dir, m := w.finished()
	if m.Attempts != 2 || len(m.Files) != 9 {
		t.Errorf("%d attempts, %d files", m.Attempts, len(m.Files))
	}
	if _, err := os.Stat(filepath.Join(dir, "files", gone)); err == nil {
		t.Error("a file outside the snapshot is in the backup")
	}
	if len(w.entries()) != 1 {
		t.Errorf("%v", w.entries())
	}
}

// A file copied by the first attempt whose row is gone in the second is not part of the backup.
func TestPGEarlierCopiesArePruned(t *testing.T) {
	w := newWorld(t, 10)
	w.at("copied", 1, func() { sql(t, w.db, "DELETE FROM ir_attachment WHERE store_fname = '"+w.names[0]+"'") })
	write(t, w.path(w.names[7]), "content X")
	w.job.retryPause = 0
	hook := w.job.hook
	w.job.hook = func(p string, n int) {
		hook(p, n)
		if p == "copied" && n == 1 {
			write(t, w.path(w.names[7]), "content 7") // the file is whole again
		}
	}
	if _, m := w.finished(); m.Attempts != 2 || len(m.Files) != 9 {
		t.Errorf("%d attempts, %d files", m.Attempts, len(m.Files))
	}
}

func TestPGUnreadableFileIsAFailure(t *testing.T) {
	w := newWorld(t, 5)
	os.Chmod(w.path(w.names[2]), 0)
	w.failed("files_unreadable")
	if !strings.Contains(w.failure(), w.names[2]) {
		t.Errorf("the file is not named: %s", w.failure())
	}
}

func TestPGFilestoreGone(t *testing.T) {
	w := newWorld(t, 5)
	os.Rename(w.store(), w.store()+"-moved")
	w.failed("files_unreadable")
}

// A name that is not one of Odoo's is listed and never opened.
func TestPGAttachmentsKeptElsewhere(t *testing.T) {
	w := newWorld(t, 3)
	write(t, filepath.Join(w.job.Data, "filestore", "secret"), "SECRET")
	want := map[string]string{"cloud_storage": "unsupported_storage"}
	for _, name := range []string{"../secret", "/etc/passwd", "s3://bucket/x", `aa/x\ny`} {
		want[name] = "unsupported_storage"
		sql(t, w.db, "INSERT INTO ir_attachment (store_fname) VALUES (E'"+name+"')")
	}
	sql(t, w.db, "INSERT INTO ir_attachment (type) VALUES ('cloud_storage')")
	_, m := w.notComplete(want)
	if len(m.Files) != 3 {
		t.Errorf("%d files", len(m.Files))
	}
	w.nothingFrom("SECRET")
}

func (w *world) nothingFrom(secret string) {
	w.t.Helper()
	filepath.WalkDir(w.job.Folder, func(p string, d fs.DirEntry, _ error) error {
		if d.Type().IsRegular() {
			if b, _ := os.ReadFile(p); bytes.Contains(b, []byte(secret)) {
				w.t.Errorf("%s holds another folder's data", p)
			}
		}
		return nil
	})
}

// The database's own folder is a folder of Odoo's user, who may swap it for a link at any time.
func TestPGFolderSwappedForALink(t *testing.T) {
	for name, swap := range map[string]func(w *world, away string){
		"to another database": func(w *world, _ string) { os.Rename(w.store(), w.store()+"-old"); os.Symlink("beta", w.store()) },
		"to another folder":   func(w *world, away string) { os.Rename(w.store(), w.store()+"-old"); os.Symlink(away, w.store()) },
		"to /etc":             func(w *world, _ string) { os.Rename(w.store(), w.store()+"-old"); os.Symlink("/etc", w.store()) },
		"the filestore": func(w *world, away string) {
			os.Rename(filepath.Join(w.job.Data, "filestore"), filepath.Join(w.job.Data, "old"))
			os.Symlink(filepath.Dir(away), filepath.Join(w.job.Data, "filestore"))
		},
		"one file": func(w *world, away string) {
			os.MkdirAll(w.path("aa"), 0o755)
			os.Symlink(filepath.Join(away, "aa", sha), w.path("aa/"+sha))
		},
		"its folder": func(w *world, away string) { os.Symlink(filepath.Join(away, "aa"), w.path("aa")) },
	} {
		for _, when := range []string{"before", "during"} {
			t.Run(name+" "+when, func(t *testing.T) {
				w := newWorld(t, 0)
				w.put("mine")
				away := filepath.Join(filepath.Dir(w.job.Data), "away", w.db)
				write(t, filepath.Join(away, "aa", sha), "BETA-PASSWORD")
				write(t, filepath.Join(w.job.Data, "filestore", "beta", "aa", sha), "BETA-PASSWORD")
				sql(t, w.db, "INSERT INTO ir_attachment (store_fname) VALUES ('aa/"+sha+"')")
				if when == "before" {
					swap(w, away)
				}
				w.job.hook = func(p string, n int) {
					if p == "snapshot" && n == 1 && when == "during" {
						swap(w, away)
					}
					w.nothingFrom("BETA-PASSWORD")
				}
				if l := w.failed(map[bool]string{true: "unsupported_storage", false: "files_unreadable"}[name == "one file" || name == "its folder"]); l.Complete != nil {
					t.Errorf("%+v", l)
				}
			})
		}
	}
}

// Everything that is not "the same file missing or damaged every time" is a failure.
func TestPGNotTheSameProblemEveryTime(t *testing.T) {
	w := newWorld(t, 10) // a file that was there in the first attempt
	os.Remove(w.path(w.names[0]))
	w.at("copied", 1, func() { os.Remove(w.path(w.names[5])) })
	w.failed("files_changed")

	w = newWorld(t, 10) // damaged first, missing later
	write(t, w.path(w.names[0]), "content X")
	w.at("copied", 1, func() { os.Remove(w.path(w.names[0])) })
	w.failed("files_changed")

	w = newWorld(t, 10) // a new gap in the last attempt
	os.Remove(w.path(w.names[0]))
	w.at("copied", 2, func() { os.Remove(w.path(w.add("late"))) })
	w.failed("files_changed")
}

func TestPGNoFileAtAll(t *testing.T) {
	w := newWorld(t, 10)
	os.RemoveAll(w.store())
	os.MkdirAll(w.store(), 0o700)
	w.failed("no_files_found")
}

func TestPGVerifiedCopiesAreKept(t *testing.T) {
	w := newWorld(t, 1000)
	os.Remove(w.path(w.names[500]))
	times := func(dir string) map[string]time.Time {
		out := map[string]time.Time{}
		for _, n := range w.names {
			if i, err := os.Stat(filepath.Join(dir, "files", n)); err == nil {
				out[n] = i.ModTime()
			}
		}
		return out
	}
	var first map[string]time.Time
	w.at("copied", 1, func() { first = times(filepath.Join(w.job.Folder, w.entries()[0])) })
	dir, _ := w.notComplete(map[string]string{w.names[500]: "missing"})
	if last := times(dir); len(first) != 999 || !maps.Equal(first, last) {
		t.Errorf("%d files in the first attempt, %d in the end, or some were copied again", len(first), len(last))
	}
}

// The transfer job's user reads and deletes a finished backup through the folder's group.
func TestPGFolderBelongsToTheTransferGroup(t *testing.T) {
	w := newWorld(t, 5)
	group := -1
	groups, _ := os.Getgroups()
	for _, g := range groups {
		if g != os.Getegid() {
			group = g
		}
	}
	if group < 0 {
		t.Fatal("run this with a second group")
	}
	os.Chown(w.job.Folder, -1, group)
	os.Chmod(w.job.Folder, 0o770|fs.ModeSetgid)
	dir, _ := w.finished()
	filepath.WalkDir(dir, func(p string, d fs.DirEntry, _ error) error {
		i, _ := d.Info()
		want := fs.FileMode(0o640) // the transfer job's group reads
		if d.IsDir() {
			want = 0o750
		}
		if i.Mode().Perm() != want || int(i.Sys().(*syscall.Stat_t).Gid) != group {
			t.Errorf("%s: %v, group %d", p, i.Mode(), i.Sys().(*syscall.Stat_t).Gid)
		}
		return nil
	})
}

// sending marks a backup as the agent does before its transfer.
func (w *world) sending(backup string) {
	write(w.t, filepath.Join(w.job.Request, SendingMark+filepath.Base(backup)), "")
}

// One finished backup waits in the folder, never a row of them.
func TestPGOneFinishedBackup(t *testing.T) {
	w := newWorld(t, 5)
	write(t, filepath.Join(w.job.Folder, "keep", "x"), "not ours")
	first, _ := w.finished()
	second, _ := w.finished()
	if e := w.entries(); len(e) != 2 || filepath.Join(w.job.Folder, e[0]) != second {
		t.Fatalf("%v after %s and %s", e, first, second)
	}
	w.sending(second) // the transfer job is reading it
	w.finished()
	if e := w.entries(); len(e) != 3 {
		t.Fatalf("%v", e)
	}
	os.RemoveAll(second)

	os.Remove(w.path(w.names[0]))
	w.notComplete(map[string]string{w.names[0]: "missing"})
	w.notComplete(map[string]string{w.names[0]: "missing"})
	if e := w.entries(); len(e) != 3 { // the complete one and the newest that is not
		t.Fatalf("%v", e)
	}
}

// A finished backup that nobody has sent yet is never given up for lack of room: the new run stops
// before it writes anything, and says why. The same while that backup is being sent.
func TestPGNoRoomBesideAnUnsentBackup(t *testing.T) {
	for _, mark := range []bool{false, true} {
		w := newWorld(t, 5)
		dir, m := w.finished()
		sum := w.last().ManifestSHA256
		if mark {
			w.sending(dir)
		}
		w.job.disk = func(string) (free, total uint64, err error) {
			if _, err := os.Stat(dir); err == nil {
				return 1000, 1000, nil
			}
			return 1 << 40, 1 << 40, nil
		}
		w.at("snapshot", 0, func() { t.Error("the run went on to write") })
		err := w.run()
		if l := w.last(); code(err) != "unsent_backup_waiting" || l.Event != "failed" || l.Error != "unsent_backup_waiting" {
			t.Errorf("sending %v: %v %+v", mark, err, l)
		}
		if e := w.entries(); len(e) != 1 || filepath.Join(w.job.Folder, e[0]) != dir {
			t.Fatalf("sending %v: %v in the folder", mark, e)
		}
		if again, err := copydb.Check(t.Context(), dir, sum, t.TempDir()); err != nil || again.Cutoff != m.Cutoff {
			t.Errorf("sending %v: the waiting backup changed: %v", mark, err)
		}
		w.fenceIsFree()
		os.RemoveAll(dir) // it was sent
		w.job.hook = nil
		w.finished()
	}
}

// A kill at any moment leaves one backup whose end line SHISO has seen.
func TestPGOldBackupGoesOnlyAfterTheNewOneIsReported(t *testing.T) {
	w := newWorld(t, 5)
	first, _ := w.finished()
	w.job.Out = writerFunc(func(b []byte) (int, error) {
		if _, err := os.Stat(first); err != nil {
			t.Errorf("the old backup was gone before the line %s", b)
		}
		return w.out.Write(b)
	})
	removing := false
	w.at("removing", 0, func() { // a kill here must not leave half a backup that looks finished
		removing = true
		for _, e := range w.entries() {
			if e == filepath.Base(first) {
				t.Error("the old backup is being deleted under its finished name")
			}
		}
	})
	w.finished()
	if _, err := os.Stat(first); err == nil || !removing || len(w.entries()) != 1 {
		t.Errorf("the old backup is still there: %v, removing %v", w.entries(), removing)
	}

	w.job.Out = w.out
	second := filepath.Join(w.job.Folder, w.entries()[0]) // its transfer starts while the next run works
	w.at("copied", 0, func() { w.sending(second) })
	w.finished()
	if _, err := os.Stat(filepath.Join(second, copydb.ManifestFile)); err != nil {
		t.Errorf("a backup that is being sent was removed: %v", err)
	}
}

// notCompleteWaiting makes a backup with one file missing that nobody has sent, and adds to its size.
func notCompleteWaiting(t *testing.T, more int) (*world, string) {
	w := newWorld(t, 5)
	os.Remove(w.path(w.names[0]))
	dir, _ := w.notComplete(map[string]string{w.names[0]: "missing"})
	write(t, filepath.Join(dir, "ballast"), strings.Repeat("x", more))
	return w, dir
}

// While there is room for both, a backup that is not complete stays until the next one is reported: a
// run that fails then costs nothing.
func TestPGNotCompleteBackupStaysUntilTheNextIsReported(t *testing.T) {
	w, first := notCompleteWaiting(t, 0)
	w.at("dumped", 0, func() { w.cut(fenceApp)() })
	if err := w.run(); code(err) != "fence_lost" {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(first, copydb.ManifestFile)); err != nil {
		t.Errorf("a failed run removed the only backup: %v", err)
	}
	w.job.hook = nil
	w.job.Out = writerFunc(func(b []byte) (int, error) {
		if _, err := os.Stat(first); err != nil {
			t.Errorf("the old backup was gone before the line %s", b)
		}
		return w.out.Write(b)
	})
	second, _ := w.notComplete(map[string]string{w.names[0]: "missing"})
	if e := w.entries(); len(e) != 1 || filepath.Join(w.job.Folder, e[0]) != second {
		t.Errorf("%v in the folder, the new one is %s", e, second)
	}
}

// Without room for both, the one that is not complete goes before the new one is written; but not when
// that would not make room enough, and not while it is being sent.
func TestPGNoRoomBesideANotCompleteBackup(t *testing.T) {
	for _, c := range []struct {
		size    int // of the old backup; a new one needs some 8 MB for the database
		sending bool
		want    string
	}{
		{100 << 20, false, "not_complete"},
		{1 << 20, false, "storage_full"},
		{100 << 20, true, "unsent_backup_waiting"},
	} {
		w, first := notCompleteWaiting(t, c.size)
		if c.sending {
			w.sending(first)
		}
		w.job.disk = func(string) (free, total uint64, err error) {
			if _, err := os.Stat(first); err == nil {
				return 1 << 20, 0, nil
			}
			return 1<<20 + uint64(c.size), 0, nil
		}
		w.at("snapshot", 1, func() {
			if _, err := os.Stat(first); err == nil {
				t.Errorf("%+v: the old backup is still there while the new one is written", c)
			}
		})
		if err := w.run(); code(err) != c.want {
			t.Errorf("%+v: %v", c, err)
		}
		if e := w.entries(); len(e) != 1 || (filepath.Join(w.job.Folder, e[0]) == first) != (c.want != "not_complete") {
			t.Errorf("%+v: %v in the folder, the old one was %s", c, e, first)
		}
	}
}

type writerFunc func([]byte) (int, error)

func (f writerFunc) Write(b []byte) (int, error) { return f(b) }

// Odoo names a file after its SHA-1, so a row without a checksum still says what the file must be.
func TestPGNoChecksumInTheRow(t *testing.T) {
	w := newWorld(t, 5)
	sql(t, w.db, "UPDATE ir_attachment SET checksum = NULL, file_size = NULL")
	w.finished()
	write(t, w.path(w.names[2]), "content X")
	w.notComplete(map[string]string{w.names[2]: "wrong_hash"})
}

// Damage anywhere in the dump, not only in the attachment rows.
func TestPGDamagedDump(t *testing.T) {
	for name, damage := range map[string]func(b []byte) []byte{
		"changed": func(b []byte) []byte { copy(b[len(b)/2:], "damaged!"); return b },
		"cut off": func(b []byte) []byte { return b[:len(b)/2] },
	} {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t, 3)
			sql(t, w.db, "CREATE TABLE zz_other AS SELECT md5(random()::text) || md5(random()::text) AS x FROM generate_series(1, 20000)")
			w.at("dumped", 0, func() {
				p := filepath.Join(w.job.Folder, w.entries()[0], copydb.DumpFile)
				b, _ := os.ReadFile(p)
				os.WriteFile(p, damage(b), 0o600)
			})
			w.failed("check_failed")
		})
	}
}

// A name that looks like connection settings is only a name.
func TestPGDatabaseNamedLikeASetting(t *testing.T) {
	w := newWorld(t, 3)
	odd := "dbname=" + w.db + "x"
	sql(t, "postgres", "CREATE DATABASE "+w.db+"x OWNER "+owner)
	defer trySQL(t, "postgres", "DROP DATABASE "+w.db+"x")
	sql(t, "postgres", "ALTER DATABASE "+w.db+" RENAME TO \""+odd+"\"")
	defer sql(t, "postgres", "ALTER DATABASE \""+odd+"\" RENAME TO "+w.db)
	os.Rename(w.store(), filepath.Join(w.job.Data, "filestore", odd))
	w.job.DB.Name = odd
	if _, m := w.finished(); m.Database.Name != odd || len(m.Files) != 3 {
		t.Errorf("%+v", m.Database)
	}
}

// The unit's environment stays with the job, also when it only asks for a program's version.
func TestPGProgramsGetNoEnvironmentOfTheJob(t *testing.T) {
	w := newWorld(t, 1)
	bin, _ := pg(t)
	base := t.TempDir()
	dir := filepath.Join(base, filepath.Base(filepath.Dir(bin)), "bin")
	os.MkdirAll(dir, 0o755)
	seen := filepath.Join(base, "seen")
	for _, name := range []string{"psql", "pg_dump", "pg_restore"} {
		os.WriteFile(filepath.Join(dir, name), []byte("#!/bin/sh\nenv | sed \"s/^/$(basename $0) $1 /\" >>"+seen+"\nexec "+bin+"/"+name+" \"$@\"\n"), 0o755)
	}
	w.job.pgDirs = []string{filepath.Join(base, "*", "bin")}
	t.Setenv("PGOPTIONS", "from-the-job")
	t.Setenv("LD_LIBRARY_PATH", "/from-the-job")
	w.finished()
	b, _ := os.ReadFile(seen)
	for _, program := range []string{"psql", "pg_dump --version", "pg_dump -w", "pg_restore"} {
		if !strings.Contains(string(b), "\n"+program) && !strings.HasPrefix(string(b), program) {
			t.Errorf("%s did not run", program)
		}
	}
	for _, l := range strings.Split(string(b), "\n") {
		if strings.Contains(l, "from-the-job") {
			t.Error(l)
		}
	}
}

func TestPGSettingsOfTheClientDoNotReachTheJob(t *testing.T) {
	w := newWorld(t, 3)
	home := t.TempDir()
	write(t, filepath.Join(home, ".psqlrc"), "\\echo hello\n\\q\n")
	t.Setenv("HOME", home)
	t.Setenv("PSQLRC", filepath.Join(home, ".psqlrc"))
	t.Setenv("PGDATABASE", "postgres")
	for _, name := range []string{"statement_timeout", "lock_timeout", "idle_in_transaction_session_timeout", "transaction_timeout"} {
		if sql(t, w.db, "SELECT count(*) FROM pg_settings WHERE name = '"+name+"'") == "1" {
			sql(t, "postgres", "ALTER DATABASE "+w.db+" SET "+name+" = '1500ms'")
		}
	}
	w.at("copied", 0, func() { time.Sleep(3 * time.Second) })
	w.finished()
}

// What a restore test needs and nobody can add to a backup later.
func TestPGManifestForTheRestoreTest(t *testing.T) {
	w := newWorld(t, 3)
	_, m := w.finished()
	d := m.Database
	if d.Size < 1<<20 || d.Encoding != "UTF8" || d.Collate != "C" || d.CType != "C" || d.Extensions["plpgsql"] == "" || !strings.HasPrefix(m.PGDumpVersion, "pg_dump (PostgreSQL) ") {
		t.Errorf("%+v %q", d, m.PGDumpVersion)
	}
	if m.Records["res_users"] != 2 || m.Records["res_partner"] != 1 || m.Records["res_company"] != 0 || m.Records["ir_attachment"] != 6 || !m.NewestRecord.Equal(time.Date(2026, 2, 3, 4, 5, 6, 0, time.UTC)) {
		t.Errorf("%+v %v", m.Records, m.NewestRecord)
	}
}

// The disk has no room.
func TestPGStorageFull(t *testing.T) {
	w := newWorld(t, 5)
	w.job.disk = func(string) (free, total uint64, err error) { return 1000, 2000, nil }
	w.failed("storage_full")
	if len(w.entries()) != 0 {
		t.Errorf("written: %v", w.entries())
	}
}

// No pg_dump of the server's major version.
func TestPGNoClientOfTheSameMajor(t *testing.T) {
	w := newWorld(t, 1)
	bin, _ := pg(t)
	other := filepath.Join(t.TempDir(), "99")
	os.MkdirAll(other, 0o755)
	os.Symlink(bin, filepath.Join(other, "bin"))
	w.job.pgDirs = []string{filepath.Join(filepath.Dir(other), "*", "bin")}
	if l := w.failed("pg_dump_version_missing"); l.PostgresMajor == 0 {
		t.Errorf("%+v", l)
	}
}

// The sizes are those of the files, and the disk is watched while the backup is written.
func TestPGSpaceIsMeasured(t *testing.T) {
	w := newWorld(t, 0)
	w.add(strings.Repeat("x", 20<<20))
	sql(t, w.db, "UPDATE ir_attachment SET file_size = NULL")
	w.job.disk = func(string) (free, total uint64, err error) { return 15 << 20, 15 << 20, nil }
	w.failed("storage_full")

	w = newWorld(t, 5)
	var full atomic.Bool
	w.job.disk = func(string) (free, total uint64, err error) {
		if full.Load() {
			return 9, 100, nil
		}
		return 1 << 40, 1 << 40, nil
	}
	w.at("dumping", 0, func() { full.Store(true); time.Sleep(3 * diskPoll) }) // another program fills it
	w.failed("storage_full")
}

func (w *world) cut(app string) func() {
	return func() {
		if got := sql(w.t, "postgres", "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = '"+w.db+"' AND application_name = '"+app+"'"); got != "1" {
			w.t.Errorf("cut %s sessions of %s", got, app)
		}
	}
}

// A cut fence or snapshot session.
func TestPGCutSessions(t *testing.T) {
	w := newWorld(t, 5)
	w.at("copied", 0, w.cut(fenceApp))
	w.failed("fence_lost")

	w = newWorld(t, 5) // also when the lost fence cost files: never "not complete"
	w.at("snapshot", 0, func() { w.cut(fenceApp)(); os.Remove(w.path(w.names[0])) })
	w.failed("fence_lost")

	w = newWorld(t, 5)
	w.at("snapshot", 0, w.cut(snapshotApp))
	w.failed("dump_failed")
}

// The cancel file.
func TestPGCancel(t *testing.T) {
	w := newWorld(t, 50)
	w.at("dumping", 0, func() {
		write(t, filepath.Join(w.job.Request, "cancel-"+strings.Repeat("cd", 16)), "")
	})
	w.finished()
	before := w.entries()

	w.out.Reset()
	w.at("dumping", 0, func() {
		write(t, filepath.Join(w.job.Request, "cancel-"+w.job.InvocationID), "")
		time.Sleep(3 * cancelPoll)
	})
	if err := w.run(); code(err) != "cancelled" || w.last().Error != "cancelled" {
		t.Fatalf("%v %+v", err, w.last())
	}
	w.fenceIsFree()
	if got := w.entries(); strings.Join(got, " ") != strings.Join(before, " ") {
		t.Errorf("%v, before %v", got, before)
	}
}

func TestPGCancelWhileWaitingForTheCleanup(t *testing.T) {
	w := newWorld(t, 1)
	w.busyCleanup(8 * time.Second)
	write(t, filepath.Join(w.job.Request, "cancel-"+w.job.InvocationID), "")
	start := time.Now()
	if err := w.run(); code(err) != "cancelled" || time.Since(start) > 4*time.Second {
		t.Fatalf("%v after %v", err, time.Since(start))
	}
}

func TestPGOneJobPerFolder(t *testing.T) {
	w := newWorld(t, 3)
	second := ""
	var out bytes.Buffer
	w.at("copied", 0, func() {
		other := *w.job
		other.hook, other.Out = nil, &out
		second = code(other.Run(t.Context()))
	})
	w.finished()
	if second != "already_running" || !strings.HasPrefix(out.String(), `{"v":1,"event":"started"`) {
		t.Errorf("second job: %q %s", second, &out)
	}
}

func TestPGTimeLimit(t *testing.T) {
	w := newWorld(t, 5)
	w.job.limit = time.Second
	w.at("copied", 0, func() { time.Sleep(2 * time.Second) })
	w.failed("time_limit")
}

// Level 2 names what is wrong with a backup that was changed afterwards.
func TestPGRestoreCheckFindsDamage(t *testing.T) {
	w := newWorld(t, 5)
	dir, _ := w.finished()
	sum := w.last().ManifestSHA256
	file := filepath.Join(dir, "files", w.names[2])
	whole, _ := os.ReadFile(file)
	check := func(what, name string) {
		t.Helper()
		_, err := copydb.Check(t.Context(), dir, sum, t.TempDir())
		e, _ := err.(*copydb.Error)
		if e == nil || e.Code != "check_failed" || !regexp.MustCompile(name).MatchString(fmt.Sprint(e.Files, e.Detail)) {
			t.Errorf("%s: %+v", what, e)
		}
	}
	os.Remove(file)
	check("missing", w.names[2])
	os.WriteFile(file, []byte("content X"), 0o600)
	check("changed", w.names[2])
	os.WriteFile(file, whole, 0o600)
	extra := filepath.Join(dir, "files", "aa", sha)
	write(t, extra, "x")
	check("extra", sha)
	os.Remove(extra)
	manifest, _ := os.ReadFile(filepath.Join(dir, copydb.ManifestFile))
	os.WriteFile(filepath.Join(dir, copydb.ManifestFile), bytes.Replace(manifest, []byte(`"complete":true`), []byte(`"complete":false`), 1), 0o600)
	check("manifest", "manifest") // against the hash of the done line, not a file in the folder
	os.WriteFile(filepath.Join(dir, copydb.ManifestFile), manifest, 0o600)
	dump, _ := os.ReadFile(filepath.Join(dir, copydb.DumpFile))
	dump[len(dump)-1] ^= 1
	os.WriteFile(filepath.Join(dir, copydb.DumpFile), dump, 0o600)
	check("dump", copydb.DumpFile)
	dump[len(dump)-1] ^= 1
	os.WriteFile(filepath.Join(dir, copydb.DumpFile), dump, 0o600)
	if _, err := copydb.Check(t.Context(), dir, sum, t.TempDir()); err != nil {
		t.Errorf("whole again: %v", err)
	}
}
