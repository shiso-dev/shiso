//go:build realpg

package backup

// Rows of any size, and queries that never end.

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"runtime/debug"
	"strings"
	"testing"
	"time"
)

// peak is the most memory this process has used since the last reset, in MB.
func peak() (mb int) {
	b, _ := os.ReadFile("/proc/self/status")
	for _, l := range strings.Split(string(b), "\n") {
		fmt.Sscanf(l, "VmHWM: %d kB", &mb)
	}
	return mb / 1024
}

func TestPGHugeValuesTakeNoMemory(t *testing.T) {
	for what, q := range map[string]string{
		"names":     "INSERT INTO ir_attachment (store_fname) SELECT repeat('x', 20000000) || g FROM generate_series(1, 6) g",
		"types":     "INSERT INTO ir_attachment (type) SELECT repeat('x', 20000000) || g FROM generate_series(1, 6) g",
		"checksums": "UPDATE ir_attachment SET checksum = repeat('x', 20000000) WHERE store_fname IS NOT NULL",
		"modules":   "INSERT INTO ir_module_module SELECT repeat('x', 20000000) || g, repeat('y', 20000000), 'installed' FROM generate_series(1, 3) g",
		"the uuid":  "UPDATE ir_config_parameter SET value = repeat('x', 100000000)",
	} {
		t.Run(what, func(t *testing.T) {
			w := newWorld(t, 5)
			sql(t, w.db, q)
			debug.FreeOSMemory() // what earlier tests left
			if err := os.WriteFile("/proc/self/clear_refs", []byte("5"), 0); err != nil {
				t.Fatal(err)
			}
			before := peak()
			err := w.run()
			if got := peak(); got > before+60 || got > 100 {
				t.Errorf("the job used %d MB, %d before it", got, before)
			}
			want := "not_complete"
			if what == "modules" || what == "the uuid" {
				want = ""
			}
			if code(err) != want {
				t.Fatalf("%v %s", err, w.failure())
			}
			w.restore(w.last(), want == "")
		})
	}
}

// Names of every length, with every character that COPY writes in a form of its own.
func TestPGLongNames(t *testing.T) {
	w := newWorld(t, 2)
	n := 0
	for _, unit := range []string{"x", "é", "\\", "\t", "a\n"} {
		for _, size := range []int{199, 200, 201, 5000} {
			n++
			sql(t, w.db, "INSERT INTO ir_attachment (store_fname) VALUES (repeat('"+unit+"', "+fmt.Sprint(size)+"))")
		}
	}
	if err := w.run(); code(err) != "not_complete" || w.last().Missing != n {
		t.Fatalf("%v %+v %s", err, w.last(), w.failure())
	}
	w.restore(w.last(), false)
}

// A line that is longer than any answer to the job's questions ends the run.
func TestPGAnswerTooLong(t *testing.T) {
	w := newWorld(t, 2)
	sql(t, w.db, "ALTER TABLE ir_attachment ALTER id DROP DEFAULT, ALTER id TYPE text; UPDATE ir_attachment SET id = repeat('1', 100000) WHERE type = 'url'")
	w.failed("database_error")
}

// A killed job's query ends with it, where the server can notice that (from PostgreSQL 14 on).
func TestPGQueryEndsWithTheJob(t *testing.T) {
	w := newWorld(t, 2)
	if sql(t, w.db, "SELECT count(*) FROM pg_settings WHERE name = 'client_connection_check_interval'") == "0" {
		t.Skip("this server cannot notice it")
	}
	sql(t, w.db, "ALTER TABLE res_company RENAME TO rc; CREATE VIEW res_company AS SELECT id, create_date, write_date FROM rc WHERE pg_sleep(40) IS NOT NULL; INSERT INTO rc DEFAULT VALUES")
	spec, _ := json.Marshal(map[string]any{"Point": "never", "Job": w.job})
	cmd := exec.Command(os.Args[0])
	cmd.Env = append(os.Environ(), helperEnv+"="+string(spec))
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	sleeping := func() string {
		return sql(t, "postgres", "SELECT count(*) FROM pg_stat_activity WHERE datname = '"+w.db+"' AND wait_event = 'PgSleep' AND application_name = '"+snapshotApp+"'")
	}
	for deadline := time.Now().Add(10 * time.Second); sleeping() != "1"; time.Sleep(100 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the job does not reach the query")
		}
	}
	cmd.Process.Kill()
	cmd.Wait()
	defer sql(t, "postgres", "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = '"+w.db+"'")
	for deadline := time.Now().Add(5 * time.Second); sleeping() != "0"; time.Sleep(100 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("5 s after the kill its query still runs")
		}
	}
}
