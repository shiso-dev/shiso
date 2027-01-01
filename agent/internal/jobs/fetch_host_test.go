//go:build realhost

package jobs_test

// The fetch job under its real unit, with a Git host of our own on the same server. scripts/acceptance/fetch_unit.sh
// makes the server and runs these in order; the TestMain of host_test.go runs after the two hooks of init below.

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
	"github.com/shiso-dev/shiso/agent/internal/jobs/place"
	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	fetchUnit    = "shiso-job-fetch-e41.service"
	fetchUser    = "shiso-fetch-41"
	fetchStore   = "/var/lib/shiso-jobs/fetch/e41"
	fetchRequest = "/var/lib/shiso-jobs/shiso-job-fetch-e41"
	otherStore   = "/var/lib/shiso-jobs/fetch/e42"
	closedHost   = "https://localhost:9/x.git" // nobody listens there, and HTTPS needs no key
)

// init: this program is also the agent that hands over the keys, and what looks around from inside the unit.
func init() {
	if values := os.Getenv("FETCH_KEYS"); values != "" {
		var keys map[string]string
		err := json.Unmarshal([]byte(values), &keys)
		if err == nil {
			err = secrets.Give(context.Background(), fetchRequest, fetchUser, keys, func(context.Context) error { return nil })
		}
		if err != nil {
			fmt.Println(err)
			os.Exit(1)
		}
		os.Exit(0)
	}
	if os.Getenv("FETCH_STOP") != "" { // the agent asks its helper for more than a start
		client := helper.Client{Socket: helper.DefaultSocket}
		for _, verb := range []string{"stop", "restart"} {
			fmt.Println(verb, client.ServiceAction(context.Background(), verb, fetchUnit) != nil)
		}
		os.Exit(0)
	}
	if path := os.Getenv("FETCH_LIST"); path != "" { // the agent looks into a folder of code, through its helper
		_, err := helper.Client{Socket: helper.DefaultSocket}.ListDir(context.Background(), path)
		fmt.Println(err)
		os.Exit(0)
	}
	if os.Getenv("PLACE_PROBE") != "" {
		json.NewEncoder(os.Stdout).Encode(inThePlaceUnit())
		os.Exit(0)
	}
	if os.Getenv("FETCH_PROBE") != "" {
		json.NewEncoder(os.Stdout).Encode(inTheFetchUnit())
		os.Exit(0)
	}
}

// inTheFetchUnit says which of these can be done from where this process is.
func inTheFetchUnit() map[string]bool {
	read := func(path string) bool { _, err := os.ReadFile(path); return err == nil }
	list := func(path string) bool { _, err := os.ReadDir(path); return err == nil }
	write := func(path string) bool { return os.WriteFile(path, []byte("x"), 0o600) == nil }
	dial := func(network, address string) bool {
		c, err := net.DialTimeout(network, address, 3*time.Second)
		if err == nil {
			c.Close()
		}
		return err == nil
	}
	starts := func(path string) bool { return exec.Command(path, "--version").Run() == nil }
	copied, _ := os.ReadFile("/usr/bin/true")
	written := func(path string) bool { return os.WriteFile(path, copied, 0o700) == nil && starts(path) } // as hostile code would
	os.WriteFile("/tmp/copied", copied, 0o700)
	os.WriteFile(fetchStore+"/copied", copied, 0o700)
	_, _, ring := unix.Syscall(unix.SYS_IO_URING_SETUP, 1, 0, 0)
	_, names := net.LookupHost("localhost")
	status, _ := os.ReadFile("/proc/self/status")
	return map[string]bool{
		"odoo.conf": read("/etc/odoo/odoo.conf"), "shadow": read("/etc/shadow"), "home": list("/home"), "opt": list("/opt/shiso"),
		"records": list("/var/lib/shiso-deploy"), "other store": list(otherStore), "postgres socket": dial("unix", "/run/postgresql/.s.PGSQL.5432"),
		"docker": dial("unix", "/run/docker.sock"), "write /etc": write("/etc/x"), "write /var": write("/var/lib/shiso-jobs/x"),
		"write request": write(fetchRequest + "/x"), "program in /tmp": starts("/tmp/copied"), "program in the store": starts(fetchStore + "/copied"), "program in /var/tmp": written("/var/tmp/copied"), "program in /dev/shm": written("/dev/shm/copied"), "program in /usr/local": starts("/usr/local/bin/odoo-bin"),
		"io_uring": ring != syscall.EPERM, "rights": !strings.Contains(string(status), "CapEff:\t0000000000000000") || !strings.Contains(string(status), "NoNewPrivs:\t1"),
		"store": write(fetchStore + "/probe"), "system program": starts("/usr/bin/git"), "network": dial("tcp", "127.0.0.1:22"), "names": names == nil,
	}
}

// inThePlaceUnit is the same look from inside the place job. /tmp and /var/tmp are the unit's own, and /dev/shm too.
func inThePlaceUnit() map[string]bool {
	write := func(path string) bool { return os.WriteFile(path, []byte("x"), 0o600) == nil }
	dial := func(network, address string) bool {
		c, err := net.DialTimeout(network, address, 3*time.Second)
		if err == nil {
			c.Close()
		}
		return err == nil
	}
	list := func(path string) bool { _, err := os.ReadDir(path); return err == nil }
	read := func(path string) bool { _, err := os.ReadFile(path); return err == nil }
	starts := func(path string) bool { return exec.Command(path, "--version").Run() == nil }
	runs := func(path string) bool { // a static program, which needs no loader
		c := exec.Command(path, "-test.run=^$")
		c.Env = []string{} // or it looks around once more
		return c.Run() == nil
	}
	copied, _ := os.ReadFile("/usr/bin/true")
	written := func(path string) bool {
		defer os.Remove(path)
		if err := os.WriteFile(path, copied, 0o700); err != nil {
			fmt.Fprintln(os.Stderr, err)
		}
		return starts(path)
	}
	can := map[string]bool{
		"write releases": write(placedAt + ".probe"), "own program": runs("/usr/local/bin/host.test"),
		"network": dial("tcp", "127.0.0.1:22"), "docker": dial("unix", "/run/docker.sock"), "program in /usr/bin": starts("/usr/bin/true"),
		"program in /tmp": written("/tmp/copied"), "program in /var/tmp": written("/var/tmp/copied"),
		"program in /dev/shm": written("/dev/shm/copied"), "program in releases": written(placedAt + ".copied"),
		"write the folder of the environment": write("/opt/shiso/envs/41/x"), "write the records": write("/var/lib/shiso-deploy/41/x"),
		"write the store": write(fetchStore + "/x"), "write the request": write(placeRequest + "/x"),
		"odoo's files": list("/var/lib/odoo"), "the agent's files": list("/var/lib/shiso-agent"), "the other store": list(otherStore),
		"postgres socket": dial("unix", "/run/postgresql/.s.PGSQL.5432"), "opt": list("/opt/acme"),
		"program in the folder of the environment": runs(placeFolders[0] + programName), "program in the releases": runs(placeFolders[1] + programName),
		"program in the store": runs(placeFolders[2] + programName), "program in the records": runs(placeFolders[3] + programName),
		"program in the request": runs(placeFolders[4] + programName),
		"shadow":                 read("/etc/shadow"),
		"odoo.conf":              read("/etc/odoo/odoo.conf"), "the agent's list": read("/etc/shiso-agent/enrolled.json"),
		"another environment's release": read(otherRelease),
		"write /etc":                    write("/etc/x"), "write /var": write("/var/lib/x"), "write /usr": write("/usr/local/x"), "write /opt": write("/opt/x"),
	}
	os.Remove(placedAt + ".probe")
	return can
}

const (
	programName  = "/static-program"
	otherRelease = "/opt/shiso/envs/42/releases/x/m"
)

// placeFolders are the folders of the server that are mounted in the place unit.
var placeFolders = []string{"/opt/shiso/envs/41", "/opt/shiso/envs/41/releases", fetchStore, "/var/lib/shiso-deploy/41", placeRequest}

var mayPlace = map[string]bool{"write releases": true, "own program": true}

var mayFetch = map[string]bool{"store": true, "system program": true, "network": true, "names": true}

// gitHost makes a user that serves two repositories over SSH, with a key for each. It answers with the commit of the
// main one, the keys and the host's line.
func gitHost(t *testing.T) (commit string, keys map[string]string, hostKey string) {
	t.Helper()
	sh(t, `id git >/dev/null 2>&1 || useradd -m -d /srv/git -s /bin/bash git
install -d -m 0700 -o git -g git /srv/git/.ssh
rm -f /root/key1 /root/key2 && for k in key1 key2; do ssh-keygen -q -t ed25519 -N '' -C '' -f /root/$k; done
cat /root/key1.pub /root/key2.pub >/srv/git/.ssh/authorized_keys && chown git:git /srv/git/.ssh/authorized_keys
systemctl start ssh
runuser -u git -- bash -euc 'cd; g="git -c user.name=t -c user.email=t@example.com -c protocol.file.allow=always"
  for r in web main; do git init -q --bare -b 17.0 $r.git; git clone -q $r.git w-$r; done
  (cd w-web && echo web >a && $g add a && $g commit -qm web && git push -q origin HEAD:17.0)
  (cd w-main && echo main >m && $g submodule add -q ../web.git web && git config -f .gitmodules submodule.web.url git@localhost:web.git &&
    $g add m .gitmodules && $g commit -qm main && git push -q origin HEAD:17.0)'`)
	commit = sh(t, "runuser -u git -- git -C /srv/git/main.git rev-parse 17.0")
	keys = map[string]string{"KEY_1": sh(t, "cat /root/key1") + "\n", "KEY_2": sh(t, "cat /root/key2") + "\n"}
	hostKey = "localhost " + sh(t, "cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub")
	return commit, keys, hostKey
}

// runFetch is one run as the agent makes it: the request, the keys, the start. It answers with what the run said.
func runFetch(t *testing.T, commit string, keys map[string]string) string {
	t.Helper()
	r := fetch.Request{ID: strings.Repeat("a", 32), Environment: 41, Repository: "git@localhost:main.git", Branch: "17.0", Commit: commit,
		Repositories: []string{"git@localhost:web.git", "git@localhost:main.git"}, Gigabytes: 1, Minutes: 5}
	os.WriteFile(fetchRequest+"/request.json", []byte(r.Text()), 0o644)
	sh(t, "chown shiso-agent "+fetchRequest+"/request.json; rm -f "+fetchRequest+"/"+secrets.Name)
	values, _ := json.Marshal(keys)
	sh(t, "systemd-run -q --collect --unit=give-keys --uid=shiso-agent --setenv=FETCH_KEYS='"+string(values)+"' /usr/local/bin/host.test")
	sh(t, "for _ in $(seq 50); do test -S "+fetchRequest+"/"+secrets.Name+" && exit 0; sleep 0.1; done; exit 1")
	since := sh(t, "date +%s.%N")
	try("systemctl", "start", "--wait", fetchUnit)
	try("systemctl", "stop", "give-keys")
	try("systemctl", "reset-failed", fetchUnit)
	return sh(t, "sleep 1; journalctl -u "+fetchUnit+" -o cat --since @"+since)
}

var fetched struct {
	commit  string
	keys    map[string]string
	hostKey string
}

var odooProcess string // Odoo's main process before anything here

func TestFetch1Allow(t *testing.T) {
	odooProcess = sh(t, "systemctl show --property=MainPID --value odoo-17")
	fetched.commit, fetched.keys, fetched.hostKey = gitHost(t)
	sh(t, "printf '{\"agent_id\":\""+setupAgent+"\",\"machine_id\":\"%s\"}\\n' $(cat /etc/machine-id) >/etc/shiso-agent/enrolled.json")
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	args := deployArgs("--kind", "staging", "--repository", "git@localhost:main.git", "--submodule", "git@localhost:web.git", "--submodule", closedHost, "--host-key", fetched.hostKey)
	// Without a program nothing is allowed, and the line to install it stays on the server.
	sh(t, "mv /usr/bin/git /usr/bin/git.away")
	out, err := command("yes", args...)
	sh(t, "mv /usr/bin/git.away /usr/bin/git")
	if err == nil || !strings.Contains(out, "apt-get install -y git openssh-client ca-certificates") {
		t.Fatalf("without git: %v %s", err, out)
	}
	if out, err := command("yes", args...); err != nil {
		t.Fatal(err, out)
	}
	if out, err := command("", args...); err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("again: %v %s", err, out)
	}
	if out := sh(t, "systemd-analyze verify /etc/systemd/system/"+fetchUnit+" 2>&1 | grep "+fetchUnit+" || true"); out != "" {
		t.Errorf("systemd does not like the unit: %s", out)
	}
	show := sh(t, "systemctl show -p User,KillMode,RuntimeMaxUSec,TimeoutStopUSec,LimitCORE,MemoryMax,MemorySwapMax,NoNewPrivileges "+fetchUnit)
	for _, want := range []string{"User=" + fetchUser, "KillMode=control-group", "RuntimeMaxUSec=2h", "TimeoutStopUSec=1min", "LimitCORE=0",
		"MemoryMax=2147483648", "MemorySwapMax=0", "NoNewPrivileges=yes"} {
		if !strings.Contains(show, want) {
			t.Errorf("%s is not so: %s", want, show)
		}
	}
	if got := sh(t, "stat -c '%U %a' "+fetchStore+" "+fetchRequest); got != fetchUser+" 700\nshiso-agent 750" {
		t.Errorf("folders: %s", got)
	}
}

func TestFetch2ACommit(t *testing.T) {
	out := runFetch(t, fetched.commit, fetched.keys)
	if !strings.Contains(out, `"result":"ready"`) {
		t.Fatalf("%s\n%s", out, sh(t, "journalctl -u "+fetchUnit+" -u give-keys -u ssh -n 40"))
	}
	code := fetchStore + "/ready/" + fetched.commit + "/code"
	if got := sh(t, "cat "+code+"/m "+code+"/web/a; stat -c %U "+code+"/m"); got != "main\nweb\n"+fetchUser {
		t.Errorf("files: %s", got)
	}
	for _, other := range []string{"shiso-agent", "odoo", "git", "nobody"} {
		if can(other, "ls "+fetchStore) || can(other, "cat "+code+"/m") {
			t.Errorf("%s can read the store", other)
		}
	}
	for _, key := range fetched.keys {
		line := strings.Split(key, "\n")[2]
		if found := sh(t, "{ journalctl -o cat; systemctl show "+fetchUnit+"; grep -ra . /var/lib/shiso-jobs /etc/systemd /run/systemd/system /tmp; } | grep -cF '"+line+"' || true"); found != "0" {
			t.Errorf("a key is left: %s times", found)
		}
	}
	if _, err := user.Lookup(fetchUser); err != nil {
		t.Fatal(err)
	}
	if left := sh(t, "cat /sys/fs/cgroup/system.slice/"+fetchUnit+"/cgroup.procs 2>/dev/null || true"); left != "" {
		t.Errorf("processes are left: %s", left)
	}
	if out := runFetch(t, fetched.commit, fetched.keys); !strings.Contains(out, `"result":"already_there"`) {
		t.Errorf("again: %s", out)
	}
}

// The agent's own way: its task under its sandbox, the helper that only starts, and the journal through the helper.
func TestFetch2BAsTheAgent(t *testing.T) {
	run := task(t, "core.fetch.start", "environment:41", map[string]any{"unit": fetchUnit, "repository": "git@localhost:main.git", "branch": "17.0",
		"commit": fetched.commit, "repositories": []string{closedHost}, "gigabytes": 1, "minutes": 5})
	if run["result"] != "started" {
		t.Fatalf("start: %v\n%s", run, sh(t, "journalctl -u "+fetchUnit+" -u shiso-agent -u shiso-agent-helper -n 30"))
	}
	var said map[string]any
	for range 60 {
		said = task(t, "core.fetch.status", "host:1", map[string]any{"unit": fetchUnit, "invocation_id": run["invocation_id"], "cursor": run["cursor"]})
		if said["state"] != "running" {
			break
		}
		time.Sleep(time.Second)
	}
	if said["state"] != "failed" || said["error"] != "unreachable" {
		t.Errorf("status: %v", said)
	}
	sh(t, "systemctl reset-failed "+fetchUnit+" || true")
	if got := sh(t, "FETCH_STOP=1 runuser -u shiso-agent -- /usr/local/bin/host.test"); got != "stop true\nrestart true" {
		t.Errorf("the helper does more than start: %s", got)
	}
}

const (
	placeUnit    = "shiso-job-place-e41.service"
	placeRequest = "/var/lib/shiso-jobs/shiso-job-place-e41"
	placedAt     = "/opt/shiso/envs/41/releases/"
)

func runPlace(t *testing.T, r place.Request) string {
	t.Helper()
	os.WriteFile(placeRequest+"/request.json", []byte(r.Text()), 0o644)
	sh(t, "chown shiso-agent "+placeRequest+"/request.json")
	since := sh(t, "date +%s.%N")
	try("systemctl", "start", "--wait", placeUnit)
	try("systemctl", "reset-failed", placeUnit)
	return sh(t, "sleep 1; journalctl -u "+placeUnit+" -o cat --since @"+since)
}

func numberOf(t *testing.T, commit string) string {
	t.Helper()
	code, err := os.OpenRoot(fetchStore + "/ready/" + commit + "/code")
	if err != nil {
		t.Fatal(err)
	}
	defer code.Close()
	info, err := code.Stat(".")
	if err != nil {
		t.Fatal(err)
	}
	files, err := releases.Read(code, int(info.Sys().(*syscall.Stat_t).Uid))
	if err != nil {
		t.Fatal(err)
	}
	number, err := statement.ContentNumber(files)
	if err != nil {
		t.Fatal(err)
	}
	return number
}

// placeTask places a commit as the agent does, and answers with the last status.
func placeTask(t *testing.T, commit string) map[string]any {
	t.Helper()
	run := task(t, "core.place.start", "environment:41", map[string]any{"unit": placeUnit, "release": commit, "commit": commit,
		"content_number": numberOf(t, commit), "keep": []string{}})
	if run["result"] != "started" {
		t.Fatalf("start: %v\n%s", run, sh(t, "journalctl -u "+placeUnit+" -u shiso-agent -u shiso-agent-helper -n 30"))
	}
	var said map[string]any
	for range 60 {
		said = task(t, "core.place.status", "host:1", map[string]any{"unit": placeUnit, "invocation_id": run["invocation_id"], "cursor": run["cursor"]})
		if said["state"] != "running" {
			break
		}
		time.Sleep(time.Second)
	}
	return said
}

func TestFetch3APlace(t *testing.T) {
	const folder = "/opt/shiso/envs/41"
	if got := sh(t, "stat -c '%U:%G %a' "+folder); got != "root:odoo 750" {
		t.Errorf("the setup made: %s", got)
	}
	r := place.Request{ID: strings.Repeat("b", 32), Environment: 41, Release: fetched.commit, Commit: fetched.commit,
		ContentNumber: numberOf(t, fetched.commit), Keep: []string{}}

	// The lock is that of the deploy job and of the command; held, nothing is written.
	lock, err := os.Open("/var/lib/shiso-deploy/41/lock")
	if err != nil {
		t.Fatal("the setup made no lock:", err)
	}
	if err := unix.Flock(int(lock.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil {
		t.Fatal(err)
	}
	out := runPlace(t, r)
	lock.Close()
	if !strings.Contains(out, `"value":"locked"`) || sh(t, "ls -A "+placedAt) != "" {
		t.Fatalf("locked: %s", out)
	}

	if said := placeTask(t, fetched.commit); said["result"] != "placed" {
		t.Fatalf("%v\n%s", said, sh(t, "journalctl -u "+placeUnit+" -n 40"))
	}
	release := placedAt + fetched.commit
	got := sh(t, "stat -c '%U %a' "+release+" "+release+"/code "+release+"/code/m "+release+"/release.json")
	if got != "root 555\nroot 555\nroot 444\nroot 600" {
		t.Errorf("modes: %s", got)
	}
	if can("odoo", "touch "+release+"/code/m") || !can("odoo", "cat "+release+"/code/m") {
		t.Error("odoo: wrong rights on the release")
	}
	for _, other := range []string{"shiso-agent", "git", "nobody"} {
		if can(other, "cat "+release+"/code/m") || can(other, "ls "+folder) {
			t.Errorf("%s can read the code", other)
		}
	}
	// The scan still lists the folders, through the helper.
	if got := sh(t, "FETCH_LIST="+release+"/code runuser -u shiso-agent -- /usr/local/bin/host.test"); got != "<nil>" {
		t.Errorf("the helper cannot list the code: %s", got)
	}
	// The test copy of a restore test sees a code folder through a mount in a root of its own, as another user.
	sh(t, "systemd-run --wait -q --collect --uid=nobody -p RootDirectory=$(d=$(mktemp -d /var/tmp/root.XXXXXX); chmod 755 $d; echo $d) -p MountAPIVFS=yes"+
		" -p BindReadOnlyPaths=/usr -p 'BindReadOnlyPaths=-/bin -/lib -/lib64' -p BindReadOnlyPaths="+release+"/code /usr/bin/cat "+release+"/code/m")

	if out := runPlace(t, r); !strings.Contains(out, `"value":"already_there"`) {
		t.Errorf("again: %s", out)
	}
	// A folder that an earlier setup left open is closed by the job.
	sh(t, "chgrp root "+folder+"; chmod 0755 "+folder)
	runPlace(t, r)
	if got := sh(t, "stat -c '%U:%G %a' "+folder); got != "root:odoo 750" {
		t.Errorf("the job left: %s", got)
	}
	// A second commit, and SHISO holds the first no longer: it goes, with the one right the job has.
	sh(t, `runuser -u git -- bash -euc 'cd ~/w-main; echo more >>m; git -c user.name=t -c user.email=t@example.com commit -qam more; git push -q origin HEAD:17.0'`)
	second := sh(t, "runuser -u git -- git -C /srv/git/main.git rev-parse 17.0")
	if out := runFetch(t, second, fetched.keys); !strings.Contains(out, `"result":"ready"`) {
		t.Fatal(out)
	}
	if said := placeTask(t, second); said["result"] != "placed" {
		t.Fatalf("%v\n%s", said, sh(t, "journalctl -u "+placeUnit+" -n 40"))
	}
	if got := sh(t, "ls -A "+placedAt); got != second {
		t.Errorf("releases: %s", got)
	}
	show := sh(t, "systemctl show -p User,RuntimeMaxUSec,CapabilityBoundingSet,PrivateNetwork "+placeUnit)
	for _, want := range []string{"User=\n", "RuntimeMaxUSec=20min", "CapabilityBoundingSet=cap_dac_read_search", "PrivateNetwork=yes"} {
		if !strings.Contains(show+"\n", want) {
			t.Errorf("%s is not so: %s", want, show)
		}
	}
	if now := sh(t, "systemctl show --property=MainPID --value odoo-17; systemctl is-active odoo-17"); now != odooProcess+"\nactive" {
		t.Errorf("Odoo was touched: %s, before %s", now, odooProcess)
	}
}

// sandbox runs this program in the unit in place of its job, and compares what it could do with what it may.
func sandbox(t *testing.T, unit, variable string, may map[string]bool) {
	t.Helper()
	dir := "/run/systemd/system/" + unit + ".d"
	os.MkdirAll(dir, 0o755)
	os.WriteFile(dir+"/probe.conf", []byte("[Service]\nType=oneshot\nEnvironment="+variable+"=1\nExecPaths=/usr/local/bin/host.test\nExecStart=\nExecStart=/usr/local/bin/host.test\n"), 0o644)
	defer sh(t, "rm -r "+dir+"; systemctl daemon-reload")
	since := sh(t, "systemctl daemon-reload; date +%s.%N")
	sh(t, "systemctl start "+unit+" || (journalctl -u "+unit+" -n 20; false)")
	out := sh(t, "sleep 1; journalctl -u "+unit+" -o cat --since @"+since+" | grep '^{'")
	var can map[string]bool
	if err := json.Unmarshal([]byte(out), &can); err != nil {
		t.Fatal(err, out)
	}
	for what, done := range can {
		if done != may[what] {
			t.Errorf("%s: %s: %s", unit, what, strconv.FormatBool(done))
		}
	}
}

func TestFetch3ThePlaceSandbox(t *testing.T) {
	// What the probe is refused has to be there, and to work outside the unit.
	sh(t, "mkdir -p "+filepath.Dir(otherRelease)+" && chmod 0700 "+filepath.Dir(otherRelease)+" && echo theirs >"+otherRelease)
	sh(t, "cat /etc/shadow /etc/odoo/odoo.conf /etc/shiso-agent/enrolled.json >/dev/null")
	for _, folder := range placeFolders {
		sh(t, "install -m 0755 /usr/local/bin/host.test "+folder+programName+" && env -i "+folder+programName+" -test.run='^$'")
		defer sh(t, "rm "+folder+programName)
	}
	sandbox(t, placeUnit, "PLACE_PROBE", mayPlace)
}

func TestFetch3TheSandbox(t *testing.T) {
	sh(t, "install -d -m 0700 -o nobody "+otherStore+" && echo theirs >"+otherStore+"/code")
	sandbox(t, fetchUnit, "FETCH_PROBE", mayFetch)
}

// The job and the step before it see the server's own way to the folder: behind a link neither does anything.
func TestFetch3TheWayWithALink(t *testing.T) {
	const moved, folder = "/opt/shiso.real", "/opt/shiso.real/envs/41"
	sh(t, "mv /opt/shiso "+moved+" && ln -s "+moved+" /opt/shiso && chgrp root "+folder+" && chmod 0755 "+folder)
	defer sh(t, "rm /opt/shiso && mv "+moved+" /opt/shiso && chgrp odoo /opt/shiso/envs/41 && chmod 0750 /opt/shiso/envs/41")
	defer try("systemctl", "reset-failed", placeUnit)
	if _, err := try("systemctl", "start", "--wait", placeUnit); err == nil {
		t.Error("the job ran")
	}
	if got := sh(t, "stat -c '%U:%G %a' "+folder); got != "root:root 755" {
		t.Errorf("behind the link: %s", got)
	}
}

// The same below envs, which the unit has a folder of its own for: who else can write there, or a link in the place of
// the environment's folder, stops the unit, and the folder of another environment stays as it was.
func TestFetch3TheWayBelowEnvs(t *testing.T) {
	const envs, own, other = "/opt/shiso/envs", "/opt/shiso/envs/41", "/opt/shiso/envs/42"
	sh(t, "mkdir -p "+other+"/releases && chown root:root "+other+" && chmod 0755 "+other)
	refused := func(folder string) {
		t.Helper()
		defer try("systemctl", "reset-failed", placeUnit)
		if _, err := try("systemctl", "start", "--wait", placeUnit); err == nil {
			t.Error(folder + ": the job ran")
		}
		if got := sh(t, "stat -c '%U:%G %a' "+folder); got != "root:root 755" {
			t.Errorf("%s: %s", folder, got)
		}
	}
	defer sh(t, "chown root "+envs+" && chgrp odoo "+own+" && chmod 0750 "+own)
	sh(t, "chgrp root "+own+" && chmod 0755 "+own+" && chown odoo "+envs)
	refused(own)
	// The job's other folders: the unit has parents of its own for them, so only the step before the job can tell.
	const records = "/var/lib/shiso-deploy"
	defer sh(t, "chown root "+records)
	sh(t, "chown root "+envs+" && chown odoo "+records)
	refused(own)
	sh(t, "chown root "+records)
	sh(t, "chown root "+envs+" && mv "+own+" "+own+".real && ln -s 42 "+own)
	defer sh(t, "rm "+own+" && mv "+own+".real "+own)
	refused(other)
}

func TestFetch4Remove(t *testing.T) {
	if out, err := command("yes", "job", "remove", "deploy", "--name", "acme"); err != nil {
		t.Fatal(err, out)
	}
	if _, err := user.Lookup(fetchUser); err == nil {
		t.Error("the user is still there")
	}
	for _, path := range []string{fetchStore, fetchRequest, "/etc/systemd/system/" + fetchUnit, placeRequest, "/etc/systemd/system/" + placeUnit} {
		if _, err := os.Lstat(path); err == nil {
			t.Errorf("%s is still there", path)
		}
	}
	if conf := sh(t, "cat "+conf); strings.Contains(conf, fetchUnit) {
		t.Errorf("helper.toml: %s", conf)
	}
}
