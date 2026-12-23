//go:build realodoo

package backup

// The engine against a running Odoo, with its own scheduler doing the cleanup. Started by
// scripts/acceptance/backup_capture.sh <version>, which also runs backup_capture_odoo.py inside Odoo: that script
// makes the load and does what a user would click, on request (a file in the shared folder).

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

type odoo struct {
	t      *testing.T
	db     string
	shared string // the folder backup_capture_odoo.py watches
	folder string
}

func newOdoo(t *testing.T) *odoo {
	o := &odoo{t: t, db: os.Getenv("BACKUP_CAPTURE_DB"), shared: os.Getenv("BACKUP_CAPTURE_SHARED")}
	if o.db == "" || o.shared == "" {
		t.Fatal("run scripts/acceptance/backup_capture.sh")
	}
	o.folder = t.TempDir()
	return o
}

func (o *odoo) job(out *bytes.Buffer) *Job {
	o.t.Helper()
	env := map[string]string{"INVOCATION_ID": strings.Repeat("ab", 16), "SHISO_JOB_TEMPLATE": Template}
	j, err := New([]string{"--database", o.db, "--role", "odoo", "--filestore", os.Getenv("BACKUP_CAPTURE_FILESTORE")}, func(k string) string { return env[k] }, out)
	if err != nil {
		o.t.Fatal(err)
	}
	j.Request, j.Folder, j.fenceWait = o.shared, o.folder, 2*time.Minute
	return j
}

func (o *odoo) sql(q string) string { o.t.Helper(); return o.sqlIn(o.db, q) }

func (o *odoo) sqlIn(db, q string) string {
	o.t.Helper()
	var got []string
	bin, err := copydb.ClientDir(copydb.ClientDirs, 0)
	if err != nil {
		o.t.Fatal(err)
	}
	s, err := copydb.Conn{Host: "/run/postgresql", Port: 5432, Role: "odoo", Name: db}.Open(o.t.Context(), bin, "test")
	if err != nil {
		o.t.Fatal(err)
	}
	defer s.Close()
	if strings.HasPrefix(q, "SELECT") {
		err = s.Rows(q, func(f []string) error { got = append(got, f[0]); return nil })
	} else {
		err = s.Exec(q + ";\n")
	}
	if err != nil {
		o.t.Fatalf("%s: %v %v", q, err, err.(*copydb.SQLError).Text)
	}
	return strings.Join(got, " ")
}

// ask lets Odoo do something and waits for its answer.
func (o *odoo) ask(what string) string {
	o.t.Helper()
	answer := filepath.Join(o.shared, what+".answer")
	os.Remove(answer)
	if err := os.WriteFile(filepath.Join(o.shared, what+".ask"), nil, 0o666); err != nil {
		o.t.Fatal(err)
	}
	for deadline := time.Now().Add(90 * time.Second); time.Now().Before(deadline); time.Sleep(100 * time.Millisecond) {
		if b, err := os.ReadFile(answer); err == nil {
			return string(b)
		}
	}
	o.t.Fatalf("Odoo did not answer %s", what)
	return ""
}

const cleanupID = "(SELECT res_id FROM public.ir_model_data WHERE module = 'base' AND name = 'autovacuum_job')"

// trigger asks Odoo's scheduler for the cleanup now, as Odoo's own _trigger does: the scheduler
// listens on the database postgres, and without this it looks only once a minute.
func (o *odoo) trigger() {
	o.sql("INSERT INTO public.ir_cron_trigger (cron_id, call_at) VALUES (" + cleanupID + ", now() AT TIME ZONE 'UTC')")
	o.sqlIn("postgres", "NOTIFY cron_trigger, '"+o.db+"'")
}

// orphan makes a file that the next cleanup deletes: its attachment is gone. ask() makes it old
// enough for Odoo 20, which keeps such files for a while.
func (o *odoo) orphan() string {
	o.t.Helper()
	for range 5 { // a cleanup that was asked for earlier may take one right away
		name := o.ask("orphan")
		if !copydb.StoreName.MatchString(name) {
			o.t.Fatalf("orphan %q", name)
		}
		if o.exists(name) {
			return name
		}
	}
	o.t.Fatal("every new orphan was gone at once")
	return ""
}

func (o *odoo) exists(name string) bool {
	_, err := os.Stat(filepath.Join(dataPath, os.Getenv("BACKUP_CAPTURE_FILESTORE"), o.db, name))
	return err == nil
}

func (o *odoo) goneWithin(name string, d time.Duration) bool {
	for deadline := time.Now().Add(d); time.Now().Before(deadline); time.Sleep(100 * time.Millisecond) {
		if !o.exists(name) {
			return true
		}
	}
	return false
}

// The cleanup waits, with the control first: without a backup the same trigger does delete the file.
func TestOdooCleanupWaitsForTheBackup(t *testing.T) {
	o := newOdoo(t)
	const window = 15 * time.Second // how long the cleanup gets to show itself during the backup
	control := o.orphan()
	start := time.Now()
	o.trigger()
	if !o.goneWithin(control, window/2) {
		t.Fatal("control: the cleanup did not run in time without a backup")
	}
	fmt.Printf("without a backup the cleanup deletes the file after %v\n", time.Since(start).Round(10*time.Millisecond))
	during := o.orphan()
	var out bytes.Buffer
	j := o.job(&out)
	j.hook = func(p string, _ int) {
		if p != "copied" {
			return
		}
		o.trigger()
		if o.goneWithin(during, window) {
			t.Error("the cleanup ran during the backup")
		}
		if got := o.ask("manual"); !strings.HasPrefix(got, "refused: UserError") {
			t.Errorf("Run manually during a backup: %q", got)
		}
		if got := o.ask("upload"); got != "ok" {
			t.Errorf("an upload during a backup: %q", got)
		}
		if !o.exists(during) {
			t.Error("the file is gone")
		}
	}
	if err := j.Run(t.Context()); err != nil {
		t.Fatalf("%v %s", err, &out)
	}
	o.trigger()
	if !o.goneWithin(during, 90*time.Second) {
		t.Error("the cleanup did not run after the backup")
	}
}

// A cleanup that the scheduler is running holds the row; an open transaction on ir_attachment (or, on
// Odoo 20, on a row it wants) keeps it busy for a while.
func TestOdooBackupWaitsForARunningCleanup(t *testing.T) {
	o := newOdoo(t)
	if got := o.ask("slowcleanup"); got != "ok" {
		t.Fatal(got)
	}
	o.trigger()
	o.cleanupIsBlocked()
	var out bytes.Buffer
	j := o.job(&out)
	j.fenceWait = time.Second
	if err := j.Run(t.Context()); code(err) != "cleanup_busy" {
		t.Errorf("%v, want cleanup_busy", err)
	}
	if got := o.ask("slowcleanup-end"); got != "ok" {
		t.Fatal(got)
	}
	j = o.job(&out)
	if err := j.Run(t.Context()); err != nil {
		t.Errorf("after the cleanup: %v %s", err, &out)
	}
}

// cleanupIsBlocked waits until a cleanup hangs on what slowcleanup or manualcleanup holds. After 10 s
// Odoo 17 to 19 give up on that lock.
func (o *odoo) cleanupIsBlocked() {
	o.t.Helper()
	for range 600 {
		if o.sql("SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a USING (pid) WHERE a.datname = current_database() AND NOT l.granted") != "0" {
			return
		}
		time.Sleep(100 * time.Millisecond)
	}
	o.t.Fatal("no cleanup is running")
}

// "Run manually" pressed before the backup starts. Odoo 17 and 18 have lost the row lock by the time
// they delete files, so the backup does not wait: here the cleanup deletes a file of the backup's
// snapshot, before it is copied and after. Odoo 19 and 20 keep the lock and the backup waits.
func TestOdooManualCleanupStartedBeforeTheBackup(t *testing.T) {
	version := os.Getenv("BACKUP_CAPTURE_VERSION")
	for _, point := range []string{"snapshot", "copied"} {
		o := newOdoo(t)
		name := o.ask("manualcleanup") // its attachment is deleted, but not committed yet
		if !copydb.StoreName.MatchString(name) || !o.exists(name) {
			t.Fatalf("%q", name)
		}
		o.cleanupIsBlocked()
		free := o.sql("SELECT count(*) FROM (SELECT 1 FROM public.ir_cron WHERE id = "+cleanupID+" FOR NO KEY UPDATE SKIP LOCKED) x") == "1"
		if want := version == "17.0" || version == "18.0"; free != want {
			t.Fatalf("the row is free: %v, on %s", free, version)
		}
		var out bytes.Buffer
		if !free {
			j := o.job(&out)
			j.fenceWait = time.Second
			if err := j.Run(t.Context()); code(err) != "cleanup_busy" {
				t.Errorf("%v, want cleanup_busy", err)
			}
			o.ask("manualcleanup-end")
		}
		j := o.job(&out)
		reached := false
		j.hook = func(p string, n int) {
			if !free || p != point || n != 1 {
				return
			}
			reached = true
			o.ask("manualcleanup-end")
			if !o.goneWithin(name, 8*time.Second) {
				t.Error("the cleanup did not delete the file during the backup")
			}
		}
		if err := j.Run(t.Context()); err != nil {
			t.Fatalf("%s: %v %s", point, err, &out)
		}
		m := o.restored(&out)
		attempts, listed := 1, free && point == "copied" // copied before it was deleted: part of the snapshot
		if free && point == "snapshot" {
			attempts = 2
		}
		found := slices.ContainsFunc(m.Files, func(f copydb.File) bool { return f.Name == name })
		if reached != free || m.Attempts != attempts || found != listed || !m.Complete {
			t.Errorf("%s: reached %v, %d attempts, file in the backup %v, complete %v", point, reached, m.Attempts, found, m.Complete)
		}
		// On 17 and 18 the button ends with an error, after its cleanup, because the backup has the row by then.
		if got := o.ask("manualcleanup-result"); got != "ran" && !(free && strings.HasPrefix(got, "error: UserError(")) {
			t.Errorf("Run manually: %q", got)
		}
		fmt.Printf("Odoo %s, Run manually before the backup, file deleted at %q: the row was free %v, %d attempt(s), restored exactly\n", version, point, free, m.Attempts)
	}
}

// A file that Odoo itself lost, with no backup running: listed, and the backup is not complete.
func TestOdooLostAFileItself(t *testing.T) {
	version := os.Getenv("BACKUP_CAPTURE_VERSION")
	if version != "17.0" && version != "18.0" {
		t.Skip("Odoo 19 and 20 insert the row before they write the file")
	}
	o := newOdoo(t)
	name := o.ask("lost")
	defer o.ask("repair")
	if !copydb.StoreName.MatchString(name) || o.exists(name) || o.sql("SELECT count(*) FROM public.ir_attachment WHERE store_fname = '"+name+"'") != "1" {
		t.Fatalf("Odoo did not lose the file: %q", name)
	}
	var out bytes.Buffer
	if err := o.job(&out).Run(t.Context()); code(err) != "not_complete" {
		t.Fatalf("%v %s", err, &out)
	}
	m := o.restored(&out)
	if m.Complete || len(m.Problems) != 1 || m.Problems[0].Name != name || m.Problems[0].Problem != "missing" {
		t.Fatalf("%+v", m.Problems)
	}
	fmt.Printf("Odoo %s lost a file without a backup running: not complete, that file listed, the other %d restored\n", version, len(m.Files))
}

// restored loads the backup of the last end line into a private PostgreSQL and compares everything.
func (o *odoo) restored(out *bytes.Buffer) *copydb.Manifest {
	o.t.Helper()
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	l := decode(o.t, lines[len(lines)-1])
	if l.Complete == nil || *l.Complete != (l.Event == "done") {
		o.t.Fatalf("%+v", l)
	}
	m, err := copydb.Check(o.t.Context(), filepath.Join(o.folder, l.Backup), l.ManifestSHA256, "/tmp")
	if err != nil {
		o.t.Fatalf("restore: %v %+v", err, err)
	}
	return m
}

// lost lists the attachment files that the database names and Odoo's folder does not have.
func (o *odoo) lost() (names []string) {
	o.t.Helper()
	for _, name := range strings.Fields(o.sql("SELECT DISTINCT store_fname FROM public.ir_attachment WHERE store_fname IS NOT NULL")) {
		if !o.exists(name) {
			names = append(names, name)
		}
	}
	return names
}

// A backup under load restores to exactly its snapshot. At first the cleanup also runs under
// load until the backup pauses it, and Odoo 17 and 18 then lose files on their own: the backup misses
// what was gone when it paused the cleanup and nothing else. Then the cleanup runs first and the load
// starts after it: the backup is complete at the first attempt, with the cleanup triggered all through.
func TestOdooBackupUnderLoadRestoresExactly(t *testing.T) {
	o := newOdoo(t)
	o.folder = filepath.Join(o.shared, "backup") // the last one stays: the script starts a new Odoo on it
	if err := os.Mkdir(o.folder, 0o770); err != nil {
		t.Fatal(err)
	}
	defer o.ask("load-end")
	version := os.Getenv("BACKUP_CAPTURE_VERSION")
	for i := range 6 {
		quiet := i >= 3
		if quiet {
			o.ask("load-end")
		} else {
			o.ask("load")
			time.Sleep(3 * time.Second)
		}
		waste := o.orphan()
		o.trigger()
		if quiet {
			if !o.goneWithin(waste, 30*time.Second) {
				t.Fatal("no cleanup")
			}
			o.ask("repair")
			o.ask("load")
		}
		before, _ := strconv.Atoi(o.ask("operations"))
		var out bytes.Buffer
		var lost []string
		j := o.job(&out)
		j.hook = func(p string, _ int) {
			switch p {
			case "fenced":
				time.Sleep(500 * time.Millisecond) // for an upload that waited for the cleanup
				lost = o.lost()
			case "snapshot", "dumping":
				o.trigger()
			}
		}
		start := time.Now()
		err := j.Run(t.Context())
		took := time.Since(start)
		if code(err) != "not_complete" && err != nil {
			b, _ := os.ReadFile(filepath.Join(o.folder, failureFile))
			t.Fatalf("backup %d: %v %s %s", i, err, &out, b)
		}
		after, _ := strconv.Atoi(o.ask("operations"))
		m := o.restored(&out)
		if len(m.Problems) == 0 != (err == nil) || quiet && len(lost) > 0 || len(lost) == 0 && m.Attempts != 1 || after <= before {
			t.Errorf("backup %d: %v, %d problems, %d attempts, lost before it %v, %d operations during it", i, err, len(m.Problems), m.Attempts, lost, after-before)
		}
		for _, p := range m.Problems {
			if p.Problem != "missing" || !slices.Contains(lost, p.Name) {
				t.Errorf("backup %d: %+v was there when the cleanup was paused", i, p)
			}
		}
		if !quiet { // the control: the cleanup did run, before or after
			if o.trigger(); !o.goneWithin(waste, 30*time.Second) {
				t.Error("no cleanup ran before or after this backup")
			}
		}
		if m.Odoo.MajorVersion != version || m.Odoo.Modules["base"] == "" || m.Database.UUID == "" || len(m.Database.Extensions) == 0 || m.Database.Encoding != "UTF8" ||
			m.Database.Size == 0 || m.Records["res_users"] == 0 || m.NewestRecord.IsZero() || m.PGDumpVersion == "" || m.Fence.CronID == 0 {
			t.Errorf("manifest: %+v %+v %+v", m.Odoo, m.Database, m.Records)
		}
		fmt.Printf("Odoo %s backup %d: %d attachments, %d files, %d attempt(s), %d operations meanwhile, %v, lost by Odoo before it %d, listed %d, the rest restored exactly\n",
			version, i, m.Attachments.Rows, len(m.Files), m.Attempts, after-before, took.Round(10*time.Millisecond), len(lost), len(m.Problems))
	}
}

// decode reads one output line strictly.
func decode(t *testing.T, s string) (l Line) {
	t.Helper()
	d := json.NewDecoder(strings.NewReader(s))
	d.DisallowUnknownFields()
	if err := d.Decode(&l); err != nil || len(s) > 2048 {
		t.Fatalf("bad output line %q: %v", s, err)
	}
	return l
}
