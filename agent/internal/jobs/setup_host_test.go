//go:build realhost

package jobs_test

// The setup job under its real unit: the agent asks through the helper, the job restarts that helper, and the answer still
// arrives.

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	setupUnit   = "shiso-job-setup-server.service"
	setupAgent  = "0a1b2c3d-0000-4000-8000-000000000001"
	setupListed = "/etc/shiso-agent/jobs/deploy-e41.json"
)

// askSetup is what the agent does with a request, in its own sandbox. The job restarts the helper, so for a minute no
// answer from the helper only means: ask again.
func askSetup(text string) (map[string]any, error) {
	ctx, stop := context.WithTimeout(context.Background(), 2*time.Minute)
	defer stop()
	var r setup.Request
	if err := json.Unmarshal([]byte(text), &r); err != nil {
		return nil, err
	}
	folder := jobs.RequestFolder(setupUnit)
	if err := errors.Join(os.WriteFile(folder+"/request.json.new", []byte(text), 0o600), os.Rename(folder+"/request.json.new", folder+"/request.json")); err != nil {
		return nil, err
	}
	h := helper.Client{}
	since := time.Now().Add(-2 * time.Second).Unix()
	if err := h.ServiceAction(ctx, "start", setupUnit); err != nil {
		return nil, err
	}
	silent := 0
	for ; ctx.Err() == nil; time.Sleep(200 * time.Millisecond) {
		data, _, err := h.JournalRead(ctx, setupUnit, "", since, 0, helper.MaxLogLines)
		if err != nil {
			silent++
			continue
		}
		var g *deploy.Gather
		for _, l := range strings.Split(string(data), "\n") {
			var e struct {
				Message   any    `json:"MESSAGE"`
				Transport string `json:"_TRANSPORT"`
			}
			if json.Unmarshal([]byte(l), &e) != nil || e.Transport != "stdout" {
				continue
			}
			said, _ := e.Message.(string)
			if strings.Contains(said, r.ID) {
				g = &deploy.Gather{ID: r.ID}
			}
			if g == nil {
				continue
			}
			if ended, err := g.Add(said); err != nil {
				return nil, err
			} else if ended {
				return map[string]any{"result": g.Result, "silent": silent}, nil
			}
		}
	}
	return nil, ctx.Err()
}

type setupAnswer struct {
	Result deploy.Result
	Silent int // how often the helper did not answer
}

func asksSetup(t *testing.T, r setup.Request) setupAnswer {
	t.Helper()
	r.ID = fmt.Sprintf("%032x", time.Now().UnixNano())
	os.WriteFile("/run/setup.request", []byte(r.Text()), 0o644)
	b, _ := json.Marshal(task(t, "setup", "", nil))
	var a setupAnswer
	if json.Unmarshal(b, &a); len(a.Result["result"]) != 1 {
		t.Fatalf("%s\n%s", b, sh(t, "journalctl -u "+setupUnit+" -n 20 -o cat"))
	}
	return a
}

func signSetup(t *testing.T, o statement.Setup) *setup.Order {
	t.Helper()
	now := time.Now()
	b, _ := json.Marshal(statement.Statement{Version: 1, Kind: "setup", Number: now.UnixMilli(), AgentID: setupAgent, MachineID: sh(t, "cat /etc/machine-id"), Environment: 41,
		EnvironmentKind: "staging", Service: "systemd:" + o.Unit, Authority: "person_with_code", ApprovedBy: "user:7", OperationID: setupAgent, PlanDigest: strings.Repeat("a", 64),
		ExpiresAt: now.Add(time.Hour).UTC().Format("2006-01-02T15:04:05Z"), Setup: &o})
	text, err := canonicaljson.Canonicalize(b)
	if err != nil {
		t.Fatal(err)
	}
	seed, _ := hex.DecodeString("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60") // of signerA, RFC 8032
	return &setup.Order{Statement: string(text), Signature: base64.StdEncoding.EncodeToString(ed25519.Sign(ed25519.NewKeyFromSeed(seed), append([]byte(statement.Prefix), text...)))}
}

const everything = "find /etc /opt/shiso /var/lib/shiso-deploy /var/lib/shiso-closed /var/lib/shiso-jobs -path '*/shiso-job-setup-server/*' -prune -o -printf '%p %m %u %g %s %C@\\n' | grep -v 'shiso-job-setup-server ' | sort; getfacl -R /etc/odoo 2>/dev/null || true"

func TestServer6Setup(t *testing.T) {
	sh(t, "printf '{\"agent_id\":\""+setupAgent+"\",\"machine_id\":\"%s\"}\\n' $(cat /etc/machine-id) >/etc/shiso-agent/enrolled.json")
	// A backup of this service that was allowed by hand says no environment, and would refuse the setup.
	command("yes", "job", "remove", "backup", "--name", "acme")
	// A typed removal of an earlier test left the number of the clock and 10 minutes: orders signed now would be old.
	os.Remove("/var/lib/shiso-deploy/41/state.json")
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	if out := sh(t, "systemd-analyze verify /etc/systemd/system/"+setupUnit+" 2>&1 | grep "+setupUnit+" || true"); out != "" {
		t.Errorf("systemd does not like the unit: %s", out)
	}
	// A later part of a setup makes users in this sandbox.
	os.WriteFile("/run/systemd/system/probe-user.service", []byte(strings.Replace(jobs.SetupText, "/usr/local/bin/shiso-agent job run setup",
		"/usr/sbin/useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin probe", 1)), 0o644)
	if out, _ := try("bash", "-c", "systemctl daemon-reload; systemctl start --wait probe-user; journalctl -u probe-user -o cat; getent passwd probe"); !strings.Contains(out, "/nonexistent") {
		t.Errorf("no user can be made in the sandbox: %s", out)
	}
	sh(t, "userdel probe; rm /run/systemd/system/probe-user.service; systemctl daemon-reload")

	o := statement.Setup{Action: "allow", Part: "deploy", Unit: "odoo-17.service", Deploy: &statement.SetupDeploy{Also: []string{}, Repository: "git@git.example.com:acme/odoo.git",
		Submodules: []string{}, HostKeys: []string{}}}
	look := setup.Request{Environment: 41, Look: &setup.Look{EnvironmentKind: "staging", Setup: o}}
	before := sh(t, everything)
	seen := asksSetup(t, look)
	if fmt.Sprint(seen.Result["result"]) != "[ready]" {
		t.Fatalf("%v", seen)
	}
	t.Log(strings.Join(seen.Result[deploy.Text], "\n"))
	if again := asksSetup(t, look); fmt.Sprint(again.Result) != fmt.Sprint(seen.Result) {
		t.Errorf("not the same text:\n%v", again)
	}
	if after := sh(t, everything); after != before {
		t.Errorf("a look changed something:\n%s\n---\n%s", before, after)
	}
	// What systemd would learn from the reload of a setup, and does not say itself, and a unit that only this user can write.
	for _, c := range []struct{ do, undo, want, reloaded string }{
		{"mkdir -p /run/systemd/system/odoo-.service.d; printf '[Service]\\nUser=root\\n' >/run/systemd/system/odoo-.service.d/x.conf", "rm -r /run/systemd/system/odoo-.service.d", "has not read", "runs as root"},
		{"install -o odoo -m 0644 /dev/null /etc/systemd/system/never-started.service", "rm /etc/systemd/system/never-started.service", "never-started.service", "never-started.service"},
	} {
		sh(t, c.do)
		if _, err := command("no", rules()...); err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%s: %v", c.want, err)
		}
		// asksSetup lets systemd read all units before it asks.
		if got := asksSetup(t, look); fmt.Sprint(got.Result["result"]) != "[refused]" || !strings.Contains(fmt.Sprint(got.Result["reason"]), c.reloaded) {
			t.Errorf("%s: %v", c.reloaded, got)
		}
		sh(t, c.undo+"; systemctl daemon-reload")
	}
	if again := asksSetup(t, look); fmt.Sprint(again.Result) != fmt.Sprint(seen.Result) {
		t.Errorf("not the same text after it was put right:\n%v", again)
	}
	o.Seen = setup.Sum(seen.Result[deploy.Text])
	pid := pidOf(t, "odoo-17")
	order := setup.Request{Environment: 41, Order: signSetup(t, o)}
	done := asksSetup(t, order)
	if fmt.Sprint(done.Result["result"]) != "[done]" {
		t.Fatalf("%v", done)
	}
	t.Logf("the helper did not answer %d times while it was restarted", done.Silent)
	if pidOf(t, "odoo-17") != pid {
		t.Error("Odoo was restarted")
	}
	if out := task(t, "core.deploy.check", "host:1", map[string]any{"unit": "shiso-job-deploy-e41.service"}); out["result"] != "checked" {
		t.Errorf("the deploy job: %v", out)
	}
	if again := asksSetup(t, order); fmt.Sprint(again.Result["result"]) != "[refused]" {
		t.Errorf("the same order again: %v", again)
	}
	if out, err := command("", "job", "last"); err != nil || !strings.Contains(out, "environment 41, deploy, allow, odoo-17.service") {
		t.Errorf("%v %s", err, out)
	}
	// Taken back while an agent asks without a break.
	stop := make(chan struct{})
	ended := make(chan struct{})
	go func() {
		defer close(ended)
		for {
			select {
			case <-stop:
				return
			default:
				try("bash", "-c", "cp /run/setup.request /var/lib/shiso-jobs/shiso-job-setup-server/request.json; chown shiso-agent /var/lib/shiso-jobs/shiso-job-setup-server/request.json; systemctl start "+setupUnit)
			}
		}
	}()
	start := time.Now()
	out, err := command("yes", "job", "remove", "server")
	close(stop)
	<-ended
	if err != nil || time.Since(start) > time.Minute {
		t.Errorf("%v after %s\n%s", err, time.Since(start), out)
	}
	if out := sh(t, "cat "+conf+"; ls /etc/systemd/system /etc/shiso-agent /etc/shiso-agent/jobs"); strings.Contains(out, "shiso-job-") || strings.Contains(out, "server.json") || strings.Contains(out, "deploy-e41") {
		t.Errorf("%s", out)
	}
	sh(t, "systemctl is-active shiso-agent-helper odoo-17")
}

// allRead relies on this order of systemd's: of drop-ins with one name, the first counts.
func TestServer6TheOrderOfDropIns(t *testing.T) {
	order := []string{"/etc/systemd/system/a-b-c.service.d", "/etc/systemd/system/a-b-.service.d", "/etc/systemd/system/a-.service.d", "/usr/lib/systemd/system/a-b-c.service.d",
		"/usr/lib/systemd/system/a-.service.d", "/etc/systemd/system/service.d", "/usr/lib/systemd/system/service.d"}
	sh(t, "printf '[Service]\\nExecStart=/bin/true\\n' >/etc/systemd/system/a-b-c.service")
	defer sh(t, "rm -f /etc/systemd/system/a-b-c.service; systemctl daemon-reload")
	for _, d := range order {
		sh(t, "mkdir -p "+d+"; printf '[Service]\\nNice=1\\n' >"+d+"/zz-order.conf")
		defer sh(t, "rm -f "+d+"/zz-order.conf; rmdir --ignore-fail-on-non-empty "+d)
	}
	for _, d := range order {
		if got := sh(t, "systemctl daemon-reload; systemctl show -p DropInPaths --value a-b-c.service"); !strings.Contains(got, d+"/zz-order.conf") || strings.Count(got, "zz-order.conf") != 1 {
			t.Errorf("not %s but %s", d, got)
		}
		sh(t, "rm "+d+"/zz-order.conf")
	}
}
