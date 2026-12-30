//go:build realhost

package jobs_test

// The transfer job under its real unit, and what its user gets of the server. After setup_parts_host_test.go.

import (
	"strings"
	"testing"
)

func TestServer8TheTransferJob(t *testing.T) {
	const (
		unit    = "shiso-job-transfer-e41.service"
		into    = "/var/backups/shiso/e41-d7"
		other   = "/var/backups/shiso/e42-d9"
		who     = "shiso-transfer-41"
		copies  = "/srv/shiso-copies"
		request = "/var/lib/shiso-jobs/shiso-job-transfer-e41/request.json"
	)
	sh(t, "userdel shiso-transfer-41 || true")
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

	// A test of a folder destination, asked as the agent asks it.
	ask := func(folder string) string {
		id := sh(t, "head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \\n'")
		text := `{"id":"` + id + `","environment":41,"kind":"local","folder":"` + folder + `"}`
		sh(t, "runuser -u shiso-agent -- sh -c 'printf %s \"$0\" >"+request+"' '"+text+"'")
		since := sh(t, "date +%s")
		sh(t, "systemctl start "+unit+"; for i in $(seq 1 60); do systemctl is-active "+unit+" >/dev/null || break; sleep 1; done")
		return sh(t, "journalctl -u "+unit+" --since @"+since+" -o cat --no-pager")
	}
	if said := ask(copies); !strings.Contains(said, `"event":"tested"`) {
		t.Error(said)
	}
	if left := sh(t, "ls -A "+copies); left != "" {
		t.Errorf("left in the copies: %s", left)
	}
	if said := ask("/var/backups/shiso"); !strings.Contains(said, `"event":"failed"`) {
		t.Error("a folder that was not agreed:", said)
	}

	o.Action = "remove"
	setsUpOnHost(t, o)
	if there := sh(t, "systemctl cat "+unit+" >/dev/null 2>&1 && echo there || true"); there != "" {
		t.Error("the transfer job stayed")
	}
}
