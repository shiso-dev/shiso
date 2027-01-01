//go:build realhost

package jobs_test

// The facts job under its real unit, which a setup makes. It runs after every other test on the server, for it
// leaves its lines in helper.toml. No Odoo is on these servers: a stand-in is the service's
// Python. It reports in its version text what the unit let it do, and what it could not do.

import (
	"fmt"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const standIn = `#!/bin/sh
if [ "$1" != -B ]; then sleep infinity & wait; fi  # as the service
job=$(cat)
echo planted-db-password >&2  # as a traceback of Odoo's could: it must not reach the journal
can=
# Nothing can be written: Odoo may try to make data_dir/addons/<series>, and goes on when it cannot.
mkdir -p @DATA@/addons/20.0 2>/dev/null && can=$can+data
for f in @DATA@/x /etc/odoo/x /opt/standin/x /var/lib/shiso-jobs/shiso-job-facts-e41/x /dev/shm/x /run/x; do
    (: >$f) 2>/dev/null && can=$can+wrote
done
# A connection that the unit drops is never answered, so each try has its own end.
socat -u /dev/null TCP:127.0.0.1:8099,connect-timeout=2 2>/dev/null && can=$can+network
socat -u /dev/null TCP:127.0.0.2:5432,connect-timeout=2 2>/dev/null && can=$can+elsewhere
[ "$(psql -h /run/postgresql -U odoo -d prod -XAtc 'SELECT 1' 2>/dev/null)" = 1 ] && can=$can+db
rows='[["sale","installed","19.0.1.0"]]'
[ -r /etc/odoo/odoo.conf ] && printf '{"version":"20.0%s","own":[],"folders":["/opt/standin/addons"],"databases":[%s],"may_copy":true}\n' "$can" "$rows"
`

// standingIn makes the stand-in the Python of the Odoo service, and says yes for the server.
func standingIn(t *testing.T) statement.Setup {
	t.Helper()
	data := home + "/.local/share/Odoo"
	sh(t, "printf '{\"agent_id\":\""+setupAgent+"\",\"machine_id\":\"%s\"}\\n' $(cat /etc/machine-id) >/etc/shiso-agent/enrolled.json")
	sh(t, "mkdir -p /opt/standin/addons/sale /etc/systemd/system/odoo-17.service.d && echo {} >/opt/standin/addons/sale/__manifest__.py && rm -rf "+data+"/addons")
	if err := os.WriteFile("/opt/standin/python3", []byte(strings.ReplaceAll(standIn, "@DATA@", data)), 0o755); err != nil {
		t.Fatal(err)
	}
	sh(t, "printf '[Service]\\nExecStart=\\nExecStart=/opt/standin/python3 /usr/local/bin/odoo-bin -c /etc/odoo/odoo.conf --data-dir="+data+"\\n' >/etc/systemd/system/odoo-17.service.d/zz-standin.conf")
	sh(t, "systemctl daemon-reload && systemctl restart odoo-17")
	t.Cleanup(func() {
		try("bash", "-c", "rm -r /etc/systemd/system/odoo-17.service.d/zz-standin.conf /opt/standin; systemctl daemon-reload; systemctl restart odoo-17")
	})
	// A backup of this service that was allowed by hand says no environment, and would refuse the setup.
	command("yes", "job", "remove", "backup", "--name", "acme")
	// A typed removal of an earlier test left the number of the clock and 10 minutes: orders signed now would be old.
	os.Remove("/var/lib/shiso-deploy/41/state.json")
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	t.Cleanup(func() { command("yes", "job", "remove", "server") })

	return statement.Setup{Action: "allow", Part: "deploy", Unit: "odoo-17.service", Deploy: &statement.SetupDeploy{Also: []string{}, Repository: "git@git.example.com:acme/odoo.git",
		Submodules: []string{}, HostKeys: []string{}}}
}

func TestServer8Facts(t *testing.T) {
	const unit = "shiso-job-facts-e41.service"
	o := standingIn(t)
	setsUpOnHost(t, o)
	if out := sh(t, "systemd-analyze verify /etc/systemd/system/"+unit+" 2>&1 | grep "+unit+" || true"); out != "" {
		t.Errorf("systemd does not like the unit: %s", out)
	}
	facts := task(t, "core.deploy.facts", "host:1", map[string]any{"unit": unit, "question": "modules"})
	// Only the database was reached: nothing was written, and there is no network.
	if facts["result"] != "facts" || facts["version"] != "20.0+db" || !strings.Contains(fmt.Sprint(facts["modules"]), "prod/sale,installed,19.0.1.0,0") {
		t.Fatalf("%v\n%s", facts, sh(t, "journalctl -u "+unit+" -n 20 -o cat"))
	}
	if journal := sh(t, "journalctl -u "+unit+" -o cat"); !strings.Contains(journal, `"event":"done"`) || strings.Contains(journal, "planted-db-password") {
		t.Errorf("the error output of Python in the journal:\n%s", journal)
	}
	// Its own unit runs as Odoo's user, and that does not count as sharing.
	seen := asksSetup(t, setup.Request{Environment: 41, Look: &setup.Look{EnvironmentKind: "staging", Setup: o}})
	if text := strings.Join(seen.Result[deploy.Text], "\n"); fmt.Sprint(seen.Result["result"]) != "[nothing]" || strings.Contains(text, "SHARED") {
		t.Errorf("%v\n%s", seen.Result["result"], text)
	}
	if out, err := command("yes", "job", "remove", "server"); err != nil {
		t.Fatal(err, out)
	}
	if out := sh(t, "cat "+conf+"; ls /etc/systemd/system /var/lib/shiso-jobs"); strings.Contains(out, "shiso-job-facts") {
		t.Errorf("%s", out)
	}
}

// A database server elsewhere, here another loopback address under a name of /etc/hosts: the unit reaches that address
// and no other, so not the listener on 127.0.0.1 either.
func TestServer8FactsElsewhere(t *testing.T) {
	const unit = "shiso-job-facts-e41.service"
	sh(t, "cp /etc/hosts /tmp/hosts.kept && cp -p /etc/odoo/odoo.conf /tmp/odoo.conf.kept")
	t.Cleanup(func() {
		try("bash", "-c", "cat /tmp/hosts.kept >/etc/hosts; cp -p /tmp/odoo.conf.kept /etc/odoo/odoo.conf; systemctl stop listen-elsewhere")
	})
	sh(t, "echo '127.0.0.2 db.example.com' >>/etc/hosts && printf 'db_host = db.example.com\\ndb_name = prod\\n' >>/etc/odoo/odoo.conf")
	sh(t, "systemd-run -q --unit=listen-elsewhere socat TCP-LISTEN:5432,bind=127.0.0.2,fork,reuseaddr /dev/null")
	o := standingIn(t)
	if out, err := command("yes", "job", "allow", "databases", "--environment", "41", "--unit", "odoo-17.service"); err != nil || !strings.Contains(out, "at 127.0.0.2 only") {
		t.Fatal(err, out)
	}
	setsUpOnHost(t, o)
	facts := task(t, "core.deploy.facts", "host:1", map[string]any{"unit": unit, "question": "modules"})
	if facts["result"] != "facts" || facts["version"] != "20.0+elsewhere" {
		t.Fatalf("%v\n%s", facts, sh(t, "cat /etc/systemd/system/"+unit+"; journalctl -u "+unit+" -n 20 -o cat"))
	}
}
