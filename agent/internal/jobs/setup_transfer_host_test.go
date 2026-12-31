//go:build realhost

package jobs_test

// The transfer job under its real unit, and what its user gets of the server. After setup_parts_host_test.go.

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
	"github.com/shiso-dev/shiso/agent/internal/jobs/transfer"
)

// This program as the agent, which alone may hand a job its secrets: it listens until the job has taken the password.
func init() {
	password := os.Getenv("GIVE_PASSWORD")
	if password == "" {
		return
	}
	err := secrets.Give(context.Background(), jobs.RequestFolder(transfer.Unit(41)), transfer.User(41),
		map[string]string{"STORE_PASSWORD": password}, func(context.Context) error { return nil })
	if err != nil {
		fmt.Println(err)
		os.Exit(1)
	}
	os.Exit(0)
}

func TestServer8TheTransferJob(t *testing.T) {
	const (
		unit    = "shiso-job-transfer-e41.service"
		into    = "/var/backups/shiso/e41-d7"
		other   = "/var/backups/shiso/e42-d9"
		who     = "shiso-transfer-41"
		copies  = "/srv/shiso-copies"
		request = "/var/lib/shiso-jobs/shiso-job-transfer-e41/request.json"
	)
	sh(t, "mkdir -p "+copies)
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA, "--copies-to", copies); err != nil {
		t.Fatal(err, out)
	}
	t.Cleanup(func() { command("yes", "job", "remove", "server") })
	o := backupOnHost()
	setsUpOnHost(t, o)
	sh(t, "systemctl start shiso-job-backup-e41-d7.service; for i in $(seq 1 600); do systemctl is-active shiso-job-backup-e41-d7.service >/dev/null || break; sleep 1; done")
	done := sh(t, "ls -d "+into+"/2* | tail -n 1")
	// The backups of another environment, a backup that is not finished, and the keys of SHISO's.
	sh(t, "getent group shiso-other42 >/dev/null || groupadd --system shiso-other42; install -d -m 2750 -o odoo -g shiso-other42 "+other+"")
	sh(t, "echo x >"+other+"/dump && chmod 640 "+other+"/dump")
	sh(t, "install -d -m 0700 -o odoo "+into+"/.partial-x && echo x >"+into+"/.partial-x/dump")

	if groups := sh(t, "id -Gn "+who); groups != who {
		t.Errorf("the groups of the job's user: %s", groups)
	}
	if !can(who, "cat "+done+"/manifest.json "+done+"/database.dump >/dev/null") {
		t.Error("the transfer user cannot read a finished backup")
	}
	for _, s := range []string{
		"rm -r " + done, "mv " + done + " " + done + "x", "echo x >>" + done + "/database.dump", "touch " + into + "/x", "mkdir " + done + "/x",
		"ls " + into + "/.partial-x", "cat " + into + "/.partial-x/dump", "ls " + other, "cat " + other + "/dump",
		"cat /etc/odoo/odoo.conf", "ls /var/lib/shiso-agent", "cat /var/lib/shiso-agent/*key*",
	} {
		if can(who, s) {
			t.Errorf("the transfer user could: %s", s)
		}
	}

	// A test of a folder destination and then a send there, asked as the agent asks them.
	run := func(q transfer.Request) string {
		q.ID, q.Environment, q.Kind = sh(t, "head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \\n'"), 41, "local"
		sh(t, "runuser -u shiso-agent -- sh -c 'printf %s \"$0\" >"+request+"' '"+q.Text()+"'")
		since := sh(t, "date +%s")
		sh(t, "systemctl start "+unit+"; for i in $(seq 1 60); do systemctl is-active "+unit+" >/dev/null || break; sleep 1; done")
		return sh(t, "journalctl -u "+unit+" --since @"+since+" -o cat --no-pager")
	}
	ask := func(folder string) string { return run(transfer.Request{Folder: folder}) }
	if said := ask(copies); !strings.Contains(said, `"event":"tested"`) {
		t.Error(said)
	}
	if left := sh(t, "ls -A "+copies+"/e41"); left != "" {
		t.Errorf("left in the copies: %s", left)
	}
	if said := ask("/var/backups/shiso"); !strings.Contains(said, `"event":"failed"`) {
		t.Error("a folder that was not agreed:", said)
	}

	// The real restic, started by the job from the file it opened, inside the unit's sandbox.
	socket := filepath.Join(filepath.Dir(request), secrets.Name)
	sh(t, "systemd-run -q --collect --unit=give-password --uid=shiso-agent --setenv=GIVE_PASSWORD=a-password-of-this-test /usr/local/bin/host.test")
	sh(t, "for i in $(seq 1 100); do test -S "+socket+" && exit 0; sleep 0.1; done; journalctl -u give-password --no-pager; exit 1")
	send := &transfer.Send{Backup: filepath.Base(done), Manifest: sh(t, "sha256sum "+done+"/manifest.json | cut -d' ' -f1"),
		Store: "shiso-1/k3f9a2c1/e41/9b0c1d2e3f405162/all", New: true}
	if said := run(transfer.Request{Folder: copies, Send: send}); !strings.Contains(said, `"event":"stored"`) {
		t.Error(said)
	}

	o.Action = "remove"
	setsUpOnHost(t, o)
	if there := sh(t, "systemctl cat "+unit+" >/dev/null 2>&1 && echo there || true"); there != "" {
		t.Error("the transfer job stayed")
	}
}
