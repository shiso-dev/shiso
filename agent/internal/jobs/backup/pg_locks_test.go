//go:build realpg

package backup

// Odoo never stands still behind a backup that waits for a table.

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"time"
)

// hold keeps a table locked, as an ALTER TABLE does, and waits until it has it.
func (w *world) hold(table string, d time.Duration) {
	w.t.Helper()
	go trySQL(w.t, w.db, fmt.Sprintf("BEGIN; LOCK %s; SELECT pg_sleep(%f)", table, d.Seconds()))
	for range 100 {
		if _, err := trySQL(w.t, w.db, "BEGIN; LOCK "+table+" IN ACCESS SHARE MODE NOWAIT"); err != nil {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	w.t.Fatal("no lock on " + table)
}

func TestPGWaitsOnlyShortlyForATable(t *testing.T) {
	for _, table := range []string{"zz", "res_company"} { // the dump waits for one, the job's own question for the other
		t.Run(table, func(t *testing.T) {
			w := newWorld(t, 2)
			w.job.lockWait = 3 * time.Second
			sql(t, w.db, "CREATE TABLE zz (x int); CREATE TABLE zy (x int)")
			w.hold(table, 25*time.Second)
			done := make(chan error, 1)
			start := time.Now()
			go func() { w.out.Reset(); done <- w.job.Run(context.Background()) }()
			time.Sleep(1500 * time.Millisecond)
			altered := make(chan error, 1)
			go func() { _, err := trySQL(t, w.db, "ALTER TABLE ir_module_module ADD COLUMN y int"); altered <- err }() // it waits for the backup
			time.Sleep(300 * time.Millisecond)
			if out, err := trySQL(t, w.db, "SET lock_timeout = '6s'; SELECT count(*) FROM ir_module_module"); err != nil {
				t.Errorf("a reader still waits behind the backup: %s", out)
			}
			err := <-done
			if took := time.Since(start); code(err) != "table_locked" || w.last().Error != "table_locked" || took > 9*time.Second {
				t.Errorf("%v after %v %s", err, took, w.failure())
			}
			if !strings.Contains(w.failure(), table) {
				t.Errorf("the table is not named: %s", w.failure())
			}
			if err := <-altered; err != nil {
				t.Error(err)
			}
			w.job.hook = nil
			sql(t, "postgres", "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = '"+w.db+"'")
			w.fenceIsFree()
		})
	}
}

// Several tables, each locked for less than the limit: it is a limit for all of them together.
func TestPGWaitsShortlyForAllTablesTogether(t *testing.T) {
	w := newWorld(t, 2)
	w.job.lockWait = 3 * time.Second
	for i, d := range []float64{3.5, 6, 8.5, 20} {
		sql(t, w.db, fmt.Sprintf("CREATE TABLE za%d (x int)", i))
		w.hold(fmt.Sprintf("za%d", i), time.Duration(d*float64(time.Second)))
	}
	start := time.Now()
	if err := w.run(); code(err) != "table_locked" || time.Since(start) > 7*time.Second {
		t.Errorf("%v after %v %s", err, time.Since(start), w.failure())
	}
	sql(t, "postgres", "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = '"+w.db+"'")
}

// A short wait is no failure.
func TestPGWaitsForATable(t *testing.T) {
	w := newWorld(t, 2)
	w.job.lockWait = 20 * time.Second
	sql(t, w.db, "CREATE TABLE zz (x int)")
	w.hold("zz", 3*time.Second)
	w.finished()
}

// Once the dump is made, the job holds no table while it still copies files, but for the row of Odoo's
// cleanup. Nearly every request of Odoo reads ir_model_data.
func TestPGTablesAreFreeWhileFilesAreCopied(t *testing.T) {
	w := newWorld(t, 2)
	w.at("dumping", 1, func() {
		for deadline := time.Now().Add(15 * time.Second); ; time.Sleep(100 * time.Millisecond) {
			if _, err := trySQL(t, w.db, "SET lock_timeout = '100ms'; ALTER TABLE res_users ADD COLUMN y int; ALTER TABLE ir_model_data ADD COLUMN y int"); err == nil {
				return
			}
			if time.Now().After(deadline) {
				t.Error("15 s later the tables of a dump that has ended are still locked")
				return
			}
		}
	})
	w.finished()
}

// A lock that is refused at once is not asked for again and again.
func TestPGPausesBetweenTriesForTheFence(t *testing.T) {
	w := newWorld(t, 1)
	sql(t, w.db, `CREATE SEQUENCE tries; CREATE FUNCTION busy() RETURNS int LANGUAGE plpgsql AS $$ BEGIN PERFORM nextval('public.tries'); RAISE EXCEPTION USING ERRCODE = '55P03'; END $$;
 ALTER TABLE ir_cron RENAME TO rc; CREATE VIEW ir_cron AS SELECT id, name FROM rc WHERE busy() = 1`)
	w.job.fenceWait = 5 * time.Second
	err := w.run()
	if n := sql(t, w.db, "SELECT last_value FROM tries"); code(err) != "cleanup_busy" || len(n) > 1 {
		t.Errorf("%v after %s tries in 5 s", err, n)
	}
}
