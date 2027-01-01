//go:build realhost

package jobs_test

// A signed deploy order under the real units: the deploy job takes it, has the question about the modules asked by
// its unit, and answers. No Odoo is on these servers: the stand-in of the facts test is the service's Python.

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const runEnv = "/opt/shiso/envs/41"

// placedByHand puts a finished release there, as the place job leaves one, and returns its content number.
func placedByHand(t *testing.T) string {
	t.Helper()
	at := runEnv + "/releases/r2"
	sh(t, "umask 022; mkdir -p "+at+"/code/sale_x "+at+"/python && echo '# r2' >"+at+"/code/sale_x/__init__.py && echo {} >"+at+"/code/sale_x/__manifest__.py")
	code, err := os.OpenRoot(at + "/code")
	if err != nil {
		t.Fatal(err)
	}
	defer code.Close()
	files, err := releases.Read(code, 0)
	if err != nil {
		t.Fatal(err)
	}
	number, err := statement.ContentNumber(files)
	if err != nil {
		t.Fatal(err)
	}
	record := releases.Record{Version: 1, Name: "r2", Commit: strings.Repeat("a", 40), ContentNumber: number, Packages: []statement.Package{}}
	if err := os.WriteFile(at+"/release.json", []byte(record.Text()), 0o600); err != nil {
		t.Fatal(err)
	}
	return number
}

// runsOnHost signs an order for r2, hands it to the deploy job and reads what the job wrote to the journal.
func runsOnHost(t *testing.T, unit, content string) (string, []string) {
	t.Helper()
	now := time.Now()
	b, _ := json.Marshal(map[string]any{"version": 1, "kind": "deploy", "number": now.UnixMilli(), "agent_id": setupAgent, "machine_id": sh(t, "cat /etc/machine-id"),
		"environment": 41, "environment_kind": "staging", "service": "systemd:odoo-17.service", "authority": "person_with_code", "approved_by": "user:7",
		"operation_id": setupAgent, "plan_digest": strings.Repeat("a", 64), "expires_at": now.Add(time.Hour).UTC().Format("2006-01-02T15:04:05Z"),
		"deploy": map[string]any{"direction": "deploy", "release": map[string]any{"name": "r2", "commit": strings.Repeat("a", 40), "content_number": content, "replaces": nil},
			"enterprise": nil, "packages": []any{}, "modules": []any{}, "update_minutes": 0, "databases": []any{"prod"}, "addons_path": nil, "backups": []any{}}})
	text, err := canonicaljson.Canonicalize(b)
	if err != nil {
		t.Fatal(err)
	}
	seed, _ := hex.DecodeString("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60") // of signerA, RFC 8032
	signature := base64.StdEncoding.EncodeToString(ed25519.Sign(ed25519.NewKeyFromSeed(seed), append([]byte(statement.Prefix), text...)))
	id := fmt.Sprintf("%032x", now.UnixNano())
	quoted, _ := json.Marshal(string(text))
	request := `{"id":"` + id + `","order":{"statement":` + string(quoted) + `,"signature":"` + signature + `"},"request":"run","version":1}`
	if err := os.WriteFile("/run/run.request", []byte(request), 0o600); err != nil {
		t.Fatal(err)
	}
	folder := "/var/lib/shiso-jobs/" + strings.TrimSuffix(unit, ".service")
	sh(t, "cp /run/run.request "+folder+"/request.json && chown --reference="+folder+" "+folder+"/request.json")
	_, cursor, _ := strings.Cut(sh(t, "journalctl --lines=1 --show-cursor --output=cat"), "-- cursor: ")
	sh(t, "systemctl start --wait "+unit+" || true; journalctl --sync")
	journal := sh(t, "journalctl --after-cursor='"+cursor+"' --output=cat --unit="+unit)
	g := deploy.Gather{ID: id}
	for _, line := range strings.Split(journal, "\n") {
		if !strings.HasPrefix(line, "{") {
			continue
		}
		ended, err := g.Add(line)
		if err != nil {
			t.Fatalf("%v:\n%s", err, journal)
		}
		if ended {
			return fmt.Sprint(g.Result["result"], g.Result["reason"]), g.Result["database"]
		}
	}
	t.Fatalf("no answer:\n%s", journal)
	return "", nil
}

func TestServer8Run(t *testing.T) {
	o := standingIn(t)
	sh(t, "cp -p /etc/odoo/odoo.conf /run/odoo.conf.kept && echo 'addons_path = "+runEnv+"/current/code' >>/etc/odoo/odoo.conf")
	t.Cleanup(func() {
		try("bash", "-c", "cp -p /run/odoo.conf.kept /etc/odoo/odoo.conf; rm -rf "+runEnv+"/releases/r2 /var/lib/shiso-deploy/41/run.json")
	})
	setsUpOnHost(t, o)
	const pending = "shiso-job-facts-pending-e41.service"
	if out := sh(t, "systemd-analyze verify /etc/systemd/system/"+pending+" 2>&1 | grep "+pending+" || true"); out != "" {
		t.Errorf("systemd does not like the unit: %s", out)
	}
	unit := sh(t, "cd /etc/systemd/system && ls -d shiso-job-deploy-*.service")
	content := placedByHand(t)
	conf := sh(t, "cat /etc/odoo/odoo.conf")
	stopped := sh(t, "systemctl show -p ActiveEnterTimestampMonotonic odoo-17")
	// The job's own unit starts the question's unit, and hears from it.
	if said, _ := runsOnHost(t, unit, content); said != "[refused] [not_built]" {
		t.Fatalf("%s\n%s", said, sh(t, "journalctl -u "+unit+" -u "+pending+" -n 30 -o cat"))
	}
	sh(t, "sed -i 's/\"installed\"/\"to upgrade\"/' /opt/standin/python3")
	time.Sleep(10 * time.Millisecond) // a number of its own
	if said, database := runsOnHost(t, unit, content); said != "[refused] [modules_pending]" || fmt.Sprint(database) != "[prod]" {
		t.Errorf("%s %v\n%s", said, database, sh(t, "journalctl -u "+pending+" -n 20 -o cat"))
	}
	if journal := sh(t, "journalctl -u "+unit+" -u "+pending+" -o cat"); strings.Contains(journal, "planted-db-password") {
		t.Errorf("the error output of Python in the journal:\n%s", journal)
	}
	if now := sh(t, "systemctl show -p ActiveEnterTimestampMonotonic odoo-17"); now != stopped {
		t.Error("Odoo was stopped or started:", stopped, now)
	}
	if now := sh(t, "cat /etc/odoo/odoo.conf"); now != conf {
		t.Errorf("odoo.conf changed:\n%s", now)
	}
	sh(t, "test ! -e "+runEnv+"/current")
}
