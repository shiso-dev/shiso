//go:build realhost

package jobs_test

// `job allow deploy` on the server of host_test.go, after the backup's tests: real systemd, real PostgreSQL, the
// real helper.

import (
	"os"
	"strings"
	"testing"
	"time"
)

const (
	deployUnit = "shiso-job-deploy-acme.service"
	odooDropIn = "/etc/systemd/system/odoo-17.service.d/shiso.conf"
	closedMark = "/var/lib/shiso-closed/systemd:odoo-17.service"
	signerA    = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo=" // the public key of RFC 8032, test 1
	odooPath   = "PYTHONPATH=/opt/shiso/envs/41/current/python"
)

func deployArgs(more ...string) []string {
	return append([]string{"job", "allow", "deploy", "--name", "acme", "--environment", "41", "--unit", "odoo-17.service",
		"--approval-key", signerA, "--repository", "git@git.example.com:acme/odoo.git"}, more...)
}

func rules() []string { return deployArgs("--kind", "staging", "--accept-rules") }

func pidOf(t *testing.T, unit string) string {
	return sh(t, "systemctl show -p MainPID --value "+unit)
}

func postgres(t *testing.T, sql ...string) {
	t.Helper()
	for _, q := range sql {
		if out, err := try("runuser", "-u", "postgres", "--", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-c", q); err != nil {
			t.Fatalf("%s: %s", q, out)
		}
	}
}

func overrideOdoo(t *testing.T, text string) {
	t.Helper()
	const dir = "/run/systemd/system/odoo-17.service.d"
	os.MkdirAll(dir, 0o755)
	os.WriteFile(dir+"/test.conf", []byte("[Service]\n"+text+"\n"), 0o644)
	sh(t, "systemctl daemon-reload")
	t.Cleanup(func() { os.RemoveAll(dir); sh(t, "systemctl daemon-reload") })
}

func TestServer1WhatIsRefusedAndWhatIsShared(t *testing.T) {
	sh(t, "systemctl start odoo-17 postgresql")
	if out, err := command("yes", allowArgs(nil)...); err != nil { // the backup of the same service: not "shared"
		t.Fatal(err, out)
	}
	if out, err := command("no", rules()...); err == nil || !strings.Contains(out, "Type yes") || strings.Contains(out, "SHARED") {
		t.Fatalf("alone on this server: %v %s", err, out)
	}
	for line, want := range map[string]string{
		"ExecStartPre=+/bin/true":            "full rights",
		"ExecStopPost=!!/bin/true":           "full rights",
		"Environment=PYTHONPATH=/opt/odoo":   "PYTHONPATH",
		"SupplementaryGroups=disk":           "disk",
		"AmbientCapabilities=CAP_SYS_ADMIN":  "cap_sys_admin",
		"EnvironmentFile=/etc/odoo/not-here": "EnvironmentFile",
	} {
		overrideOdoo(t, line)
		if out, err := command("yes", deployArgs("--kind", "staging")...); err == nil || !strings.Contains(out, want) {
			t.Errorf("%s: %v %s", line, err, out)
		}
	}
	os.RemoveAll("/run/systemd/system/odoo-17.service.d")
	sh(t, "usermod -aG sudo odoo; systemctl daemon-reload")
	if out, err := command("yes", deployArgs("--kind", "staging")...); err == nil || !strings.Contains(out, "sudo") {
		t.Errorf("group sudo: %v %s", err, out)
	}
	sh(t, "gpasswd -d odoo sudo")

	shared := func(what, want string) {
		t.Helper()
		if out, err := command("yes", rules()...); err == nil || !strings.Contains(out, want) {
			t.Errorf("%s: %v %s", what, err, out)
		}
	}
	for name, text := range map[string]string{"never-started": "User=odoo", "by-number": "User=" + sh(t, "id -u odoo"), "a-template@": "User=odoo"} {
		file := "/etc/systemd/system/" + name + ".service"
		os.WriteFile(file, []byte("[Service]\n"+text+"\nExecStart=/bin/true\n"), 0o644)
		sh(t, "systemctl daemon-reload")
		shared(name, name)
		sh(t, "rm "+file+"; systemctl daemon-reload")
	}
	// The unit says root, and what it starts runs as odoo.
	for name, start := range map[string]string{
		"by-a-script": "/bin/sh -c 'runuser -u odoo -- sleep 600 & wait'",
		"by-setpriv":  "/usr/bin/setpriv --reuid=odoo --regid=odoo --clear-groups sleep 600",
	} {
		file := "/etc/systemd/system/" + name + ".service"
		os.WriteFile(file, []byte("[Service]\nExecStart="+start+"\n"), 0o644)
		sh(t, "systemctl daemon-reload; systemctl start "+name+"; sleep 1")
		shared(name, name+".service runs as the same user")
		sh(t, "systemctl stop "+name+"; rm "+file+"; systemctl daemon-reload")
	}
	// Odoo's user can write over its own command line; the unit still says what root wrote.
	overrideOdoo(t, "ExecStart=\nExecStart=/bin/bash /usr/local/bin/odoo-bin -c /etc/odoo/odoo.conf -r harmless")
	if out, err := command("yes", deployArgs("--kind", "staging")...); err == nil || !strings.Contains(out, "start line") {
		t.Errorf("another start line than that of the process: %v %s", err, out)
	}
	os.RemoveAll("/run/systemd/system/odoo-17.service.d")
	sh(t, "systemctl daemon-reload")
	postgres(t, "CREATE ROLE clientb", "CREATE DATABASE clientb OWNER clientb")
	if out, err := command("no", rules()...); err == nil || strings.Contains(out, "SHARED") {
		t.Errorf("another client's database that the role does not reach: %v %s", err, out)
	}
	postgres(t, "CREATE ROLE between", "GRANT clientb TO between", "GRANT between TO odoo")
	shared("a member of a member of the owner", `"clientb"`)
	postgres(t, "REVOKE between FROM odoo")
	inClientb := func(sql string) {
		t.Helper()
		sh(t, `runuser -u postgres -- psql -Xq -v ON_ERROR_STOP=1 -d clientb -c "`+sql+`"`)
	}
	inClientb("CREATE TABLE salary (amount int)")
	if out, err := command("no", rules()...); err == nil || strings.Contains(out, "SHARED") {
		t.Errorf("a table that the role has no right on: %v %s", err, out)
	}
	for _, right := range []string{"SELECT ON salary", "USAGE ON SCHEMA public", "CONNECT ON DATABASE clientb"} {
		inClientb("GRANT " + right + " TO odoo")
		shared(right, `"clientb"`)
		inClientb("REVOKE " + right + " FROM odoo")
	}
	inClientb("REVOKE clientb FROM between; GRANT SELECT ON salary TO between; GRANT between TO odoo")
	shared("a right of a role it is a member of", `"clientb"`)
	inClientb("REVOKE between FROM odoo; ALTER DATABASE prod OWNER TO clientb; GRANT ALL ON DATABASE prod TO odoo")
	sh(t, "cp -p /etc/odoo/odoo.conf /tmp/odoo.conf; echo 'db_name = prod' >>/etc/odoo/odoo.conf")
	shared("a named database of another owner", `"prod", which db_name names`)
	sh(t, "cp -p /tmp/odoo.conf /etc/odoo/odoo.conf")
	postgres(t, "ALTER DATABASE prod OWNER TO odoo", "CREATE DATABASE second OWNER odoo")
	shared("two databases and no db_name", "has no db_name")
	postgres(t, "DROP DATABASE second", "ALTER ROLE odoo SUPERUSER")
	shared("a superuser", `"clientb"`)
	postgres(t, "ALTER ROLE odoo NOSUPERUSER", "GRANT pg_execute_server_program TO odoo")
	shared("programs of the server", `"clientb"`)
	postgres(t, "REVOKE pg_execute_server_program FROM odoo", "DROP DATABASE clientb", "DROP ROLE clientb", "DROP ROLE between", "ALTER ROLE odoo SUPERUSER")
	if out, err := command("no", rules()...); err == nil || strings.Contains(out, "SHARED") {
		t.Errorf("a superuser alone on its PostgreSQL: %v %s", err, out)
	}
	postgres(t, "ALTER ROLE odoo NOSUPERUSER")
}

// Odoo's user can put anything in the place of its settings: both commands say no, and soon.
func TestServer1SettingsThatAreNoSmallFile(t *testing.T) {
	const settings = "/etc/odoo/odoo.conf"
	sh(t, "mv "+settings+" /etc/odoo/kept")
	defer sh(t, "mv -f /etc/odoo/kept "+settings)
	for what, script := range map[string]string{
		"not a file": "mkfifo " + settings,
		"too large":  "cp /etc/odoo/kept " + settings + "; truncate -s 64M " + settings,
	} {
		sh(t, "rm -f "+settings+"; "+script)
		for _, args := range [][]string{allowArgs(nil), rules()} {
			out, err := try("timeout", append([]string{"-s", "KILL", "20", "/usr/local/bin/shiso-agent"}, args...)...)
			if err == nil || !strings.Contains(out, settings) || !strings.Contains(out, what) {
				t.Errorf("%s, job allow %s: %v %s", what, args[2], err, out)
			}
		}
	}
}

func TestServer2Allow(t *testing.T) {
	pid := pidOf(t, "odoo-17")
	out, err := command("yes", rules()...)
	if err != nil {
		t.Fatal(err, out)
	}
	t.Log(out)
	if pidOf(t, "odoo-17") != pid {
		t.Error("Odoo was restarted")
	}
	if out, err := command("", rules()...); err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("again: %v %s", err, out)
	}
	// A run that wrote its files and ended before systemd read them.
	sh(t, "sleep 1; touch "+odooDropIn)
	if out, err := command("yes", rules()...); err != nil || strings.Contains(out, "nothing changes") || sh(t, "systemctl show -p NeedDaemonReload --value odoo-17") != "no" {
		t.Errorf("not read by systemd: %v %s", err, out)
	}
	if out, err := command("", rules()...); err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("and again: %v %s", err, out)
	}
	if out := sh(t, "systemd-analyze verify /etc/systemd/system/"+deployUnit+" 2>&1 | grep "+deployUnit+" || true"); out != "" {
		t.Errorf("systemd does not like the unit: %s", out)
	}
	if sh(t, "systemctl is-enabled "+deployUnit) != "enabled" {
		t.Error("it does not start with the server")
	}
	sh(t, "systemctl start "+deployUnit+"; sleep 2")
	if out := sh(t, "journalctl -u "+deployUnit+" -o cat; systemctl show -p Result --value "+deployUnit); !strings.Contains(out, `{"v":1,"event":"done"}`) || !strings.HasSuffix(out, "success") {
		t.Errorf("the job: %s", out)
	}
	sh(t, "chmod 0666 /etc/shiso-agent/jobs/deploy-acme.json; systemctl start "+deployUnit+"; sleep 2; chmod 0644 /etc/shiso-agent/jobs/deploy-acme.json")
	if out := sh(t, "journalctl -u "+deployUnit+" -o cat"); !strings.Contains(out, "bad_list") {
		t.Errorf("a list that others can write: %s", out)
	}
	sh(t, "systemctl reset-failed "+deployUnit)
	for _, s := range []string{"ls /var/lib/shiso-deploy/41", "touch /var/lib/shiso-closed/x", "touch /opt/shiso/envs/41/x", "rm -f " + odooDropIn} {
		if can("odoo", s+" && ! test -e "+odooDropIn) || can("shiso-agent", s+" && ! test -e "+odooDropIn) {
			t.Errorf("not only root can: %s", s)
		}
	}
	if can("nobody", "ls /var/lib/shiso-jobs/shiso-job-deploy-acme") || !can("shiso-agent", "touch /var/lib/shiso-jobs/shiso-job-deploy-acme/x") {
		t.Error("the request folder is not as it should be")
	}
	sh(t, "rm -f /var/lib/shiso-jobs/shiso-job-deploy-acme/x")
}

func TestServer3AClosedOdooStaysDown(t *testing.T) {
	sh(t, "sed -i 's/^allow_units = \\[/&\"odoo-17.service\", /' "+conf+" && systemctl restart odoo-17 shiso-agent-helper && sleep 1")
	if got := sh(t, "tr '\\0' '\\n' </proc/"+pidOf(t, "odoo-17")+"/environ"); !strings.Contains(got, odooPath) {
		t.Errorf("after a restart: %s", got)
	}
	if out, err := command("", rules()...); err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("with its own value in the process: %v %s", err, out)
	}
	restart := func() map[string]any {
		return task(t, "core.service.restart", service, map[string]any{"unit": "odoo-17.service"})
	}
	if out := restart(); out["task_error"] != nil {
		t.Fatalf("open: %v", out)
	}
	pid := pidOf(t, "odoo-17")
	sh(t, "touch "+closedMark)
	if out := restart(); out["task_error"] == nil || pidOf(t, "odoo-17") != pid {
		t.Errorf("closed, and the helper restarted it: %v", out)
	}
	for _, how := range []string{"systemctl restart odoo-17", "systemctl start odoo-17", "systemctl stop odoo-17; systemctl start --no-block multi-user.target; systemctl start odoo-17"} {
		sh(t, how+"; sleep 1")
		if got := pidOf(t, "odoo-17"); got != "0" {
			t.Errorf("%s started it", how)
		}
	}
	if out, err := command("yes", "job", "remove", "deploy", "--name", "acme"); err == nil || !strings.Contains(out, closedMark) {
		t.Errorf("removed while it is closed: %v %s", err, out)
	}
	sh(t, "rm "+closedMark+"; systemctl start odoo-17; sleep 1")
	if pidOf(t, "odoo-17") == "0" {
		t.Error("open again, and it does not start")
	}
	for _, name := range []string{"core.service.stop", "core.service.restart"} {
		if out := task(t, name, "service:1."+deployUnit, map[string]any{"unit": deployUnit}); out["task_error"] == nil {
			t.Errorf("%s of the job: %v", name, out)
		}
	}
}

func TestServer4Remove(t *testing.T) {
	out, err := command("yes", "job", "remove", "deploy", "--name", "acme")
	if err != nil {
		t.Fatal(err, out)
	}
	t.Log(out)
	sh(t, "systemctl restart odoo-17; sleep 1")
	if got := sh(t, "tr '\\0' '\\n' </proc/"+pidOf(t, "odoo-17")+"/environ"); !strings.Contains(got, odooPath) {
		t.Errorf("Odoo after the remove: %s", got)
	}
	if out := sh(t, "cat "+odooDropIn+"; ls /etc/systemd/system /etc/systemd/system/multi-user.target.wants /etc/shiso-agent/jobs; ls -d /opt/shiso/envs/41"); strings.Contains(out, "ConditionPathExists") || strings.Contains(out, "deploy-acme") {
		t.Error(out)
	}
	if out, _ := command("", "job", "list"); !strings.Contains(out, "shiso-job-backup-acme") || strings.Contains(out, "deploy") {
		t.Errorf("list: %s", out)
	}
	time.Sleep(time.Second)
	sh(t, "systemctl is-active shiso-agent-helper")
}
