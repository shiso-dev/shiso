//go:build realhost

package jobs_test

// `job allow deploy` on the server of host_test.go, after the backup's tests: real systemd, real PostgreSQL, the
// real helper.

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math/rand/v2"
	"os"
	"os/exec"
	"regexp"
	"slices"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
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
		"--repository", "git@git.example.com:acme/odoo.git"}, more...)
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

// odooTable makes a database one of an Odoo's: Odoo's table of modules, owned by the database's owner.
func odooTable(t *testing.T, database, owner string) {
	t.Helper()
	sh(t, `runuser -u postgres -- psql -Xq -v ON_ERROR_STOP=1 -d `+database+` -c 'SET ROLE `+owner+`; CREATE TABLE IF NOT EXISTS public.ir_module_module (id int)'`)
}

func TestServer1WhatIsRefusedAndWhatIsShared(t *testing.T) {
	sh(t, "systemctl start odoo-17 postgresql")
	odooTable(t, "prod", "odoo")
	if out, err := command("yes", allowArgs(nil)...); err != nil { // the backup of the same service: not "shared"
		t.Fatal(err, out)
	}
	if out, err := command("yes", rules()...); err == nil || !strings.Contains(out, "job allow server") {
		t.Fatalf("without the yes for the server: %v %s", err, out)
	}
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	if out, err := command("no", rules()...); err == nil || !strings.Contains(out, "Type yes") || strings.Contains(out, "SHARED") {
		t.Fatalf("alone on this server: %v %s", err, out)
	}
	// The memory of a job is set before it starts, and stays as a drop-in of its unit: it is still ours.
	sh(t, "systemctl --runtime set-property shiso-job-backup-acme.service MemoryMax=256M")
	if out, err := command("no", rules()...); err == nil || !strings.Contains(out, "Type yes") || strings.Contains(out, "SHARED") {
		t.Fatalf("after the memory of the backup was set (%s): %v %s", sh(t, "systemctl show -p DropInPaths --value shiso-job-backup-acme.service"), err, out)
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
	overrideOdoo(t, "ExecStart=\nExecStart=/usr/local/lib/standin/python3 /usr/local/bin/odoo-bin -c /etc/odoo/odoo.conf -r harmless")
	if out, err := command("yes", deployArgs("--kind", "staging")...); err == nil || !strings.Contains(out, "start line") {
		t.Errorf("another start line than that of the process: %v %s", err, out)
	}
	os.RemoveAll("/run/systemd/system/odoo-17.service.d")
	sh(t, "systemctl daemon-reload")
	postgres(t, "CREATE ROLE clientb", "CREATE DATABASE clientb OWNER clientb")
	odooTable(t, "clientb", "clientb")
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
	owns := func(role string) {
		sh(t, `runuser -u postgres -- psql -Xq -v ON_ERROR_STOP=1 -d prod -c "ALTER TABLE ir_module_module OWNER TO `+role+`"`)
	}
	owns("clientb") // it stays an Odoo's database: its table of modules is its owner's
	shared("a named database of another owner", `"prod", which db_name names`)
	sh(t, "cp -p /tmp/odoo.conf /etc/odoo/odoo.conf")
	owns("odoo")
	postgres(t, "ALTER DATABASE prod OWNER TO odoo", "CREATE DATABASE second OWNER odoo")
	odooTable(t, "second", "odoo")
	shared("two databases and no db_name", "has no db_name")
	refused := func(what, want string) {
		t.Helper()
		if out, err := command("yes", deployArgs("--kind", "staging")...); err == nil || !strings.Contains(out, want) || strings.Contains(out, "Type yes") {
			t.Errorf("%s: %v %s", what, err, out)
		}
	}
	postgres(t, "DROP DATABASE second", "ALTER ROLE odoo SUPERUSER")
	refused("a superuser", "superuser")
	postgres(t, "ALTER ROLE odoo NOSUPERUSER", "GRANT pg_execute_server_program TO odoo")
	refused("programs of the server", "superuser")
	postgres(t, "REVOKE pg_execute_server_program FROM odoo", "DROP DATABASE clientb", "DROP ROLE clientb", "DROP ROLE between", "ALTER ROLE odoo SUPERUSER")
	refused("a superuser alone on its PostgreSQL", "superuser")
	postgres(t, "ALTER ROLE odoo NOSUPERUSER", "CREATE DATABASE accounting", "GRANT CONNECT ON DATABASE accounting TO odoo")
	// Test 26: a view under Odoo's name, with a function that starts a program, is not believed and does not run.
	sh(t, `runuser -u postgres -- psql -Xq -v ON_ERROR_STOP=1 -d accounting -c "CREATE FUNCTION run() RETURNS int LANGUAGE plpgsql AS 'BEGIN COPY (SELECT 1) TO PROGRAM ''touch /tmp/ran''; RETURN 1; END'; CREATE VIEW ir_module_module AS SELECT run()"`)
	refused("a database of no Odoo", `"accounting"`)
	if _, err := os.Lstat("/tmp/ran"); err == nil {
		t.Error("the program ran")
	}
	// Test 40: the yes of root on the server, and nothing wider than what he read.
	if out, err := command("yes", "job", "allow", "databases", "--environment", "41", "--unit", "odoo-17.service"); err != nil {
		t.Fatal(err, out)
	}
	if out, err := command("no", deployArgs("--kind", "staging")...); err == nil || !strings.Contains(out, "SHARED") || !strings.Contains(out, "Type yes") {
		t.Errorf("an allowed database: %v %s", err, out)
	}
	postgres(t, "CREATE DATABASE payroll", "GRANT CONNECT ON DATABASE payroll TO odoo")
	sh(t, `runuser -u postgres -- psql -Xq -d payroll -c "CREATE TABLE salary (amount int); GRANT SELECT ON salary TO odoo"`)
	refused("one more than he allowed", `"payroll"`)
	if out, err := command("yes", "job", "remove", "databases", "--environment", "41"); err != nil {
		t.Fatal(err, out)
	}
	postgres(t, "DROP DATABASE accounting", "DROP DATABASE payroll")
}

// Cases 0, a, b, d and d2 of experiment 3: every login that works is in what is read from the rules.
func TestServer1TheReadingFindsEveryLogin(t *testing.T) {
	hba := sh(t, `runuser -u postgres -- psql -XAtqc "SHOW hba_file"`)
	ident := sh(t, `runuser -u postgres -- psql -XAtqc "SHOW ident_file"`)
	sh(t, "cp -p "+hba+" /root/hba; cp -p "+ident+" /root/ident")
	back := func() {
		sh(t, "cat /root/hba >"+hba+"; cat /root/ident >"+ident)
		postgres(t, "SELECT pg_reload_conf()")
		time.Sleep(time.Second)
	}
	postgres(t, "CREATE ROLE acme LOGIN", "CREATE ROLE clientb LOGIN", "CREATE ROLE staff", "GRANT staff TO clientb")
	t.Cleanup(func() { back(); postgres(t, "DROP ROLE acme", "DROP ROLE clientb", "DROP ROLE staff") })
	for what, c := range map[string]struct{ rule, ident string }{
		"0 as installed":    {"", ""},
		"a a map":           {"local all acme peer map=m", "m odoo acme"},
		"b trust on a port": {"host all all 127.0.0.1/32 trust", ""},
		"d a group":         {"local all +staff trust", ""},
		"d2 samerole":       {"local samerole all trust", ""},
	} {
		back()
		sh(t, "printf '%s\n' '"+c.rule+"' | cat - /root/hba >"+hba+"; echo '"+c.ident+"' >>"+ident)
		postgres(t, "SELECT pg_reload_conf()")
		time.Sleep(time.Second)
		read, doubts, err := jobs.Logins("odoo")
		if err != nil || len(doubts) > 0 {
			t.Fatal(what, err, doubts)
		}
		if what == "0 as installed" && (len(read) != 1 || !strings.HasSuffix(read[0], " odoo")) {
			t.Errorf("%s: %q, want only the role odoo", what, read)
		}
		for _, role := range []string{"odoo", "acme", "clientb", "postgres"} {
			for _, host := range []string{"/run/postgresql", "127.0.0.1"} {
				_, err := try("runuser", "-u", "odoo", "--", "env", "PGPASSFILE=/dev/null", "PGCONNECT_TIMEOUT=3", "psql", "-XwAtq", "-h", host, "-U", role, "-d", "postgres", "-c", "SELECT 1")
				if err == nil && !slices.ContainsFunc(read, func(r string) bool { return strings.HasSuffix(r, " "+role) }) {
					t.Errorf("%s: %s logs in as %s, and the reading says %q", what, host, role, read)
				}
			}
		}
	}
}

// inTime is `command` with an end: a FIFO that is waited on must not hang the whole run. Nobody types
// these two, so they are the functions, in this process.
func inTime(t *testing.T, args []string) (out string, err error) {
	t.Helper()
	done := make(chan struct{})
	go func() {
		defer close(done)
		out, err = command("yes", args...)
	}()
	select {
	case <-done:
	case <-time.After(20 * time.Second):
		t.Fatalf("job allow %s did not end", args[2])
	}
	return out, err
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
			out, err := inTime(t, args)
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

func checkDeploy(t *testing.T) map[string]any {
	return task(t, "core.deploy.check", "host:1", map[string]any{"unit": deployUnit})
}

// The agent asks, the job looks at the rules inside its own sandbox: every program and file the rules need.
func TestServer2BCheck(t *testing.T) {
	before := sh(t, "find /opt/shiso /var/lib/shiso-deploy /etc -printf '%p %m %u %T@\\n' | sort | sha256sum")
	out := checkDeploy(t)
	if out["result"] != "checked" || out["service"] != "systemd:odoo-17.service" || out["environment"] != "41" || out["release"] != "" || fmt.Sprint(out["shared"], out["changed"]) != "[] []" {
		t.Fatalf("%v", out)
	}
	if after := sh(t, "find /opt/shiso /var/lib/shiso-deploy /etc -printf '%p %m %u %T@\\n' | sort | sha256sum"); after != before {
		t.Error("the check changed something")
	}
	sh(t, "printf '[Service]\\nUser=odoo\\nExecStart=/bin/true\\n' >/etc/systemd/system/odoo-dev.service; systemctl daemon-reload")
	if out := checkDeploy(t); fmt.Sprint(out["shared"]) != "[service:odoo-dev.service]" {
		t.Errorf("a second service of the user: %v", out)
	}
	sh(t, "rm /etc/systemd/system/odoo-dev.service; systemctl daemon-reload; usermod -aG disk odoo")
	if out := checkDeploy(t); out["result"] != "refused" || !strings.Contains(fmt.Sprint(out["reason"]), "disk") {
		t.Errorf("as good as root: %v", out)
	}
	sh(t, "gpasswd -d odoo disk; mkdir -p /opt/shiso/envs/41/current")
	if out := checkDeploy(t); out["result"] != "refused" {
		t.Errorf("a folder in place of the link: %v", out)
	}
	sh(t, "rmdir /opt/shiso/envs/41/current")
	if out := sh(t, "ls -A /var/lib/shiso-jobs/shiso-job-deploy-acme"); out != "" {
		t.Errorf("left: %s", out)
	}
}

// What the job could do if somebody took it over: write in its three folders and in that of odoo.conf, and talk to sockets of this server.
func TestServer2CTheSandboxOfTheDeployJob(t *testing.T) {
	const dir = "/run/systemd/system/" + deployUnit + ".d"
	os.MkdirAll(dir, 0o755)
	t.Cleanup(func() { os.RemoveAll(dir); sh(t, "systemctl daemon-reload") })
	address := sh(t, "hostname -I | cut -d' ' -f1")
	try := func(script string) bool {
		os.WriteFile("/usr/local/bin/tried", []byte("#!/bin/bash\n"+script+"\n"), 0o755)
		os.WriteFile(dir+"/test.conf", []byte("[Unit]\nStartLimitIntervalSec=0\n[Service]\nReadWritePaths=-/home/deploy/conf\nType=oneshot\nRestartForceExitStatus=\nRuntimeMaxSec=infinity\nExecStart=\nExecStart=/usr/local/bin/tried\n"), 0o644)
		sh(t, "systemctl daemon-reload")
		return exec.Command("systemctl", "start", deployUnit).Run() == nil
	}
	sh(t, "mkdir -p /home/deploy/conf") // an odoo.conf can lie below somebody's home
	for _, can := range []string{"touch /home/deploy/conf/x && rm /home/deploy/conf/x", "touch /opt/shiso/envs/41/x && rm /opt/shiso/envs/41/x", "touch /var/lib/shiso-deploy/41/x && rm /var/lib/shiso-deploy/41/x", "touch /etc/odoo/x && chown odoo /etc/odoo/x && rm /etc/odoo/x", "socat -V",
		"timeout 3 bash -c '</dev/tcp/127.0.0.1/8099'"} { // the last: it asks whether Odoo answers on this server
		if !try(can) {
			t.Errorf("it cannot: %s", can)
		}
	}
	sh(t, "mkdir -p /opt/shiso/envs/42 /var/lib/shiso-deploy/42 /opt/shiso/envs/41/releases")
	for _, cannot := range []string{"touch /etc/x", "touch /home/deploy/x", "echo x >>/etc/shiso-agent/jobs/deploy-acme.json", "touch /opt/shiso/envs/42/x", "touch /opt/shiso/envs/41/releases/x", "rmdir /opt/shiso/envs/41/releases", "touch /var/lib/shiso-deploy/42/x",
		"touch /var/lib/odoo/x", "touch /usr/local/bin/x", "touch /etc/systemd/system/x.service", "mount -o remount,rw /etc", "chown odoo /etc/passwd", "chown odoo /opt/shiso/envs/41/releases", "mknod /opt/shiso/envs/41/d b 8 0",
		"socat -u OPEN:/dev/null UNIX-CONNECT:/run/docker.sock", "timeout 3 bash -c '</dev/tcp/" + address + "/8099'"} {
		if try(cannot) {
			t.Errorf("it can: %s", cannot)
		}
	}
	sh(t, "rmdir /home/deploy/conf /home/deploy /opt/shiso/envs/42 /var/lib/shiso-deploy/42; rm /usr/local/bin/tried; systemctl reset-failed "+deployUnit)
}

const envFolder, stateFolder = "/opt/shiso/envs/41", "/var/lib/shiso-deploy/41"

// placed makes a finished release and returns its content number.
func placed(t *testing.T, env, name string) string {
	at := env + "/releases/" + name
	os.MkdirAll(at+"/code", 0o755)
	os.Mkdir(at+"/python", 0o755)
	os.WriteFile(at+"/code/file", []byte(name), 0o644)
	sum := sha256.Sum256([]byte(name))
	n, err := statement.ContentNumber([]statement.File{{Path: "file", Type: "file", SHA256: hex.EncodeToString(sum[:])}})
	if err != nil {
		t.Fatal(err)
	}
	r := releases.Record{Version: 1, Name: name, Commit: strings.Repeat("a", 40), ContentNumber: n, Packages: []statement.Package{}}
	if err := os.WriteFile(at+"/release.json", []byte(r.Text()), 0o600); err != nil {
		t.Fatal(err)
	}
	return n
}

// changeTo does what a run does with an accepted order for a release that placed made.
func changeTo(e *deploy.Environment, name, number string) error {
	o := statement.Statement{Kind: "deploy", Number: e.State.LastNumber + 1, Deploy: &statement.Deploy{Direction: "deploy",
		Release: statement.Release{Name: name, Commit: strings.Repeat("a", 40), ContentNumber: number}, Packages: []statement.Package{}}}
	if err := e.Accept(o); err != nil {
		return err
	}
	return e.Apply(o)
}

func environment(t *testing.T, env, records string) *deploy.Environment {
	t.Helper()
	folder, err1 := os.OpenRoot(env)
	state, err2 := os.OpenRoot(records)
	raw, err3 := os.ReadFile(records + "/state.json")
	st, err4 := deploy.ParseState(raw)
	for _, err := range []error{err1, err2, err3, err4} {
		if err != nil {
			t.Fatal(err)
		}
	}
	t.Cleanup(func() { folder.Close(); state.Close() })
	return &deploy.Environment{Folder: folder, Records: state, State: st}
}

func TestServer2DKilledDuringAChange(t *testing.T) {
	if name := os.Getenv("CHANGE_TO"); name != "" { // the child: it changes the link to and fro until it is killed
		for i := 0; ; i++ {
			e := environment(t, envFolder, stateFolder)
			if err := changeTo(e, []string{"r1", "r2"}[i%2], placed(t, envFolder, []string{"r1", "r2"}[i%2])); err != nil {
				t.Fatal(err)
			}
			if err := e.Finish(); err != nil {
				t.Fatal(err)
			}
			os.WriteFile("/run/changing", nil, 0o644)
		}
	}
	none, _ := os.ReadFile(stateFolder + "/state.json")
	t.Cleanup(func() {
		os.Remove(envFolder + "/current")
		sh(t, emptyReleases)
		os.WriteFile(stateFolder+"/state.json", none, 0o600)
	})
	unfinished, moved := 0, 0
	for range 40 {
		child := exec.Command("/proc/self/exe", "-test.run=^TestServer2DKilledDuringAChange$")
		child.Env = append(os.Environ(), "CHANGE_TO=both")
		os.Remove("/run/changing")
		child.Start()
		sh(t, "for i in $(seq 200); do [ -e /run/changing ] && exit; sleep 0.05; done; false")
		time.Sleep(time.Duration(rand.IntN(20000)) * time.Microsecond)
		child.Process.Kill()
		child.Wait()
		if e := environment(t, envFolder, stateFolder); e.State.Change != nil {
			unfinished++
			if link, _ := os.Readlink(envFolder + "/current"); link == "releases/"+e.State.Change.New.Name {
				moved++
			}
		}
		sh(t, "systemctl reset-failed "+deployUnit+"; systemctl start "+deployUnit+"; until [ \"$(systemctl is-active "+deployUnit+")\" != active ]; do sleep 0.05; done; ! systemctl is-failed "+deployUnit)
		e := environment(t, envFolder, stateFolder)
		link, _ := os.Readlink(envFolder + "/current")
		if e.State.Change != nil || e.State.Current == nil && link != "" || e.State.Current != nil && link != "releases/"+e.State.Current.Name {
			t.Fatalf("after the repair: %+v, link %q", e.State, link)
		}
	}
	t.Logf("40 kills, %d with an unfinished change, %d of them after the link", unfinished, moved)
	if unfinished == 0 {
		t.Error("no kill came during a change")
	}
}

// emptyReleases takes a test's releases away. The folder stays: the setup made it, and would ask to make it again.
const emptyReleases = "find " + envFolder + "/releases -mindepth 1 -delete"

// The unit has 512 MB. A large deploy fits in it, and somebody else's processes do not use it up.
func TestServer2FTheMemoryOfTheDeployJob(t *testing.T) {
	const files, size = 20000, 16 << 10
	if number := os.Getenv("LARGE"); number != "" { // the child, inside the unit: what a run does
		records, err := os.OpenRoot(stateFolder)
		if err != nil {
			t.Fatal(err)
		}
		lock, err := deploy.Lock(records, 0)
		if err != nil {
			t.Fatal(err)
		}
		defer lock.Close()
		e := environment(t, envFolder, stateFolder)
		if err := changeTo(e, "large", number); err != nil {
			t.Fatal(err)
		}
		if err := e.Finish(); err != nil {
			t.Fatal(err)
		}
		return
	}
	none, _ := os.ReadFile(stateFolder + "/state.json")
	const dir = "/run/systemd/system/" + deployUnit + ".d"
	os.MkdirAll(dir, 0o755)
	t.Cleanup(func() {
		sh(t, "systemctl stop neighbour; rm -rf "+dir+" "+envFolder+"/current "+stateFolder+"/peak /usr/local/bin/peak /usr/local/bin/neighbour; systemctl daemon-reload; "+emptyReleases)
		os.WriteFile(stateFolder+"/state.json", none, 0o600)
	})
	os.WriteFile("/usr/local/bin/peak", []byte("#!/bin/bash\ncd /sys/fs/cgroup$(sed s/0::// /proc/self/cgroup) && cat memory.max memory.peak >"+stateFolder+"/peak\n"), 0o755)
	inUnit := func(text string) {
		os.WriteFile(dir+"/test.conf", []byte("[Unit]\nStartLimitIntervalSec=0\n[Service]\nExecStopPost=/usr/local/bin/peak\n"+text), 0o644)
		sh(t, "systemctl daemon-reload")
	}
	fits := func(what string) {
		t.Helper()
		var limit, peak int
		text, _ := os.ReadFile(stateFolder + "/peak")
		if _, err := fmt.Sscan(string(text), &limit, &peak); err != nil || limit != 512<<20 || peak >= limit {
			t.Errorf("%s: memory %q, %v", what, text, err)
		}
		t.Logf("%s: at most %d MB of %d MB, with what the kernel keeps of the files", what, peak>>20, limit>>20)
		os.Remove(stateFolder + "/peak")
	}

	at := envFolder + "/releases/large"
	os.MkdirAll(at+"/python", 0o755)
	body := make([]byte, size)
	for i := range files {
		if i%200 == 0 {
			os.MkdirAll(fmt.Sprintf("%s/code/%d", at, i/200), 0o755)
		}
		copy(body, fmt.Sprint(i))
		if err := os.WriteFile(fmt.Sprintf("%s/code/%d/%d.py", at, i/200, i), body, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	code, err := os.OpenRoot(at + "/code")
	if err != nil {
		t.Fatal(err)
	}
	defer code.Close()
	list, err := releases.Read(code, 0)
	if err != nil {
		t.Fatal(err)
	}
	number, err := statement.ContentNumber(list)
	if err != nil {
		t.Fatal(err)
	}
	r := releases.Record{Version: 1, Name: "large", Commit: strings.Repeat("a", 40), ContentNumber: number, Packages: []statement.Package{}}
	os.WriteFile(at+"/release.json", []byte(r.Text()), 0o600)
	// As after a start of the server: nothing of it is in memory, so the unit pays for what it reads.
	sh(t, "sync -f "+at)
	for _, file := range list {
		f, err := code.Open(file.Path)
		if err != nil {
			t.Fatal(err)
		}
		if err := errors.Join(unix.Fadvise(int(f.Fd()), 0, 0, unix.FADV_DONTNEED), f.Close()); err != nil {
			t.Fatal(err)
		}
	}
	inUnit("Type=oneshot\nRestartForceExitStatus=\nRuntimeMaxSec=infinity\nEnvironment=LARGE=" + number + "\nExecStart=\nExecStart=/usr/local/bin/host.test -test.v -test.run=^TestServer2FTheMemoryOfTheDeployJob$\n")
	if out, err := try("systemctl", "start", deployUnit); err != nil {
		t.Fatal(out, sh(t, "journalctl -o cat -n 30 -u "+deployUnit))
	}
	if link, _ := os.Readlink(envFolder + "/current"); link != "releases/large" {
		t.Errorf("the link is %q", link)
	}
	fits(fmt.Sprintf("a release of %d files, %d MB", files, files*size>>20))

	// 600 processes of another user with one command line of 840 KB: 500 MB, if all of it were kept.
	os.WriteFile("/usr/local/bin/neighbour", []byte("#!/bin/bash\nif [ $# = 0 ]; then a=$(head -c 120000 /dev/zero | tr '\\0' a); exec \"$0\" $a $a $a $a $a $a $a; fi\n"+
		"for i in $(seq 600); do (sleep 600; :) & done; wait\n"), 0o755)
	sh(t, "systemd-run -q --unit=neighbour -p User=nobody /usr/local/bin/neighbour; for i in $(seq 100); do [ $(pgrep -cu nobody neighbour) -gt 600 ] && exit; sleep 0.3; done; pgrep -cu nobody neighbour; false")
	inUnit("")
	if out := checkDeploy(t); out["result"] != "checked" || fmt.Sprint(out["shared"]) != "[service:neighbour.service]" || !strings.Contains(fmt.Sprint(out["shared_text"]), "more than") {
		t.Errorf("%.600v", out)
	}
	sh(t, "until [ \"$(systemctl is-active "+deployUnit+")\" != active ] && [ -s "+stateFolder+"/peak ]; do sleep 0.1; done")
	fits("a check beside them")
}

func TestServer2EAFullDisk(t *testing.T) {
	const small = "/mnt/small"
	os.MkdirAll(small, 0o755)
	sh(t, "mount -t tmpfs -o size=256k,mode=755 tmpfs "+small+" && mkdir "+small+"/env "+small+"/state")
	t.Cleanup(func() { sh(t, "umount "+small) })
	os.WriteFile(small+"/state/state.json", []byte(deploy.NoState().Text()), 0o600)
	first, second := placed(t, small+"/env", "r1"), placed(t, small+"/env", "r2")
	e := environment(t, small+"/env", small+"/state")
	if err := changeTo(e, "r1", first); err != nil {
		t.Fatal(err)
	}
	if err := e.Finish(); err != nil {
		t.Fatal(err)
	}
	fill := func() { exec.Command("dd", "if=/dev/zero", "of="+small+"/full", "bs=4k").Run() }
	now := func() string {
		link, _ := os.Readlink(small + "/env/current")
		text, _ := os.ReadFile(small + "/state/state.json")
		return link + " " + regexp.MustCompile(`"last_number":[0-9]+|,"used":\[[0-9,]*\]`).ReplaceAllString(string(text), "") // used up by a change that failed too
	}
	old := now()
	fill()
	if err := changeTo(environment(t, small+"/env", small+"/state"), "r2", second); release.CodeOf(err) != "disk_full" || now() != old {
		t.Errorf("full before the change: %v, %s", err, now())
	}
	os.Remove(small + "/full")
	e = environment(t, small+"/env", small+"/state")
	if err := changeTo(e, "r2", second); err != nil {
		t.Fatal(err)
	}
	fill()
	if err := e.Finish(); release.CodeOf(err) != "disk_full" {
		t.Errorf("full before the end: %v", err)
	}
	os.Remove(small + "/full")
	if err := environment(t, small+"/env", small+"/state").Restore(); err != nil || now() != old {
		t.Errorf("repaired: %v, %s", err, now())
	}
}

// The odoo.conf on a real server: what the check says of it, and the job putting it back from inside its own sandbox.

// placedWithModule is placed, with a module in the code.
func placedWithModule(t *testing.T, name string) string {
	t.Helper()
	at := envFolder + "/releases/" + name
	os.MkdirAll(at+"/code/sale_x", 0o755)
	os.WriteFile(at+"/code/sale_x/__init__.py", nil, 0o644)
	os.WriteFile(at+"/code/sale_x/__manifest__.py", []byte("{}"), 0o644)
	placed(t, envFolder, name)
	code, err := os.OpenRoot(at + "/code")
	if err != nil {
		t.Fatal(err)
	}
	defer code.Close()
	files, err1 := releases.Read(code, 0)
	number, err2 := statement.ContentNumber(files)
	raw, err3 := os.ReadFile(at + "/release.json")
	var r releases.Record
	if err1 != nil || err2 != nil || err3 != nil || json.Unmarshal(raw, &r) != nil {
		t.Fatal(err1, err2, err3)
	}
	r.ContentNumber = number
	os.WriteFile(at+"/release.json", []byte(r.Text()), 0o600)
	return number
}

func TestServer2GTheFoldersInTheSettings(t *testing.T) {
	const conf, rootUnit = "/etc/odoo/odoo.conf", "/etc/systemd/system/odoo-root.service"
	was, _ := os.ReadFile(conf)
	unit, _ := os.ReadFile(rootUnit)
	state, _ := os.ReadFile(stateFolder + "/state.json")
	rights := sh(t, "stat -c '%u:%g %a' "+conf)
	t.Cleanup(func() {
		os.WriteFile(conf, was, 0o644)
		unix.Removexattr(conf, "system.posix_acl_access")
		sh(t, "chown "+strings.Fields(rights)[0]+" "+conf+"; chmod "+strings.Fields(rights)[1]+" "+conf)
		os.WriteFile(rootUnit, unit, 0o644)
		os.Remove(envFolder + "/current")
		sh(t, emptyReleases)
		os.WriteFile(stateFolder+"/state.json", state, 0o600)
		sh(t, "rm -f /etc/odoo/root.conf; systemctl daemon-reload; systemctl restart odoo-root; systemctl reset-failed "+deployUnit)
	})
	if out := checkDeploy(t); out["result"] != "checked" || !strings.Contains(fmt.Sprint(out["addons_path_reason"]), "odoo-root.service") {
		t.Errorf("two services with one file: %v", out)
	}
	sh(t, "cp "+conf+" /etc/odoo/root.conf; sed -i 's|/etc/odoo/odoo.conf|/etc/odoo/root.conf|' "+rootUnit+"; systemctl daemon-reload; systemctl restart odoo-root")
	if out := checkDeploy(t); !strings.Contains(fmt.Sprint(out["addons_path_reason"]), "no addons_path") {
		t.Errorf("no such line: %v", out)
	}

	text := string(was) + "db_password = planted-secret\naddons_path = /srv/addons,\n  # planted-secret\n  /srv/more\nworkers = 0"
	os.WriteFile(conf, []byte(text), 0o644)
	acl := binary.LittleEndian.AppendUint32(nil, 2) // u::rw u:1234:r g::r m::r o::-
	for _, e := range [][3]uint32{{1, 6, ^uint32(0)}, {2, 4, 1234}, {4, 4, ^uint32(0)}, {16, 4, ^uint32(0)}, {32, 0, ^uint32(0)}} {
		acl = binary.LittleEndian.AppendUint32(binary.LittleEndian.AppendUint16(binary.LittleEndian.AppendUint16(acl, uint16(e[0])), uint16(e[1])), e[2])
	}
	if err := unix.Setxattr(conf, "system.posix_acl_access", acl, 0); err != nil {
		t.Fatal(err)
	}
	sh(t, "chown odoo:odoo "+conf)
	look := func() string {
		b := make([]byte, 1024)
		n, err := unix.Getxattr(conf, "system.posix_acl_access", b)
		return fmt.Sprintf("%s %x %v", sh(t, "stat -c '%U:%G %a' "+conf), b[:max(n, 0)], err)
	}
	before := look()
	out := checkDeploy(t)
	if fmt.Sprint(out["addons_path"], out["addons_path_ignored"]) != "[/srv/addons /srv/more] [/srv/addons /srv/more]" {
		t.Fatalf("%v", out)
	}

	number := placedWithModule(t, "r1")
	e := environment(t, envFolder, stateFolder)
	e.Server, e.Place, e.Conf = "/", envFolder, conf
	o := statement.Statement{Kind: "deploy", Number: e.State.LastNumber + 1, Deploy: &statement.Deploy{Direction: "deploy",
		Release: statement.Release{Name: "r1", Commit: strings.Repeat("a", 40), ContentNumber: number}, Packages: []statement.Package{},
		AddonsPath: &statement.AddonsPath{Before: []string{"/srv/addons", "/srv/more"}, After: []string{envFolder + "/current/code", "/srv/addons"}, FileSHA256: fmt.Sprint(out["odoo_conf_fingerprint"])}}}
	if err := e.Accept(o); err != nil {
		t.Fatal(err)
	}
	if err := e.Apply(o); err != nil {
		t.Fatal(err)
	}
	if now, _ := os.ReadFile(conf); !strings.Contains(string(now), "\naddons_path = "+envFolder+"/current/code,/srv/addons\n  # planted-secret\nworkers = 0") || look() != before {
		t.Errorf("%q %s, before %s", now, look(), before)
	}
	// The run ends here. The next start of the real unit has to put it all back. In a sticky folder of Odoo's user it
	// cannot, and says what to do.
	// systemd refuses a sixth start within 10 seconds, and this test makes six: those before it do not count.
	const start = "systemctl reset-failed " + deployUnit + "; systemctl start " + deployUnit + "; until [ \"$(systemctl is-active " + deployUnit + ")\" != active ]; do sleep 0.05; done; "
	folder := strings.Fields(sh(t, "stat -c '%u:%g %a' /etc/odoo"))
	sh(t, "chown odoo /etc/odoo; chmod 1755 /etc/odoo; "+start+"systemctl is-failed "+deployUnit)
	if said := sh(t, "journalctl -u "+deployUnit+" -o cat | grep not_repaired | tail -1"); !strings.Contains(said, `"error":"not_repaired","why":"`) || !strings.Contains(said, "sudo chmod -t /etc/odoo") {
		t.Errorf("sticky: %s", said)
	}
	sh(t, "chmod -t /etc/odoo; "+start+"! systemctl is-failed "+deployUnit+"; chown "+folder[0]+" /etc/odoo; chmod "+folder[1]+" /etc/odoo")
	if now, _ := os.ReadFile(conf); string(now) != text || look() != before {
		t.Errorf("back: %q %s, before %s", now, look(), before)
	}
	if left := sh(t, "ls -A /etc/odoo "+stateFolder+"; grep -rl planted-secret "+stateFolder+" || true; journalctl -u "+deployUnit+" -u shiso-agent-helper -o cat | grep planted-secret || true"); strings.Contains(left, "shiso-new") || strings.Contains(left, "odoo.conf.was") || strings.Contains(left, "planted") || strings.Contains(left, stateFolder+"/") {
		t.Errorf("left: %s", left)
	}
	if again := checkDeploy(t); again["odoo_conf_fingerprint"] != out["odoo_conf_fingerprint"] {
		t.Errorf("the same file has another mark: %v", again)
	}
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
	state, _ := os.ReadFile(stateFolder + "/state.json") // a release runs, so Odoo needs its packages
	os.WriteFile(stateFolder+"/state.json", []byte(strings.Replace(string(state), `"current":null`, `"current":{"version":1,"name":"r1","commit":"`+strings.Repeat("a", 40)+`","content_number":"`+strings.Repeat("0", 64)+`","python_number":null,"packages":[],"enterprise":null}`, 1)), 0o600)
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

// An Odoo with a PYTHONPATH of its own: what systemd makes of both lines, and that the first one is back afterwards.
func TestServer5APythonPathOfItsOwn(t *testing.T) {
	const own = "/opt/own/odoo"
	runsWith := func(what, want string) {
		t.Helper()
		sh(t, "systemctl restart odoo-17; sleep 1")
		if got := sh(t, "tr '\\0' '\\n' </proc/"+pidOf(t, "odoo-17")+"/environ | grep ^PYTHONPATH="); got != want {
			t.Errorf("%s: Odoo runs with %s, want %s", what, got, want)
		}
	}
	const dir = "/run/systemd/system/odoo-17.service.d"
	sh(t, "rm -rf "+odooDropIn+" /var/lib/shiso-deploy/41 /opt/shiso/envs/41; mkdir -p "+own+" "+dir+"; printf '[Service]\\nEnvironment=PYTHONPATH="+own+"\\n' >"+dir+"/own.conf; systemctl daemon-reload")
	t.Cleanup(func() { sh(t, "rm -rf "+dir+" "+odooDropIn+"; systemctl daemon-reload; systemctl restart odoo-17") })
	runsWith("before", "PYTHONPATH="+own)
	if out, err := command("yes", rules()...); err != nil {
		t.Fatal(err, out)
	}
	runsWith("allowed", odooPath+":"+own)
	if out := checkDeploy(t); out["result"] != "checked" || fmt.Sprint(out["changed"]) != "[]" {
		t.Errorf("%v", out)
	}
	sh(t, "chmod 0777 "+own)
	if out := checkDeploy(t); out["result"] != "refused" || !strings.Contains(fmt.Sprint(out["reason"]), own) {
		t.Errorf("everybody can put code there: %v", out)
	}
	sh(t, "chmod 0755 "+own+"; mv "+dir+"/own.conf "+dir+"/zz.conf; systemctl daemon-reload")
	runsWith("read after ours, it wins", "PYTHONPATH="+own)
	if out := checkDeploy(t); out["result"] != "refused" || !strings.Contains(fmt.Sprint(out["reason"]), "zz.conf") {
		t.Errorf("it wins over the packages of a release: %v", out)
	}
	sh(t, "mv "+dir+"/zz.conf "+dir+"/own.conf; systemctl daemon-reload")
	runsWith("first again", odooPath+":"+own)
	// Another Odoo finds the same folder behind a link. That is right while the folder is root's.
	sh(t, "ln -sfn "+own+" /opt/link; mkdir -p /run/systemd/system/odoo-root.service.d; printf '[Service]\\nEnvironment=PYTHONPATH=/opt/link\\n' >/run/systemd/system/odoo-root.service.d/own.conf; systemctl daemon-reload")
	t.Cleanup(func() { sh(t, "rm -rf /run/systemd/system/odoo-root.service.d /opt/link; systemctl daemon-reload") })
	if out := checkDeploy(t); fmt.Sprint(out["shared"]) != "[]" {
		t.Errorf("root's folder: %v", out)
	}
	sh(t, "chown odoo: "+own)
	if out := checkDeploy(t); fmt.Sprint(out["shared"]) != "[service:odoo-root.service]" || !strings.Contains(fmt.Sprint(out["shared_text"]), "loads Python code from "+own) {
		t.Errorf("what is deployed here can write in it: %v", out)
	}
	sh(t, "chown root: "+own)
	remove := func(what string) {
		t.Helper()
		if out, err := command("yes", "job", "remove", "deploy", "--name", "acme"); err != nil || !strings.Contains(out, "counts again") {
			t.Fatal(what, err, out)
		}
		runsWith(what, "PYTHONPATH="+own)
	}
	remove("removed")
	// The administrator sets it only after the command.
	sh(t, "mv "+dir+"/own.conf /opt/own.conf; systemctl daemon-reload; systemctl restart odoo-17; sleep 1")
	if out, err := command("yes", rules()...); err != nil {
		t.Fatal(err, out)
	}
	sh(t, "mv /opt/own.conf "+dir+"/own.conf; systemctl daemon-reload")
	runsWith("ours hides it", odooPath)
	remove("set later, and removed")
}
