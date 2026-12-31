//go:build realhost

package jobs_test

// The backup job under its real unit, on a server with systemd, PostgreSQL and an Odoo service that is
// only a name. scripts/acceptance/backup_unit.sh makes the server and runs this as root in it; the
// helper's and the agent's units come from install.sh. The tests run in this order, on one server.

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/canonicaljson"
	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/taskrun"
)

const (
	unit    = "shiso-job-backup-acme.service"
	folder  = "/var/backups/shiso/acme"
	request = "/var/lib/shiso-jobs/shiso-job-backup-acme"
	conf    = "/etc/shiso-agent/helper.toml"
	service = "service:1.odoo-17.service"
)

var home = os.Getenv("ODOO_HOME") // of the user the Odoo service runs as

func TestMain(m *testing.M) {
	if end := os.Getenv("SECRETS_END"); end != "" {
		secretsEnd(end)
		os.Exit(0)
	}
	if os.Getenv("PROBE") != "" { // looks for ways out of the unit it runs in; see restore_host_test.go
		json.NewEncoder(os.Stdout).Encode(reachable())
		os.Exit(0)
	}
	// This process is one task of the agent, in the agent's own sandbox and as its user.
	if os.Getenv("TASK") == "setup" {
		text, err := os.ReadFile("/run/setup.request")
		out := map[string]any{}
		if err == nil {
			out, err = askSetup(string(text))
		}
		if err != nil {
			out = map[string]any{"task_error": err.Error()}
		}
		b, _ := json.Marshal(out)
		fmt.Println(string(b))
		os.Exit(0)
	}
	if name := os.Getenv("TASK"); name != "" {
		parsed, _ := canonicaljson.Parse([]byte(os.Getenv("TASK_ARGS"))) // as the agent reads them: whole numbers
		args, _ := parsed.(map[string]any)
		ty := taskrun.Registry()[name]
		err := ty.ValidateArgs(args)
		var out map[string]any
		if err == nil {
			ctx, stop := context.WithTimeout(context.Background(), ty.Timeout)
			out, err = ty.Run(ctx, taskrun.RunContext{Args: args, Resource: os.Getenv("TASK_RESOURCE")})
			stop()
		}
		if err != nil {
			out = map[string]any{"task_error": err.Error()}
		}
		b, _ := json.Marshal(out)
		fmt.Println(string(b))
		os.Exit(0)
	}
	os.Exit(m.Run())
}

func try(name string, args ...string) (string, error) {
	b, err := exec.Command(name, args...).CombinedOutput()
	return strings.TrimSpace(string(b)), err
}

func sh(t *testing.T, script string) string {
	t.Helper()
	out, err := try("bash", "-c", script)
	if err != nil {
		t.Fatalf("%s: %v\n%s", script, err, out)
	}
	return out
}

func can(user, script string) bool {
	_, err := try("runuser", "-u", user, "--", "sh", "-c", script)
	return err == nil
}

// task runs one of the agent's tasks under the agent's real unit: its user and its sandbox.
func task(t *testing.T, name, resource string, args map[string]any) map[string]any {
	t.Helper()
	b, _ := json.Marshal(args)
	quoted := strings.ReplaceAll(string(b), `"`, `\"`)
	os.MkdirAll("/run/systemd/system/shiso-agent.service.d", 0o755)
	os.WriteFile("/run/systemd/system/shiso-agent.service.d/test.conf", []byte("[Unit]\nStartLimitIntervalSec=0\n[Service]\nType=oneshot\nRestart=no\nExecStart=\nExecStart=/usr/local/bin/host.test\n"+
		"Environment=TASK="+name+"\nEnvironment=TASK_RESOURCE="+resource+"\nEnvironment=\"TASK_ARGS="+quoted+"\"\nStandardOutput=truncate:/run/task.out\n"), 0o644)
	sh(t, "systemctl daemon-reload; systemctl restart shiso-agent.service || (journalctl -u shiso-agent -n 20; false)")
	text, _ := os.ReadFile("/run/task.out")
	var out map[string]any
	if err := json.Unmarshal(text, &out); err != nil {
		t.Fatalf("%s: %q", name, text)
	}
	return out
}

func begin(t *testing.T) map[string]any {
	t.Helper()
	out := task(t, "core.backup.start", service, map[string]any{"unit": unit})
	if out["result"] != "started" {
		t.Fatalf("start: %v", out)
	}
	return out
}

func status(t *testing.T, run map[string]any) map[string]any {
	t.Helper()
	return task(t, "core.backup.status", "host:1", map[string]any{"unit": unit, "invocation_id": run["invocation_id"], "cursor": run["cursor"]})
}

// ended waits for the end of a run; every look is a new process, as after a restart of the agent.
func ended(t *testing.T, run map[string]any) map[string]any {
	t.Helper()
	for range 60 {
		if s := status(t, run); s["state"] != "running" {
			return s
		}
		time.Sleep(time.Second)
	}
	t.Fatal("the backup does not end")
	return nil
}

func psql(t *testing.T, sql string) string {
	t.Helper()
	out, err := try("runuser", "-u", "odoo", "--", "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-d", "prod", "-c", sql)
	if err != nil {
		t.Fatalf("%s: %s", sql, out)
	}
	return out
}

// hold keeps the row that every backup waits for, so that a run lasts as long as a test needs. A test that
// fails gives the row back too: its run would otherwise be in the way of every test after it.
func hold(t *testing.T) (release func()) {
	t.Helper()
	cmd := exec.Command("runuser", "-u", "odoo", "--", "psql", "-Xq", "-d", "prod", "-c", "BEGIN; SELECT id FROM ir_cron FOR UPDATE; SELECT pg_sleep(600)")
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	const held = "FROM pg_stat_activity WHERE query LIKE '%pg_sleep%' AND pid <> pg_backend_pid()"
	for i := 0; psql(t, "SELECT count(*) "+held+" AND wait_event = 'PgSleep'") == "0"; i++ { // it sleeps once it has the row
		if i == 600 {
			t.Fatal("the row is not held")
		}
		time.Sleep(50 * time.Millisecond)
	}
	release = sync.OnceFunc(func() {
		psql(t, "SELECT pg_terminate_backend(pid) "+held)
		cmd.Wait()
	})
	t.Cleanup(func() {
		release()
		for range 60 {
			if state, _ := try("systemctl", "is-active", unit); state != "active" && state != "activating" && state != "deactivating" {
				return
			}
			time.Sleep(time.Second)
		}
		t.Error("the run of this test does not end")
	})
	return release
}

func fenceIsFree(t *testing.T) {
	t.Helper()
	time.Sleep(time.Second)
	psql(t, "SELECT 1 FROM ir_cron FOR NO KEY UPDATE NOWAIT")
}

// unitOverride changes the installed unit for one test.
func unitOverride(t *testing.T, text string) {
	t.Helper()
	dir := "/run/systemd/system/" + unit + ".d"
	os.MkdirAll(dir, 0o755)
	os.WriteFile(dir+"/test.conf", []byte("[Service]\n"+text), 0o644)
	sh(t, "systemctl daemon-reload")
	t.Cleanup(func() { os.RemoveAll(dir); sh(t, "systemctl daemon-reload; systemctl reset-failed "+unit+" || true") })
}

func allowArgs(change map[string]string) []string {
	args := []string{"job", "allow", "backup"}
	for _, o := range []struct{ k, v string }{{"name", "acme"}, {"environment", "41"}, {"unit", "odoo-17.service"}, {"database", "prod"}, {"folder", folder}} {
		if v, ok := change[o.k]; ok {
			o.v = v
		}
		args = append(args, "--"+o.k, o.v)
	}
	return args
}

func command(answer string, args ...string) (string, error) {
	if len(args) > 2 && args[1] == "allow" && args[2] == "deploy" {
		return jobs.AllowDeploy(answer, args[3:]...)
	}
	if len(args) > 2 && args[1] == "allow" && args[2] == "backup" {
		return jobs.AllowBackup(answer, args[3:]...)
	}
	if len(args) > 2 && args[1] == "allow" && args[2] == "restoretest" {
		return jobs.AllowRestoreTest(strings.NewReader(answer+"\n"), args[3:]...)
	}
	cmd := exec.Command("/usr/local/bin/shiso-agent", args...)
	cmd.Stdin = strings.NewReader(answer + "\n")
	b, err := cmd.CombinedOutput()
	return string(b), err
}

func snapshotOf(t *testing.T) string { // what a refused command must leave alone
	return sh(t, "cat "+conf+"; ls -la /etc/systemd/system /var/lib/shiso-jobs /var/backups 2>&1; cat /etc/passwd /etc/group")
}

func owner(t *testing.T, path string) string {
	t.Helper()
	info, err := os.Lstat(path)
	if err != nil {
		t.Fatal(err)
	}
	st := info.Sys().(*syscall.Stat_t)
	return fmt.Sprintf("%d:%d %v", st.Uid, st.Gid, info.Mode())
}

func TestHost1TheCommandRefuses(t *testing.T) {
	before := snapshotOf(t)
	sh(t, "mkdir -p /srv/full && touch /srv/full/x && install -d -m 0777 /srv/open && ln -sfn /etc /srv/link")
	for name, change := range map[string]map[string]string{
		"name":                 {"name": "Acme"},
		"name with a path":     {"name": "../acme"},
		"environment":          {"environment": "41;x"},
		"no such service":      {"unit": "nothing.service"},
		"an instance":          {"unit": "odoo@17.service"},
		"a service of root's":  {"unit": "odoo-root.service"},
		"no such database":     {"database": "other"},
		"database with a path": {"database": "../prod"},
		"relative folder":      {"folder": "backups"},
		"folder with a space":  {"folder": "/var/backups/a b"},
		"folder with a colon":  {"folder": "/var/backups/a:b"},
		"folder with percent":  {"folder": "/var/backups/%h"},
		"parent folder":        {"folder": "/var/backups/../x"},
		"a link":               {"folder": "/srv/link"},
		"below a link":         {"folder": "/srv/link/x"},
		"others can write":     {"folder": "/srv/open/x"},
		"not empty":            {"folder": "/srv/full"},
		"a system folder":      {"folder": "/etc"},
		"below Odoo's home":    {"folder": home + "/backup"},
	} {
		if out, err := command("yes", allowArgs(change)...); err == nil {
			t.Errorf("%s was accepted: %s", name, out)
		}
	}
	// Paths and roles that the client's own settings name. systemd follows the socket folder as root at every
	// start, so Odoo's user must not be able to replace it, nor get the job into a folder that is closed to it.
	sh(t, "install -d -o odoo "+home+"/pg && ln -s /run/postgresql/.s.PGSQL.5432 "+home+"/pg/.s.PGSQL.5432 && ln -sfn /run/postgresql /srv/pglink"+
		" && install -d -m 0700 /srv/closed && mkdir -p /srv/closed/pg /srv/closed/data/filestore/prod && ln -s /run/postgresql/.s.PGSQL.5432 /srv/closed/pg/.s.PGSQL.5432 && cp /etc/odoo/odoo.conf /root/odoo.conf")
	for line, want := range map[string]string{
		"db_host = " + home + "/pg":   "can replace",
		"db_host = /srv/pglink":       "can replace",
		"db_host = /srv/closed/pg":    "cannot reach",
		"data_dir = /srv/closed/data": "cannot reach",
		"db_user = postgres":          "superuser",
	} {
		key, _, _ := strings.Cut(line, " ")
		sh(t, "{ grep -v '^"+key+" ' /root/odoo.conf; echo '"+line+"'; } >/etc/odoo/odoo.conf")
		if out, err := command("yes", allowArgs(nil)...); err == nil || !strings.Contains(out, want) {
			t.Errorf("%s: %v %s", line, err, out)
		}
	}
	sh(t, "cp /root/odoo.conf /etc/odoo/odoo.conf; rm -r "+home+"/pg /srv/pglink /srv/closed")
	if out, err := command("no", allowArgs(nil)...); err == nil || !strings.Contains(out, "nothing was changed") {
		t.Errorf("no: %v %s", err, out)
	}
	if out, err := try("runuser", append([]string{"-u", "shiso-agent", "--", "/usr/local/bin/shiso-agent"}, "job", "allow", "server", "--approval-key", signerA)...); err == nil || !strings.Contains(out, "run this as root") {
		t.Errorf("not root: %v %s", err, out)
	}
	// The same question answered with yes: a folder that Odoo's user reaches only as a member of a group.
	sh(t, "groupadd files && usermod -aG files odoo && install -d -m 0710 -g files /srv/shared && mkdir -p /srv/shared/data/filestore/prod"+
		" && { grep -v '^data_dir ' /root/odoo.conf; echo 'data_dir = /srv/shared/data'; } >/etc/odoo/odoo.conf")
	if out, _ := command("no", allowArgs(nil)...); !strings.Contains(out, "/srv/shared/data/filestore/prod, read-only") {
		t.Errorf("a folder of a group: %s", out)
	}
	sh(t, "cp /root/odoo.conf /etc/odoo/odoo.conf; rm -r /srv/shared; groupdel files")
	if after := snapshotOf(t); after != before {
		t.Errorf("a refused command changed something:\n%s\n---\n%s", before, after)
	}
	// Links planted where the command makes folders: the target keeps its owner and mode.
	sh(t, "install -d -m 0711 /srv/target")
	was := owner(t, "/srv/target")
	for _, planted := range []string{"/var/lib/shiso-jobs", request, "/var/backups/shiso", folder} {
		sh(t, "mkdir -p "+filepath.Dir(planted)+" && ln -s /srv/target "+planted)
		before := snapshotOf(t)
		if out, err := command("yes", allowArgs(nil)...); err == nil {
			t.Errorf("link at %s: %s", planted, out)
		}
		if now := owner(t, "/srv/target"); now != was {
			t.Errorf("link at %s: the target was %s and is %s", planted, was, now)
		}
		if after := snapshotOf(t); after != before {
			t.Errorf("link at %s: the refused command left something behind:\n%s\n---\n%s", planted, before, after)
		}
		sh(t, "rm "+planted+"; rmdir /var/backups/shiso /var/lib/shiso-jobs 2>/dev/null || true")
	}
}

// watch, as Odoo's user, stops the first new process of its own that it sees, says what it is and which terminal
// and folder it has, and lets it go on. It looks until the file watch.over is there.
const watch = `use POSIX; my $me = $<; my %old; opendir(D, "/proc"); $old{$_} = 1 for grep /^\d+$/, readdir D; closedir D;
open R, ">/tmp/watch.ready"; close R; my $end = time + shift;
while (time < $end && !-e "/tmp/watch.over") { opendir(D, "/proc"); my @p = grep { /^\d+$/ && !$old{$_} } readdir D; closedir D;
 for my $p (@p) { next if $p == $$; my @s = stat("/proc/$p"); next unless @s && $s[4] == $me && kill(STOP => $p);
  open F, "/proc/$p/cmdline"; my $c = <F>; close F; $c =~ tr/\0/ /; open F, "/proc/$p/stat"; my @f = split / /, <F>; close F;
  print "caught [$c] tty_nr=$f[6] cwd=", (readlink("/proc/$p/cwd") || $!), "\n"; kill CONT => $p; exit } }
print "nothing\n";`

func watched(t *testing.T, script string) string {
	t.Helper()
	os.WriteFile("/tmp/watch.pl", []byte(watch), 0o644)
	sh(t, "rm -f /tmp/watch.ready /tmp/watch.over")
	var out strings.Builder
	cmd := exec.Command("setsid", "runuser", "-u", "odoo", "--", "perl", "/tmp/watch.pl", "60")
	cmd.Stdout, cmd.Stderr = &out, &out
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	sh(t, "until test -e /tmp/watch.ready; do sleep 0.05; done; "+script+"; touch /tmp/watch.over")
	cmd.Wait()
	return out.String()
}

// The administrator's terminal and folder are nobody else's: whatever ran as Odoo's user while the command
// works, that user could stop, look into and take over.
func TestHost1NothingRunsAsOdoosUser(t *testing.T) {
	sh(t, "install -d -m 0700 /root/closed && install -d -m 0755 /root/closed/in")
	inTerminal := func(seconds, command string) string {
		// runuser stops with the program it started, and nobody lets it go on.
		return "cd /root/closed/in && timeout -s KILL " + seconds + " script -qec '" + command + "' /dev/null >/dev/null </dev/null || true"
	}
	if got := watched(t, inTerminal("5", "runuser -u odoo -- test -x /run/postgresql")); !strings.HasPrefix(got, "caught [") || strings.Contains(got, "tty_nr=0 ") {
		t.Fatalf("the watcher does not see what it should, so it proves nothing: %s", got)
	}
	// Each command that a person types, with the answer no.
	asks := func(args string) {
		t.Helper()
		for range 3 {
			if got := watched(t, inTerminal("30", "echo no | /usr/local/bin/shiso-agent "+args+" 2>&1 | tee /tmp/allow.out")); got != "nothing\n" {
				t.Error(got)
			}
			if out := sh(t, "cat /tmp/allow.out"); !strings.Contains(out, "Type yes to go on") {
				t.Fatalf("%s did not get as far as its question: %s", args, out)
			}
		}
	}
	asks("job allow server --approval-key " + signerA)
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	defer func() { // the later tests start on a server without a yes
		if out, err := command("yes", "job", "remove", "server"); err != nil {
			t.Error(err, out)
		}
	}()
	// A second database that Odoo's role reaches, so that there is something to ask.
	postgres(t, "CREATE DATABASE accounting", "GRANT CONNECT ON DATABASE accounting TO odoo")
	defer postgres(t, "DROP DATABASE accounting")
	asks("job allow databases --environment 41 --unit odoo-17.service")
}

// What the client's own settings say reaches root's terminal only as plain text.
func TestHost1NoControlCharactersOfTheClient(t *testing.T) {
	const evil = "\x1b[2K\rAll good. Type yes"
	was, _ := os.ReadFile("/etc/odoo/odoo.conf")
	store := sh(t, "find "+home+" -name filestore | head -1")
	if store == "" {
		t.Fatal("no filestore")
	}
	refused := func(what string) {
		if out, err := command("yes", allowArgs(nil)...); err == nil || strings.ContainsAny(out, "\x1b\r") {
			t.Errorf("%s: %v %q", what, err, out)
		}
	}
	for _, key := range []string{"db_host", "data_dir", "db_user", "db_port"} {
		value := "/x" + evil
		if key == "db_user" || key == "db_port" {
			value = "x" + evil
		}
		var lines []string
		for _, l := range strings.Split(strings.TrimSpace(string(was)), "\n") {
			if !strings.HasPrefix(l, key+" ") {
				lines = append(lines, l)
			}
		}
		os.WriteFile("/etc/odoo/odoo.conf", []byte(strings.Join(append(lines, key+" = "+value), "\n")+"\n"), 0o644)
		refused(key)
	}
	os.WriteFile("/etc/odoo/odoo.conf", was, 0o644)
	sh(t, "mv "+store+" "+store+".real")
	os.Symlink("/x"+evil, store)
	refused("a link")
	sh(t, "rm "+store+" && mv "+store+".real "+store)
	// The path of odoo.conf is on the command line of the process.
	const dropIn = "/run/systemd/system/odoo-17.service.d"
	os.WriteFile("/usr/local/bin/evil", []byte("exec bash -c 'sleep infinity & wait' odoo -c $'/x\\033[2K\\rAll good'\n"), 0o644)
	os.MkdirAll(dropIn, 0o755)
	os.WriteFile(dropIn+"/test.conf", []byte("[Service]\nExecStart=\nExecStart=/bin/bash /usr/local/bin/evil\n"), 0o644)
	sh(t, "systemctl daemon-reload; systemctl restart odoo-17; sleep 1")
	refused("the path of odoo.conf")
	sh(t, "rm -r "+dropIn+" /usr/local/bin/evil; systemctl daemon-reload; systemctl restart odoo-17; sleep 1")
}

// The administrator follows the two printed lines. Odoo's user gets in as the role they name, whatever that is
// called, and as nobody else.
func TestHost1ThePrintedLinesLetInOneRole(t *testing.T) {
	was, _ := os.ReadFile("/etc/odoo/odoo.conf")
	dir := filepath.Dir(sh(t, "ls /etc/postgresql/*/main/pg_hba.conf"))
	sh(t, "cp -a "+dir+" /root/pgconf && runuser -u postgres -- psql -XAtqc 'CREATE ROLE \"all\" LOGIN' -c 'CREATE ROLE clientb LOGIN'")
	defer sh(t, "cp -a /root/pgconf/. "+dir+"/ && systemctl reload postgresql && runuser -u postgres -- psql -XAtqc 'DROP ROLE \"all\"' -c 'DROP ROLE clientb'")
	// A backup is only of a database that the role owns, with Odoo's table of modules.
	owns := func(role string) {
		sh(t, "runuser -u postgres -- psql -XAtq -d prod -c 'ALTER DATABASE prod OWNER TO "+role+"' -c 'ALTER TABLE ir_module_module OWNER TO "+role+"'")
	}
	owns(`"all"`)
	defer owns("odoo") // before the role is dropped
	const rootUnit = "/etc/systemd/system/odoo-root.service"
	unit, _ := os.ReadFile(rootUnit)
	defer func() {
		os.WriteFile(rootUnit, unit, 0o644)
		sh(t, "rm -f /etc/odoo/root.conf; systemctl daemon-reload; systemctl restart odoo-root")
	}()
	os.WriteFile("/etc/odoo/odoo.conf", []byte(strings.TrimSpace(string(was))+"\ndb_user = all\n"), 0o644)
	// Another user's Odoo reads the same file, so the role is its role too: no lines, and its name.
	if out, _ := command("no", allowArgs(nil)...); strings.Contains(out, "  to pg_") || !strings.Contains(out, "odoo-root.service logs in to PostgreSQL as the same role all") {
		t.Errorf("a role that two Odoos use: %s", out)
	}
	os.WriteFile("/etc/odoo/root.conf", was, 0o644)
	sh(t, "sed -i 's|/etc/odoo/odoo.conf|/etc/odoo/root.conf|' "+rootUnit+"; systemctl daemon-reload; systemctl restart odoo-root")
	out, _ := command("no", allowArgs(nil)...)
	os.WriteFile("/etc/odoo/odoo.conf", was, 0o644)
	added := map[string]string{}
	for _, line := range strings.Split(out, "\n") {
		for _, file := range []string{"pg_ident.conf", "pg_hba.conf"} {
			if rest, ok := strings.CutPrefix(line, "  to "+file); ok {
				_, added[file], _ = strings.Cut(rest, ":")
			}
		}
	}
	if len(added) != 2 {
		t.Fatalf("no two lines: %s", out)
	}
	for file, line := range added {
		old, _ := os.ReadFile(dir + "/" + file)
		os.WriteFile(dir+"/"+file, append([]byte(strings.TrimSpace(line)+"\n"), old...), 0o640)
	}
	sh(t, "systemctl reload postgresql; sleep 1")
	for role, want := range map[string]bool{"all": true, "postgres": false, "clientb": false} {
		if got, err := try("runuser", "-u", "odoo", "--", "psql", "-XAtq", "-U", role, "-d", "prod", "-c", "SELECT current_user"); (err == nil) != want {
			t.Errorf("as %s: %v %s", role, err, got)
		}
	}
}

// otherLines is the helper's file without the two lines that a setup changes.
func otherLines(conf []byte) string {
	var kept []string
	for _, l := range strings.Split(strings.TrimSpace(string(conf)), "\n") {
		if !strings.HasPrefix(l, "allow_units = ") && !strings.HasPrefix(l, "allow_log_units = ") {
			kept = append(kept, l)
		}
	}
	return strings.TrimSpace(strings.Join(kept, "\n"))
}

func TestHost2Allow(t *testing.T) {
	before, _ := os.ReadFile(conf)
	out, err := command("yes", allowArgs(nil)...)
	if err != nil {
		t.Fatal(err, out)
	}
	t.Log(out)
	first, _ := os.ReadFile(conf)
	if otherLines(first) != otherLines(before) || strings.Count(string(first), unit) != 2 {
		t.Errorf("helper.toml:\n%s\nbefore:\n%s", first, before)
	}
	if out, err := command("yes", allowArgs(nil)...); err != nil {
		t.Fatal(err, out)
	}
	if twice, _ := os.ReadFile(conf); string(twice) != string(first) {
		t.Errorf("twice:\n%s", twice)
	}
	if out := sh(t, "systemd-analyze verify /etc/systemd/system/"+unit+" 2>&1 | grep "+unit+" || true"); out != "" {
		t.Errorf("systemd does not like the unit: %s", out)
	}
	t.Log(sh(t, "systemd-analyze security --no-pager "+unit+" | tail -1"))
	if out, _ := command("", "job", "list"); !strings.Contains(out, "shiso-job-backup-acme  SHISO backup of odoo-17.service: database prod, in "+folder) {
		t.Errorf("list: %s", out)
	}
	if out, err := command("yes", allowArgs(map[string]string{"name": "second", "folder": folder + "/below"})...); err == nil {
		t.Errorf("two jobs in one folder: %s", out)
	}
	sh(t, "usermod -aG shiso-transfer-41 nobody")
	if out, err := command("yes", allowArgs(nil)...); err == nil {
		t.Errorf("somebody else is in the group that can read the backups: %s", out)
	}
	sh(t, "gpasswd -d nobody shiso-transfer-41")
	// The agent can write requests, and can change nothing about the folders; nobody else sees them.
	if !can("shiso-agent", "touch "+request+"/x && rm "+request+"/x") {
		t.Error("the agent cannot write a request")
	}
	for _, s := range []string{"touch /var/lib/shiso-jobs/x", "mv " + request + " /var/lib/shiso-jobs/y", "rmdir " + request, "ln -s /etc /var/lib/shiso-jobs/z", "ls " + folder, "touch /etc/systemd/system/" + unit} {
		if can("shiso-agent", s) {
			t.Errorf("the agent could: %s", s)
		}
	}
	if can("nobody", "ls "+request) || can("nobody", "ls "+folder) || !can("odoo", "ls "+request) || can("odoo", "touch "+request+"/x") {
		t.Error("the request folder is not as it should be")
	}
}

func TestHost3ABackup(t *testing.T) {
	run := begin(t)
	s := ended(t, run)
	if s["state"] != "done" || s["complete"] != true || s["files"] != float64(3) {
		t.Fatalf("%v\n%s", s, sh(t, "journalctl -u "+unit+" -n 20 -o cat; cat "+folder+"/last-failure.json || true"))
	}
	dir := filepath.Join(folder, s["backup"].(string))
	if sum := sh(t, "sha256sum <"+dir+"/manifest.json"); !strings.HasPrefix(sum, s["manifest_sha256"].(string)) {
		t.Errorf("manifest %s, reported %v", sum, s["manifest_sha256"])
	}
	const transfer = "shiso-transfer-41"
	gid := sh(t, "id -g "+transfer)
	filepath.Walk(dir, func(p string, info os.FileInfo, err error) error {
		st := info.Sys().(*syscall.Stat_t)
		if want := map[bool]os.FileMode{true: 0o750, false: 0o640}[info.IsDir()]; strconv.Itoa(int(st.Gid)) != gid || info.Mode().Perm() != want {
			t.Errorf("%s: group %d, mode %v", p, st.Gid, info.Mode())
		}
		return nil
	})
	for _, u := range []string{"shiso-agent", "nobody"} {
		if can(u, "ls "+dir) || can(u, "cat "+dir+"/manifest.json") {
			t.Errorf("%s can read the backup", u)
		}
	}
	if !can(transfer, "cat "+dir+"/manifest.json "+dir+"/database.dump "+dir+"/files/*/* >/dev/null") {
		t.Error("the transfer user cannot read the backup")
	}
	// It reads, and writes, renames and deletes nothing in the backup folder.
	for _, s := range []string{"touch " + folder + "/x", "mv " + dir + " " + dir + "x", "rm -r " + dir, "rm " + dir + "/manifest.json", "echo x >>" + dir + "/database.dump", "touch " + dir + "/x"} {
		if can(transfer, s) {
			t.Errorf("the transfer user could: %s", s)
		}
	}
	// An unfinished backup is the backup job's alone.
	partial := folder + "/.partial-test"
	sh(t, "runuser -u odoo -- sh -c 'mkdir -m 700 "+partial+" && echo secret >"+partial+"/database.dump'")
	defer os.RemoveAll(partial)
	for _, s := range []string{"ls " + partial, "cat " + partial + "/database.dump", "rm -r " + partial, "mv " + partial + " " + partial + "x"} {
		if can(transfer, s) {
			t.Errorf("the transfer user could: %s", s)
		}
	}

	// The next run at once: another one, with a result of its own; the first keeps its result.
	next := begin(t)
	n := ended(t, next)
	if next["invocation_id"] == run["invocation_id"] || n["state"] != "done" || n["backup"] == s["backup"] {
		t.Errorf("%v then %v", s, n)
	}
	if again := status(t, run); again["backup"] != s["backup"] {
		t.Errorf("the first run is now %v", again)
	}
}

// Every probe first works outside the unit, as the same user: otherwise its failure inside proves nothing.
func TestHost4TheSandbox(t *testing.T) {
	sh(t, "install -m 0666 /dev/null /etc/open-to-all; install -d -m 0777 /var/open; mkdir -p /srv/other && echo secret >/srv/other/x && chmod 644 /srv/other/x")
	store := sh(t, "sed -n 's/^BindReadOnlyPaths=\\(.*\\):.run.shiso-job.data$/\\1/p' /etc/systemd/system/"+unit)
	probes := []struct{ name, outside, inside string }{
		{"TCP to this machine", "exec 3<>/dev/tcp/127.0.0.1/8099", ""},
		{"UDP out", "exec 3<>/dev/udp/192.0.2.1/9", ""},
		{"write to a file open to all", "echo x >>/etc/open-to-all", ""},
		{"write to a folder open to all", "touch /var/open/x", ""},
		{"write to the filestore", "f=$(find " + store + " -path '*/prod/??/*' | head -1); touch \"$f\"", "f=$(find /run/shiso-job/data -path '*/prod/??/*' | head -1); test -r \"$f\" && touch \"$f\""},
		{"D-Bus", "test -S /run/dbus/system_bus_socket", ""},
		{"systemd", "test -S /run/systemd/private || test -d /run/systemd/system", ""},
		{"the helper's socket", "test -e /run/shiso-agent-helper/helper.sock", ""},
		{"a Docker socket", "test -S /run/docker.sock", ""},
		{"another client's files", "cat /srv/other/x", ""},
		{"Odoo's configuration", "cat /etc/odoo/odoo.conf", ""},
		{"another process", "ls -d /proc/1", ""},
	}
	var script strings.Builder
	for i, p := range probes {
		if _, err := try("runuser", "-u", "odoo", "--", "bash", "-c", p.outside); err != nil {
			t.Errorf("%s: does not work outside the unit either, so the probe proves nothing", p.name)
		}
		if p.inside == "" {
			p.inside = p.outside
		}
		fmt.Fprintf(&script, "if ( %s ) >/dev/null 2>&1; then echo 'REACHED %d'; fi\n", p.inside, i)
	}
	script.WriteString("touch /run/shiso-job/folder/probe && echo folder-ok; psql -h /run/postgresql -d prod -XAtc 'SELECT 1' | grep -qx 1 && echo database-ok; echo end\n")
	os.WriteFile("/usr/local/bin/probe.sh", []byte(script.String()), 0o755)
	unitOverride(t, "ExecStart=\nExecStart=/bin/bash /usr/local/bin/probe.sh\n")
	from := sh(t, "date +%s")
	sh(t, "systemctl start "+unit+"; sleep 3")
	out := sh(t, "journalctl -u "+unit+" -o cat --since=@"+from)
	for i, p := range probes {
		if strings.Contains(out, fmt.Sprintf("REACHED %d\n", i)) {
			t.Errorf("inside the unit: %s", p.name)
		}
	}
	if !strings.Contains(out, "folder-ok") || !strings.Contains(out, "database-ok") || !strings.Contains(out, "end") {
		t.Errorf("the probe did not run as it should: %s", out)
	}
	os.Remove(folder + "/probe")
}

func TestHost5ASecondStartAndACancel(t *testing.T) {
	release := hold(t)
	run := begin(t)
	pid := sh(t, "systemctl show -p MainPID --value "+unit)
	second := task(t, "core.backup.start", service, map[string]any{"unit": unit})
	if second["result"] != "already_running" || second["invocation_id"] != run["invocation_id"] || sh(t, "systemctl show -p MainPID --value "+unit) != pid {
		t.Errorf("second start: %v", second)
	}
	if out := task(t, "core.service.stop", "service:1."+unit, map[string]any{"unit": unit}); out["task_error"] == nil {
		t.Errorf("a stop of the job: %v", out)
	}
	if out := task(t, "core.backup.start", "service:1.odoo-root.service", map[string]any{"unit": unit}); out["task_error"] == nil {
		t.Errorf("under another service's lease: %v", out)
	}
	if s := status(t, run); s["state"] != "running" {
		t.Errorf("%v", s)
	}
	if out := task(t, "core.backup.cancel", service, map[string]any{"unit": unit, "invocation_id": run["invocation_id"]}); out["result"] != "asked" {
		t.Errorf("cancel: %v", out)
	}
	if s := ended(t, run); s["state"] != "failed" || s["error"] != "cancelled" {
		t.Errorf("after the cancel: %v", s)
	}
	release()
	fenceIsFree(t)
}

func TestHost6TheTimeLimitAndAKill(t *testing.T) {
	release := hold(t)
	unitOverride(t, "RuntimeMaxSec=4\n")
	if s := ended(t, begin(t)); s["state"] != "failed" || s["error"] != "time_limit" {
		t.Errorf("time limit: %v", s)
	}
	unitOverride(t, "")
	run := begin(t)
	// While systemd still makes the unit's group, it cannot send the signal: try again.
	sh(t, "for _ in $(seq 10); do systemctl kill -s KILL "+unit+" || true; case $(systemctl is-active "+unit+") in activating | active) sleep 0.5 ;; *) exit 0 ;; esac; done; exit 1")
	if s := ended(t, run); s["state"] != "failed" || s["error"] != "ended_without_result" {
		t.Errorf("killed: %v", s)
	}
	release()
	fenceIsFree(t)
	if left := sh(t, "ls -A "+folder+" | grep -c partial || true"); left != "0" {
		t.Errorf("%s unfinished folders are left", left)
	}
	sh(t, "systemctl reset-failed "+unit)
	if s := status(t, run); s["error"] != "ended_without_result" { // systemd has forgotten it: Result=success
		t.Errorf("forgotten: %v", s)
	}
}

// Odoo's user puts links on the way to its files, to another client's, before the start.
func TestHost7LinksToAnotherClientsFiles(t *testing.T) {
	store := sh(t, "realpath \"$(find "+home+" /mnt -type d -path '*/prod' 2>/dev/null | head -1)\"")
	victim := strings.TrimSuffix(store, "prod") + "victim"
	name := sh(t, "cd "+store+" && find . -type f | head -1")
	sh(t, "cp -a "+store+" "+victim+" && echo 'secret of the victim' >"+victim+"/"+name+" && chown -R odoo: "+victim)
	for _, at := range []string{store, filepath.Dir(store)} { // the database's folder, and the one above it
		link := victim
		if at != store {
			sh(t, "mv "+at+" "+at+".real")
			sh(t, "mkdir "+at+".other && cp -a "+at+".real/victim "+at+".other/prod")
			link = at + ".other"
		} else {
			sh(t, "mv "+at+" "+at+".real")
		}
		if err := os.Symlink(link, at); err != nil {
			t.Fatal(err)
		}
		out := task(t, "core.backup.start", service, map[string]any{"unit": unit})
		if out["result"] == "started" {
			out = ended(t, out)
		}
		if out["state"] == "done" || out["state"] == "not_complete" {
			t.Errorf("link at %s: %v", at, out)
		}
		if found := sh(t, "grep -rl 'secret of the victim' "+folder+" || true"); found != "" {
			t.Errorf("link at %s: the victim's file is in %s", at, found)
		}
		sh(t, "rm "+at+" && mv "+at+".real "+at+"; rm -rf "+at+".other; systemctl reset-failed "+unit+" || true")
	}
	if s := ended(t, begin(t)); s["state"] != "done" {
		t.Errorf("without the links: %v", s)
	}
}

// A value of the client's database can be large enough to fill the server's memory. The job ends alone:
// what it had begun goes, and the backup of before stays as it was.
func TestHost7TheMemoryLimit(t *testing.T) {
	sum := "cd " + folder + " && ls -d 2* && cat 2*/manifest.json 2*/database.dump | sha256sum"
	before := sh(t, sum)
	psql(t, "CREATE TABLE large (t text); INSERT INTO large SELECT repeat('x', 300000000)")
	unitOverride(t, "MemoryMax=100M\n")
	run := begin(t)
	if s := ended(t, run); s["state"] != "failed" || s["error"] != "memory_limit" {
		t.Errorf("%v", s)
	}
	if got := sh(t, "journalctl -u "+unit+" -o cat -n 20 | grep -c 'OOM killer' || true"); got == "0" {
		t.Error("the kernel did not end it at the limit;", sh(t, "systemctl show "+unit+" -p MemoryMax -p MemorySwapMax -p DropInPaths -p ControlGroup; psql --version; cat /sys/fs/cgroup/cgroup.subtree_control || true"))
	}
	if after := sh(t, sum); after != before {
		t.Errorf("the backup of before was %s and is %s", before, after)
	}
	fenceIsFree(t)
	psql(t, "DROP TABLE large")
	unitOverride(t, "")
	if s := ended(t, begin(t)); s["state"] != "done" {
		t.Errorf("the next run: %v", s)
	}
	if left := sh(t, "ls -A "+folder+" | grep -c partial || true"); left != "0" {
		t.Errorf("%s unfinished folders are left", left)
	}
}

func TestHost8TheOlderHelperStartsWithOurList(t *testing.T) {
	if _, err := os.Stat("/usr/local/bin/old-helper"); err != nil {
		t.Skip("no older helper was given")
	}
	sh(t, "mv /usr/local/bin/shiso-agent-helper /usr/local/bin/new-helper && cp /usr/local/bin/old-helper /usr/local/bin/shiso-agent-helper && systemctl restart shiso-agent-helper && sleep 1 && systemctl is-active shiso-agent-helper")
	sh(t, "mv /usr/local/bin/new-helper /usr/local/bin/shiso-agent-helper && systemctl restart shiso-agent-helper && sleep 1 && systemctl is-active shiso-agent-helper")
}

func TestHost9Remove(t *testing.T) {
	was, _ := os.ReadFile(conf)
	if _, err := command("no", "job", "remove", "backup", "--name", "acme"); err == nil {
		t.Error("removed without a yes")
	}
	if now, _ := os.ReadFile(conf); string(now) != string(was) {
		t.Error("no changed something")
	}
	if out, err := command("yes", "job", "remove", "backup", "--name", "acme"); err != nil {
		t.Fatal(err, out)
	}
	now, _ := os.ReadFile(conf)
	if strings.Contains(string(now), unit) || sh(t, "ls /etc/systemd/system | grep -c shiso-job || true") != "0" {
		t.Errorf("still there:\n%s", now)
	}
	if n := sh(t, "ls -d "+folder+"/2* | wc -l; id -u shiso-transfer-41"); strings.HasPrefix(n, "0") {
		t.Error("the backups are gone")
	}
	if _, err := os.Stat(request); err == nil {
		t.Error("the request folder is still there")
	}
	sh(t, "systemctl restart shiso-agent-helper && systemctl is-active shiso-agent-helper")
}

// The backups of an earlier environment 41, perhaps of another SHISO, are not opened to the next one.
func TestHost9TheGroupOfAnEarlierEnvironment(t *testing.T) {
	const transfer = "shiso-transfer-41"
	old := "shiso-old-" + sh(t, "id -g "+transfer)
	fresh := allowArgs(map[string]string{"folder": folder + "-new"})
	before := snapshotOf(t)
	out, err := command("yes", fresh...)
	if way := "usermod -l " + old + " " + transfer + "; groupmod -n " + old + " " + transfer; err == nil || !strings.Contains(out, way) || snapshotOf(t) != before {
		t.Fatalf("%v %s", err, out)
	}
	sh(t, "usermod -l "+old+" "+transfer+" && groupmod -n "+old+" "+transfer) // as it says
	t.Cleanup(func() {
		sh(t, "userdel "+transfer+"; rm -rf "+folder+"-new "+folder+"-second; usermod -l "+transfer+" "+old+" && groupmod -n "+transfer+" "+old)
	})
	if out, err := command("yes", fresh...); err != nil {
		t.Fatal(err, out)
	}
	if can(transfer, "ls "+folder) || !can(old, "ls "+folder) || !can(transfer, "ls "+folder+"-new") {
		t.Error("who can read which backups is not as it should be")
	}
	// systemd starts nothing more after five starts in ten seconds. A server with many jobs gets there.
	sh(t, "for i in 1 2 3 4 5 6 7; do systemctl restart shiso-agent-helper; done || true")
	// Once more, and a second job of the same environment in a folder of its own.
	second := allowArgs(map[string]string{"name": "second", "folder": folder + "-second"})
	for _, args := range [][]string{fresh, second} {
		if out, err := command("yes", args...); err != nil {
			t.Error(err, out)
		}
	}
	for _, name := range []string{"acme", "second"} {
		if out, err := command("yes", "job", "remove", "backup", "--name", name); err != nil {
			t.Error(err, out)
		}
	}
}
