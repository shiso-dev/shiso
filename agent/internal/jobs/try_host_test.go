//go:build realhost

package jobs_test

// The private check under its real unit, with a stand-in for Odoo. scripts/acceptance/try_unit.sh makes the server
// and runs these in order.

import (
	"os"
	"strconv"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
)

const tryUnit = "shiso-job-try-e41.service"

// This stand-in answers the login page, writes where Odoo writes, and has a registry that check.py can load.
var tryOdoo = map[string]string{
	"odoo-bin": `#!/usr/bin/python3
import http.server, os, sys, time
given = dict(a[2:].split('=', 1) for a in sys.argv if a.startswith('--') and '=' in a)
if 'http-port' not in given:
    time.sleep(10**6)  # the service itself
conf = open(sys.argv[sys.argv.index('-c') + 1]).read()
data = dict(l.split(' = ', 1) for l in conf.splitlines() if ' = ' in l).get('data_dir', os.path.expanduser('~/.local/share/Odoo'))
open('/dev/shm/try-left', 'w').close()
def can(path):
    try:
        open(path, 'w').close()
        return True
    except OSError:
        return False
with open(data + '/try-said', 'w') as f:
    f.write('%d %s %s %s %s' % (os.getuid(), os.environ.get('TRY_SETTING'), can(data + '/filestore/prod/try'), can('/opt/try/x'), can('/etc/odoo/x')))
if os.path.exists('/opt/try/broken'):
    print('CRITICAL planted-try-secret', file=sys.stderr, flush=True)
print('INFO odoo.modules.loading: Modules loaded.', file=sys.stderr, flush=True)
class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
http.server.HTTPServer(('127.0.0.1', int(given['http-port'])), Page).serve_forever()
`,
	"odoo/__init__.py": "", "odoo/tools/__init__.py": "", "odoo/modules/__init__.py": "",
	"odoo/tools/config.py":   "class C:\n    def parse_config(self, args):\n        pass\nconfig = C()\n",
	"odoo/modules/module.py": "def initialize_sys_path():\n    pass\n",
	"odoo/modules/registry.py": `class Cursor:
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def execute(self, query): pass
    def fetchall(self): return []
class Registry(dict):
    def __init__(self, database): pass
    def cursor(self): return Cursor()
`,
}

func TestTry1Allow(t *testing.T) {
	for path, text := range tryOdoo {
		sh(t, "mkdir -p $(dirname /opt/try/"+path+")")
		if err := os.WriteFile("/opt/try/"+path, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	sh(t, "chmod -R a+rX /opt/try; printf 'db_password = planted-try-secret\\n' >>/etc/odoo/odoo.conf")
	sh(t, `printf '[Service]\nUser=odoo\nEnvironment=TRY_SETTING=kept\nExecStart=/usr/bin/python3 /opt/try/odoo-bin -c /etc/odoo/odoo.conf\n' >/etc/systemd/system/odoo-17.service
systemctl daemon-reload && systemctl restart odoo-17`)
	sh(t, "printf '{\"agent_id\":\""+setupAgent+"\",\"machine_id\":\"%s\"}\\n' $(cat /etc/machine-id) >/etc/shiso-agent/enrolled.json")
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	key := sh(t, "ssh-keygen -q -t ed25519 -N '' -f /tmp/try-host && cut -d' ' -f1,2 /tmp/try-host.pub")
	args := deployArgs("--kind", "staging", "--host-key", "git.example.com "+key)
	if out, err := command("yes", args...); err != nil {
		t.Fatal(err, out)
	}
	if out, err := command("", args...); err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("again: %v %s", err, out)
	}
	if out := sh(t, "systemd-analyze verify /etc/systemd/system/"+tryUnit+" 2>&1 | grep "+tryUnit+" || true"); out != "" {
		t.Errorf("systemd does not like the unit: %s", out)
	}
	if found := sh(t, "grep -c planted-try-secret /etc/systemd/system/"+tryUnit+" || true"); found != "0" {
		t.Error("the unit has the password")
	}
	if found := sh(t, "grep -c "+tryUnit+" "+conf+" || true"); found != "0" {
		t.Error("the helper has it on its list")
	}
}

// runTry has the check run as root's job does.
func runTry(t *testing.T, want string) {
	if got, err := jobs.Trial("acme"); err != nil || got != want {
		t.Fatalf("%q %v, want %q\n%s", got, err, want, sh(t, "journalctl -u "+tryUnit+" -o cat -n 30"))
	}
}

func TestTry2Passes(t *testing.T) {
	runTry(t, "passed")
	if _, err := os.Lstat("/dev/shm/try-left"); err == nil {
		t.Error("what the check wrote in shared memory stays")
	}
	said := sh(t, "cat $(find /var/lib/odoo /home -name try-said 2>/dev/null | head -1)")
	uid, _ := strconv.Atoi(strings.Fields(said)[0])
	// The user, the service's variable, the filestore (on Ubuntu behind a link), and nothing else.
	if uid == 0 || !strings.HasSuffix(said, " kept True False False") {
		t.Errorf("in the unit: %s", said)
	}
}

func TestTry3ABrokenReleaseFails(t *testing.T) {
	sh(t, "touch /opt/try/broken")
	runTry(t, "critical")
	if found := sh(t, "journalctl -u "+tryUnit+" -o cat | grep -c planted-try-secret || true"); found != "0" {
		t.Error("the password is in the journal")
	}
}

func TestTry4Remove(t *testing.T) {
	if out, err := command("yes", "job", "remove", "deploy", "--name", "acme"); err != nil {
		t.Fatal(err, out)
	}
	if _, err := os.Lstat("/etc/systemd/system/" + tryUnit); err == nil {
		t.Error("the unit is still there")
	}
}
