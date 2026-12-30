//go:build realhost

package jobs_test

// The two ticks and the backup of a database, set up by the setup job under its real unit. After setup_host_test.go.

import (
	"fmt"
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// setsUpOnHost looks, and orders exactly what the look showed.
func setsUpOnHost(t *testing.T, o statement.Setup) {
	t.Helper()
	seen := asksSetup(t, setup.Request{Environment: 41, Look: &setup.Look{EnvironmentKind: "staging", Setup: o}})
	if fmt.Sprint(seen.Result["result"]) != "[ready]" {
		t.Fatalf("the look: %v", seen)
	}
	t.Log(strings.Join(seen.Result[deploy.Text], "\n"))
	o.Seen = setup.Sum(seen.Result[deploy.Text])
	time.Sleep(10 * time.Millisecond) // a number of its own
	if done := asksSetup(t, setup.Request{Environment: 41, Order: signSetup(t, o)}); fmt.Sprint(done.Result["result"]) != "[done]" {
		t.Fatalf("the order: %v", done)
	}
}

func backupOnHost() statement.Setup {
	return statement.Setup{Action: "allow", Part: "backup", Unit: "odoo-17.service", Backup: &statement.SetupBackup{Database: "prod", DatabaseNumber: 7}}
}

func TestServer7TicksAndBackup(t *testing.T) {
	sh(t, "printf '{\"agent_id\":\""+setupAgent+"\",\"machine_id\":\"%s\"}\\n' $(cat /etc/machine-id) >/etc/shiso-agent/enrolled.json")
	// The group of the backups that earlier tests allowed by hand.
	sh(t, "userdel shiso-transfer-41 || true")
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	t.Cleanup(func() { command("yes", "job", "remove", "server") })
	// An earlier test wrote this service into the list by hand, and a line written by hand stays.
	sh(t, "sed -i 's/\"odoo-17.service\", //; s/\"odoo-17.service\"//' "+conf+" && systemctl restart shiso-agent-helper && sleep 1")
	listed := func(key string) bool {
		return strings.Contains(sh(t, "grep '^"+key+" ' "+conf+" || true"), `"odoo-17.service"`)
	}

	ticks := statement.Setup{Action: "allow", Part: "service", Unit: "odoo-17.service", Control: true}
	setsUpOnHost(t, ticks)
	if !listed("allow_units") || listed("allow_log_units") {
		t.Errorf("the ticks:\n%s", sh(t, "cat "+conf))
	}
	ticks.Action, ticks.Control = "remove", false
	setsUpOnHost(t, ticks)
	if listed("allow_units") {
		t.Errorf("the tick stayed:\n%s", sh(t, "cat "+conf))
	}

	const (
		unit = "shiso-job-backup-e41-d7.service"
		into = "/var/backups/shiso/e41-d7"
		who  = "shiso-transfer-41"
	)
	o := backupOnHost()
	setsUpOnHost(t, o)

	// While the job writes, its folder is its own: a lock on a table holds the dump.
	lock := exec.Command("runuser", "-u", "odoo", "--", "psql", "-Xq", "-d", "prod", "-c", "BEGIN; LOCK TABLE ir_attachment; SELECT pg_sleep(600)")
	if err := lock.Start(); err != nil {
		t.Fatal(err)
	}
	unlock := func() {
		try("runuser", "-u", "postgres", "--", "psql", "-XAtqc", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(600)%' AND pid <> pg_backend_pid()")
		lock.Wait()
	}
	sh(t, "sleep 1; systemctl start "+unit)
	partial := ""
	for range 100 {
		if partial = sh(t, "ls -d "+into+"/.partial-* 2>/dev/null || true"); partial != "" {
			break
		}
		time.Sleep(100 * time.Millisecond)
	}
	if partial == "" {
		unlock()
		t.Fatal("no unfinished backup appeared")
	}
	for _, s := range []string{"ls " + partial, "cat " + partial + "/*", "rm -r " + partial, "mv " + partial + " " + partial + "x", "touch " + into + "/x"} {
		if can(who, s) {
			t.Errorf("the transfer user could: %s", s)
		}
	}
	unlock()
	sh(t, "for i in $(seq 1 600); do systemctl is-active "+unit+" >/dev/null || break; sleep 1; done")
	done := sh(t, "ls -d "+into+"/2* || { journalctl -u "+unit+" -n 20 -o cat; false; }")
	if !can(who, "cat "+done+"/manifest.json "+done+"/database.dump >/dev/null") {
		t.Error("the transfer user cannot read the finished backup")
	}
	for _, s := range []string{"rm -r " + done, "mv " + done + " " + done + "x", "echo x >>" + done + "/database.dump"} {
		if can(who, s) {
			t.Errorf("the transfer user could: %s", s)
		}
	}

	o.Action = "remove"
	setsUpOnHost(t, o)
	if _, err := os.Stat(done); err != nil {
		t.Error("the backup is gone")
	}
}
