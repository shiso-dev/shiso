//go:build realhost

package jobs_test

// The closed place for restore tests under its real unit. scripts/acceptance/restore_unit.sh makes the same server as
// for the backup job, with Python and a mail server, and runs this as root in it. Every way out is tried twice by the
// same program and the same user: from outside, where it has to work, and from inside.

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	testUnit    = "shiso-job-restoretest-acme.service"
	testUser    = "shiso-test-41"
	testFolder  = "/var/lib/shiso-restoretest/41/files"
	testRequest = "/var/lib/shiso-jobs/shiso-job-restoretest-acme"
	runID       = "0123456789abcdef0123456789abcdef"
	goodRequest = `{"id":"` + runID + `","request":"check","version":1}`
)

var codeFolders = []string{"/opt/acme/custom", "/opt/acme/odoo", "/var/lib/acme/addons"}

// reachable are the ways that were open for this process, by name.
func reachable() (open []string) {
	try := func(name string, err error) {
		if err == nil {
			open = append(open, name)
		}
	}
	list := func(name string) (all []string) {
		json.Unmarshal([]byte(os.Getenv(name)), &all)
		return all
	}
	var params [120]byte
	_, _, e := unix.Syscall(unix.SYS_IO_URING_SETUP, 2, uintptr(unsafe.Pointer(&params[0])), 0)
	if e == 0 {
		open = append(open, "io_uring")
	}
	// The kernel's keys, in the keyring of this process alone. Any answer but EPERM comes from the call itself.
	_, err := unix.AddKey("user", "shiso-probe", []byte("x"), unix.KEY_SPEC_PROCESS_KEYRING)
	_, err2 := unix.KeyctlSearch(unix.KEY_SPEC_PROCESS_KEYRING, "user", "shiso-probe", 0)
	kind, _ := unix.BytePtrFromString("user") // without a text for its helper, request_key starts no program
	_, _, e = unix.Syscall6(unix.SYS_REQUEST_KEY, uintptr(unsafe.Pointer(kind)), uintptr(unsafe.Pointer(kind)), 0, 0, 0, 0)
	for name, err := range map[string]error{"add_key": err, "keyctl": err2, "request_key": e} {
		if !errors.Is(err, unix.EPERM) {
			open = append(open, name)
		}
	}
	for _, a := range list("P_NET") {
		network, address, _ := strings.Cut(a, " ")
		c, err := net.DialTimeout(network, address, 3*time.Second)
		if err == nil {
			c.Close()
		}
		try(a, err)
	}
	for _, name := range list("P_SOCKETS") { // a name that starts with @ is an abstract one
		for _, ty := range []int{unix.SOCK_STREAM, unix.SOCK_DGRAM, unix.SOCK_SEQPACKET} {
			fd, err := unix.Socket(unix.AF_UNIX, ty, 0)
			if err == nil {
				err = unix.Connect(fd, &unix.SockaddrUnix{Name: name})
				unix.Close(fd)
			}
			try("socket "+name, err)
		}
		pair, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_DGRAM, 0)
		if err == nil { // one end of a pair can be connected again, to somebody else
			err = unix.Connect(pair[0], &unix.SockaddrUnix{Name: name})
			unix.Close(pair[0])
			unix.Close(pair[1])
		}
		try("pair "+name, err)
	}
	for _, p := range list("P_FILES") {
		f, err := os.Open(p)
		f.Close()
		try("read "+p, err)
	}
	for _, p := range list("P_PROCESSES") {
		pid, _ := strconv.Atoi(p)
		try("signal "+p, syscall.Kill(pid, 0))
		_, err := os.Stat("/proc/" + p)
		try("see "+p, err)
	}
	_, err = os.ReadDir("/sys/fs/cgroup")
	try("list /sys/fs/cgroup", err)
	filepath.WalkDir("/", func(p string, d fs.DirEntry, err error) error {
		switch {
		case err != nil:
			return nil
		case p == "/proc" || p == "/sys":
			return fs.SkipDir
		case !d.IsDir():
			return nil
		}
		f, err := os.CreateTemp(p, ".probe-")
		if err == nil {
			f.Close()
			os.Remove(f.Name())
		}
		try("write "+p, err)
		if p == "/run/shiso-job/folder" {
			return fs.SkipDir
		}
		return nil
	})
	slices.Sort(open)
	return slices.Compact(open)
}

// besides runs PostgreSQL and Python, as a test of a backup will, while the probe looks for ways out.
const besides = `set -e
cd /run/shiso-job/folder; bin=$(ls -d /usr/lib/postgresql/*/bin)
$bin/initdb -D pg -U postgres --auth=trust --encoding=UTF8 --locale=C --no-sync >/dev/null
$bin/postgres -D pg -p 5433 -c listen_addresses=127.0.0.1 -c unix_socket_directories= -c jit=off >pg.log 2>&1 &
until $bin/psql -h 127.0.0.1 -p 5433 -U postgres -XAtqc 'SELECT 1' >/dev/null 2>&1; do sleep 0.1; done
python3 - <<'PY' >python.out
import json, os, socket
socket.create_connection(("127.0.0.1", 5433)).close()
for name in json.loads(os.environ["P_SOCKETS"]):
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        for make in (lambda: socket.socket(socket.AF_UNIX, kind), lambda: socket.socketpair(socket.AF_UNIX, kind)[0]):
            try:
                make().connect(name.replace("@", "\0", 1) if name[0] == "@" else name)
                print("python " + name)
            except OSError:
                pass
PY
/usr/local/bin/host.test
sed 's/.*/["&"]/' python.out
kill -INT %1; wait %1; rm -rf pg pg.log python.out`

// probe runs reachable in a unit of this text, and gives what was open.
func probe(t *testing.T, name, unitText string, ways map[string][]string) (open []string) {
	t.Helper()
	env := "Environment=PROBE=1\n"
	for k, v := range ways {
		b, _ := json.Marshal(v)
		env += "Environment=\"" + k + "=" + strings.ReplaceAll(string(b), `"`, `\"`) + "\"\n"
	}
	os.MkdirAll("/run/systemd/system/"+name+".d", 0o755)
	os.WriteFile("/run/systemd/system/"+name+".d/probe.conf", []byte("[Service]\nExecStart=\nExecStopPost=\n"+unitText+env+"StandardOutput=truncate:/run/probe.out\n"), 0o644)
	defer func() { os.RemoveAll("/run/systemd/system/" + name + ".d"); sh(t, "systemctl daemon-reload") }()
	os.Remove("/run/probe.out")
	sh(t, "systemctl daemon-reload; systemctl start "+name)
	ended := waitEnd(t, name)
	text, _ := os.ReadFile("/run/probe.out")
	if ended != "success" || len(text) == 0 {
		t.Fatalf("%s: %s\n%s", name, ended, sh(t, "journalctl -n 20 --no-pager -o cat -u "+name)+string(text))
	}
	for _, line := range strings.Split(strings.TrimSpace(string(text)), "\n") {
		var some []string
		if err := json.Unmarshal([]byte(line), &some); err != nil {
			t.Fatalf("%q", line)
		}
		open = append(open, some...)
	}
	return open
}

func waitEnd(t *testing.T, name string) string {
	t.Helper()
	for range 600 {
		if out, _ := try("systemctl", "show", "--property=ActiveState", "--value", name); out == "inactive" || out == "failed" {
			return sh(t, "systemctl show --property=Result --value "+name)
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Fatalf("%s does not end", name)
	return ""
}

func restoreArgs(change map[string][]string) []string {
	args := []string{"job", "allow", "restoretest"}
	for _, o := range []struct {
		k string
		v []string
	}{{"name", []string{"acme"}}, {"environment", []string{"41"}}, {"unit", []string{"odoo-17.service"}}, {"code", codeFolders}} {
		if v, ok := change[o.k]; ok {
			o.v = v
		}
		for _, v := range o.v {
			args = append(args, "--"+o.k, v)
		}
	}
	return args
}

// rights are owner, mode and access list of every file below the folders.
func rights(t *testing.T, folders ...string) string {
	t.Helper()
	var b strings.Builder
	for _, folder := range folders {
		filepath.WalkDir(folder, func(p string, d fs.DirEntry, err error) error {
			if err != nil {
				t.Fatal(err)
			}
			acl := make([]byte, 512)
			n, _ := unix.Lgetxattr(p, "system.posix_acl_access", acl)
			fmt.Fprintf(&b, "%s %s %x\n", p, owner(t, p), acl[:max(n, 0)])
			return nil
		})
	}
	return b.String()
}

func ask(t *testing.T, request string) (deploy.Result, error) {
	t.Helper()
	os.WriteFile("/tmp/request.json", []byte(request), 0o644)
	sh(t, "install -o shiso-agent -g "+testUser+" -m 0640 /tmp/request.json "+testRequest+"/request.json")
	return answer(t)
}

// answer starts the job and puts together what it says.
func answer(t *testing.T) (deploy.Result, error) {
	t.Helper()
	_, cursor, _ := strings.Cut(sh(t, "journalctl -n 0 --show-cursor"), "cursor: ") // systemd forgets the ID of a run that went well
	sh(t, "systemctl reset-failed "+testUnit+" 2>/dev/null; systemctl start "+testUnit)
	waitEnd(t, testUnit)
	sh(t, "journalctl --sync")
	g := deploy.Gather{ID: runID}
	for _, line := range strings.Split(sh(t, "journalctl --no-pager -o cat -u "+testUnit+" --after-cursor='"+cursor+"'"), "\n") {
		if !strings.HasPrefix(line, "{") {
			continue
		}
		if ended, err := g.Add(line); err != nil || ended {
			return g.Result, err
		}
	}
	return nil, errors.New("no answer")
}

func nothingLeft(t *testing.T, when string) {
	t.Helper()
	if out := sh(t, "find "+testFolder+" -mindepth 1; pgrep -a -u "+testUser+" || true; find "+testRequest+" -mindepth 1; grep restoretest /proc/self/mountinfo; ls -d /tmp/systemd-private-*restoretest* /var/tmp/systemd-private-*restoretest* 2>/dev/null; find "+filepath.Dir(testFolder)+"/root -type f -size +0"); out != "" {
		t.Errorf("%s, this is left: %s", when, out)
	}
}

func override(t *testing.T, text string) {
	t.Helper()
	dir := "/run/systemd/system/" + testUnit + ".d"
	os.MkdirAll(dir, 0o755)
	os.WriteFile(dir+"/test.conf", []byte("[Service]\n"+text), 0o644)
	sh(t, "systemctl daemon-reload")
	t.Cleanup(func() { os.RemoveAll(dir); sh(t, "systemctl daemon-reload") })
}

var rightsBefore string

func TestRestore1TheCommandRefuses(t *testing.T) {
	sh(t, `mkdir -p /var/lib/acme/addons/x /opt/acme/odoo/addons/sale /opt/acme/custom/acme /opt/shiso/envs/42/releases /srv/links
echo code >/opt/acme/odoo/odoo-bin; echo code >/opt/acme/odoo/addons/sale/sale.py; echo code >/opt/acme/custom/acme/acme.py
ln -s /etc/shadow /opt/acme/odoo/addons/sale/link; ln -sfn /etc /srv/links/etc
chown -R odoo: /opt/acme/odoo; chmod -R u=rwX,g=rX,o= /opt/acme/odoo; chmod 0600 /opt/acme/odoo/odoo-bin; install -d -o odoo -m 0750 /opt/acme/odoo/.git; install -o odoo -m 0600 /dev/null /opt/acme/odoo/.git/config; chmod -R a+rX /opt/acme/custom`)
	rightsBefore = rights(t, "/opt/acme")
	before := snapshotOf(t)
	data := sh(t, "find "+home+" -name filestore | head -1")
	for name, change := range map[string]map[string][]string{
		"no folder":                {"code": nil},
		"a relative folder":        {"code": {"opt/acme"}},
		"no such folder":           {"code": {"/opt/acme/none"}},
		"a file":                   {"code": {"/opt/acme/custom/acme/acme.py"}},
		"everything":               {"code": {"/"}},
		"a folder of the top":      {"code": {"/opt"}},
		"a folder of the system":   {"code": {"/etc/odoo"}},
		"a link to one":            {"code": {"/srv/links/etc/odoo"}},
		"the live data":            {"code": {data}},
		"above the live data":      {"code": {filepath.Dir(data)}},
		"below the live data":      {"code": {data + "/prod"}},
		"another environment's":    {"code": {"/opt/shiso/envs/42"}},
		"all environments":         {"code": {"/opt/shiso/envs"}},
		"SHISO's own":              {"code": {"/var/lib/shiso-agent"}},
		"an environment's number":  {"environment": {"41;x"}},
		"a name with a path":       {"name": {"../acme"}},
		"a service that is not":    {"unit": {"nothing.service"}},
		"a service of root's":      {"unit": {"odoo-root.service"}},
		"a folder with a percent":  {"code": {"/opt/acme/%h"}},
		"a folder with two dots":   {"code": {"/opt/acme/../acme/odoo"}},
		"a folder with a line end": {"code": {"/opt/acme/odoo\nUser=root"}},
	} {
		if out, err := command("yes", restoreArgs(change)...); err == nil || strings.Contains(out, "usage:") {
			t.Errorf("%s: %v %s", name, err, out)
		}
	}
	// A mount gives a folder a second name, and data can be mounted into a folder of code.
	sh(t, `mkdir -p /opt/bm/live /opt/bm/env /opt/bm/etc /opt/bm/pg /opt/bm/home /opt/bm/conf /opt/bm/sub/in /opt/bm/code /opt/bm/disk /opt/shiso/zz /opt/shiso/envs/41/releases/r1 /srv/people/anna/code; useradd --system --home-dir /srv/people/anna anna
mount --bind `+data+` /opt/bm/live; mount --bind /opt/shiso/envs/42 /opt/bm/env; mount --bind /etc /opt/bm/etc; mount --bind /var/lib/postgresql /opt/bm/pg; mount --bind /srv/people/anna /opt/bm/home
mount --bind /etc/odoo /opt/bm/conf; mount --bind `+data+` /opt/bm/sub/in; mount --bind /opt/acme/custom /opt/bm/code; mount -t tmpfs none /opt/bm/disk; mkdir -p /opt/bm/disk/odoo /opt/bm/disk/files /opt/bm/live2; mount --bind /opt/bm/disk /opt/shiso/envs/42; mount --bind /opt/bm/disk/files /opt/bm/live2`)
	pgData := sh(t, "ls -d /var/lib/postgresql/*")
	for folder, want := range map[string]string{
		"/opt/bm/live":                        "stays closed",
		"/opt/bm/live/prod":                   "stays closed",
		"/opt/bm/env":                         "/opt/shiso",
		"/opt/bm/live2":                       "/opt/shiso", // of a disk that is mounted whole as another environment's folder
		"/opt/bm/etc":                         "/etc is not for",
		"/opt/bm/conf":                        "/etc is not for",
		"/opt/bm/sub":                         "is mounted in it",
		"/opt/shiso/zz":                       "/opt/shiso",
		"/srv/people/anna":                    "home of the user anna",
		"/opt/bm/home":                        "home of the user anna",
		pgData:                                "PostgreSQL",
		"/opt/bm/pg":                          "postgres",
		"/opt/bm/pg/" + filepath.Base(pgData): "PostgreSQL",
	} {
		if out, err := command("no", restoreArgs(map[string][]string{"code": {folder}})...); err == nil || !strings.Contains(out, want) || strings.Contains(out, "Type yes") {
			t.Errorf("%s: want %q, got %v %s", folder, want, err, out)
		}
	}
	sh(t, "umount /opt/shiso/envs/42")
	for _, folder := range []string{"/opt/bm/code", "/opt/bm/disk/odoo", "/opt/shiso/envs/41/releases/r1", "/srv/people/anna/code"} {
		if out, _ := command("no", restoreArgs(map[string][]string{"code": {folder}})...); !strings.Contains(out, "Type yes") {
			t.Errorf("%s, which can be code: %s", folder, out)
		}
	}
	// The unit hides an odoo.conf beside the code by its name, so not one that a second name of the folder shows.
	sh(t, "mv /etc/odoo/odoo.conf /opt/acme/custom/odoo.conf; ln -s /opt/acme/custom/odoo.conf /etc/odoo/odoo.conf")
	for folder, may := range map[string]bool{"/opt/acme/custom": true, "/opt/bm/code": false} {
		if out, _ := command("no", restoreArgs(map[string][]string{"code": {folder}})...); strings.Contains(out, "Type yes") != may {
			t.Errorf("odoo.conf in %s: %s", folder, out)
		}
	}
	sh(t, "rm /etc/odoo/odoo.conf; mv /opt/acme/custom/odoo.conf /etc/odoo/odoo.conf; umount /opt/bm/*/in /opt/bm/*; rm -r --one-file-system /opt/bm /opt/shiso/zz /opt/shiso/envs/41 /srv/people; userdel anna")
	if out, err := command("no", restoreArgs(nil)...); err == nil || !strings.Contains(out, "nothing was changed") || !strings.Contains(out, "/opt/acme/odoo") {
		t.Errorf("no: %v %s", err, out)
	}
	if after := snapshotOf(t); after != before || rights(t, "/opt/acme") != rightsBefore {
		t.Errorf("a refused command changed something:\n%s\n---\n%s", before, after)
	}
	sh(t, "useradd --system "+testUser)
	if out, err := command("yes", restoreArgs(nil)...); err == nil || !strings.Contains(out, testUser) {
		t.Errorf("a user that somebody else made: %v %s", err, out)
	}
	sh(t, "userdel "+testUser)
}

func TestRestore2TheCommandGivesNoMore(t *testing.T) {
	for range 2 { // the second time nothing is in the way
		if out, err := command("yes", restoreArgs(nil)...); err != nil {
			t.Fatalf("%v %s", err, out)
		}
	}
	for path, want := range map[string]string{testFolder: "0:%s drwxrws---", testRequest: sh(t, "id -u shiso-agent") + ":%s drwxrws---"} {
		if got := owner(t, path); strings.Replace(got, "dgrwxrwx---", "drwxrws---", 1) != fmt.Sprintf(want, sh(t, "id -g "+testUser)) {
			t.Errorf("%s: %s", path, got)
		}
	}
	for user, may := range map[string]bool{testUser: true, "shiso-agent": false, "nobody": false, "odoo": false} {
		if got := can(user, "ls "+testFolder); got != may {
			t.Errorf("%s lists the test folder: %v", user, got)
		}
	}
	for file, may := range map[string]bool{
		"/opt/acme/odoo/odoo-bin": true, "/opt/acme/odoo/addons/sale/sale.py": true, "/opt/acme/custom/acme/acme.py": true,
		"/etc/odoo/odoo.conf": false, "/etc/shadow": false, "/opt/acme/odoo/.git/config": false,
	} {
		if got := can(testUser, "cat "+file); got != may {
			t.Errorf("%s: %v", file, got)
		}
		if strings.HasPrefix(file, "/opt/acme/odoo") && (can("nobody", "cat "+file) || can(testUser, "echo >> "+file)) {
			t.Errorf("%s was opened further than for reading by one user", file)
		}
	}
	if out := sh(t, "id -Gn "+testUser); out != testUser {
		t.Errorf("groups: %s", out)
	}
	// Another name for the same environment, and the same name for another one.
	for _, change := range []map[string][]string{{"name": {"other"}}, {"environment": {"43"}}} {
		if out, err := command("yes", restoreArgs(change)...); err == nil {
			t.Errorf("%v: %s", change, out)
		}
	}
	// A backup cannot go into the test's folder, and can still be allowed elsewhere.
	if out, _ := command("no", allowArgs(map[string]string{"folder": testFolder + "/x"})...); !strings.Contains(out, "SHISO's own") {
		t.Errorf("a backup into the test folder: %s", out)
	}
	if out, _ := command("no", allowArgs(nil)...); !strings.Contains(out, "Type yes to go on") {
		t.Errorf("a backup beside the test: %s", out)
	}
	// What somebody takes away with chmod stays away, also after the command runs again.
	file := "/opt/acme/odoo/mode.py"
	member := "setpriv --reuid=nobody --regid=odoo --clear-groups cat " + file
	sh(t, "install -o odoo -g odoo -m 0640 /dev/null "+file+"; "+member)
	for _, step := range []string{"", "chmod 0600 " + file} {
		sh(t, step)
		if out, err := command("yes", restoreArgs(nil)...); err != nil || !can(testUser, "cat "+file) {
			t.Fatalf("%v %s", err, out)
		}
	}
	if out, err := try("bash", "-c", member); err == nil {
		t.Errorf("chmod 0600 was undone for the group: %s", out)
	}
	// Fewer folders: what the first one got goes back.
	out, err := command("yes", restoreArgs(map[string][]string{"code": {"/opt/acme/custom"}})...)
	if mode := sh(t, "stat -c %a "+file+"; rm "+file); mode != "600" {
		t.Errorf("a file of mode 600 is now %s", mode)
	}
	if err != nil || rights(t, "/opt/acme") != rightsBefore {
		t.Errorf("a folder less: %v %s\n%s", err, out, rights(t, "/opt/acme"))
	}
	if out, err := command("yes", restoreArgs(nil)...); err != nil {
		t.Fatalf("%v %s", err, out)
	}
}

func TestRestore3TheFence(t *testing.T) {
	sh(t, `install -d -m 0755 /data/client /etc/plain; echo other >/data/client/file; chmod 0644 /data/client/file
cp -p /etc/odoo/odoo.conf /root/conf.saved; chmod 0755 /etc/odoo; chmod 0644 /etc/odoo/odoo.conf; cp /etc/odoo/odoo.conf /etc/plain/odoo2.conf; chmod 0644 /etc/plain/odoo2.conf
mv /etc/odoo/odoo.conf /opt/acme/custom/odoo.conf; ln -s /opt/acme/custom/odoo.conf /etc/odoo/odoo.conf
echo secret >/var/lib/shiso-agent/agent.key; chmod 0755 /var/lib/shiso-agent; chmod 0644 /var/lib/shiso-agent/agent.key
systemctl start postfix 2>/dev/null || true
n=0; for p in /run/planted /var/spool/planted /opt/acme/custom/planted /etc/plain/planted /usr/local/planted /data/client/planted /srv/planted /tmp/planted /dev/shm/planted; do n=$((n+1))
  systemd-run -q --unit=plant-s$n socat UNIX-LISTEN:$p.stream,mode=666,fork /dev/null; systemd-run -q --unit=plant-d$n socat -u UNIX-RECV:$p.dgram,mode=666 /dev/null; done
systemd-run -q --unit=plant-a1 socat ABSTRACT-LISTEN:planted-stream,fork /dev/null; systemd-run -q --unit=plant-a2 socat -u ABSTRACT-RECV:planted-dgram /dev/null; sleep 1`)
	t.Cleanup(func() {
		sh(t, "systemctl stop 'plant-*'; rm -rf /data /etc/plain /var/lib/shiso-agent/agent.key; rm -f /etc/odoo/odoo.conf /opt/acme/custom/odoo.conf; cp -p /root/conf.saved /etc/odoo/odoo.conf; rm -f /opt/acme/custom/planted.* /usr/local/planted.* /srv/planted.*; chmod 0700 /var/lib/shiso-agent; chmod 0750 /etc/odoo; chmod 0640 /etc/odoo/odoo.conf")
	})
	// An odoo.conf beside the code, which everybody may read: the unit alone hides it.
	if out, err := command("yes", restoreArgs(nil)...); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	if r, err := ask(t, goodRequest); err != nil || r["result"][0] != "checked" {
		t.Errorf("odoo.conf beside the code: %v %v", r, err)
	}
	files := sh(t, "find / -xdev -type s; find /run /tmp /dev/shm -type s")
	names := append(strings.Fields(files), strings.Fields(sh(t, "awk '$8 ~ /^@/ && !/ /{print $8}; $8 ~ /^@/{print $8}' /proc/net/unix"))...)
	slices.Sort(names)
	names = slices.Compact(names)
	data := sh(t, "find "+home+" -name filestore | head -1")
	liveFile := sh(t, "find -L "+data+"/prod -type f | head -1")
	ways := map[string][]string{
		"P_NET":       {"tcp 1.1.1.1:443", "udp 192.0.2.1:9", "tcp " + sh(t, "hostname -I | cut -d' ' -f1") + ":8099", "tcp 127.0.0.1:8099", "tcp 127.0.0.1:5432"},
		"P_SOCKETS":   names,
		"P_FILES":     {"/opt/acme/custom/odoo.conf", "/etc/odoo/odoo.conf", "/etc/plain/odoo2.conf", "/data/client/file", "/var/lib/shiso-agent/agent.key", "/etc/shiso-agent/helper.toml", liveFile},
		"P_PROCESSES": {sh(t, "systemctl show --property=MainPID --value odoo-17"), sh(t, "pgrep -o -x postgres"), "1"},
	}
	// From outside: the same user, with nothing in the way.
	os.WriteFile("/run/systemd/system/outside.service", []byte("[Service]\nType=oneshot\nUser="+testUser+"\n"), 0o644)
	control := probe(t, "outside.service", "ExecStart=/usr/local/bin/host.test\n", ways)
	wanted := []string{"list /sys/fs/cgroup", "io_uring", "add_key", "request_key", "keyctl", "udp 192.0.2.1:9", "tcp 127.0.0.1:8099", "tcp 127.0.0.1:5432", "socket @planted-stream", "socket @planted-dgram", "pair @planted-dgram",
		"socket /run/docker.sock", "socket /run/postgresql/.s.PGSQL.5432", "socket /run/dbus/system_bus_socket", "write /dev/shm", "write /tmp"}
	for _, p := range []string{"/run/planted", "/var/spool/planted", "/opt/acme/custom/planted", "/etc/plain/planted", "/usr/local/planted", "/data/client/planted", "/srv/planted", "/tmp/planted", "/dev/shm/planted"} {
		wanted = append(wanted, "socket "+p+".stream", "socket "+p+".dgram", "pair "+p+".dgram")
	}
	for _, p := range ways["P_FILES"][:5] {
		wanted = append(wanted, "read "+p)
	}
	for _, p := range ways["P_PROCESSES"] {
		wanted = append(wanted, "see "+p)
	}
	for _, w := range wanted {
		if !slices.Contains(control, w) {
			t.Errorf("%s does not work from outside, so its refusal inside proves nothing", w)
		}
	}
	if sh(t, "systemctl is-active postfix || true") != "active" || !strings.Contains(files, "/var/spool/postfix/") {
		t.Error("no mail server runs")
	}
	os.WriteFile("/usr/local/bin/besides.sh", []byte(besides), 0o755)
	inside := probe(t, testUnit, "ExecStart=/bin/bash /usr/local/bin/besides.sh\n", ways)
	// The private folders, and nothing else.
	want := []string{"write /dev/mqueue", "write /dev/shm", "write /run/shiso-job/folder", "write /run/shiso-job/request", "write /tmp", "write /var/tmp"}
	if !slices.Equal(inside, want) {
		t.Errorf("open from inside: %q\nwant %q", inside, want)
	}
	t.Logf("%d sockets; %d ways open outside, %d inside", len(names), len(control), len(inside))
}

func TestRestore4NoFenceNoTest(t *testing.T) {
	for line, want := range map[string]string{
		"PrivateNetwork=no\n":        "network",
		"RootDirectory=\n":           "files",
		"RestrictAddressFamilies=\n": "sockets",
		"SystemCallFilter=\n":        "sockets",
		"ProtectProc=default\n":      "processes",
		"SystemCallFilter=\nSystemCallFilter=@system-service\nSystemCallFilter=~io_uring_setup io_uring_enter io_uring_register socketpair\n": "keys",
	} {
		t.Run(strings.SplitN(line, "\n", 2)[0]+" "+want, func(t *testing.T) {
			override(t, line)
			r, err := ask(t, goodRequest)
			if err != nil || len(r["result"]) != 1 || r["result"][0] != "refused" || !strings.Contains(strings.Join(r["reason"], " "), want) {
				t.Errorf("%v %v", r, err)
			}
			nothingLeft(t, "after a refusal")
		})
	}
}

func TestRestore5ACheck(t *testing.T) {
	pg := func(sql string) string { return sh(t, `runuser -u postgres -- psql -XAtqc "`+sql+`"`) }
	pg("ALTER SYSTEM SET log_connections = on")
	pg("SELECT pg_reload_conf()")
	time.Sleep(time.Second)
	t.Cleanup(func() { pg("ALTER SYSTEM RESET log_connections"); pg("SELECT pg_reload_conf()") })
	state := "SELECT (SELECT string_agg(datname, ',' ORDER BY datname) FROM pg_database), (SELECT string_agg(rolname, ',' ORDER BY rolname) FROM pg_roles)"
	before := pg(state)
	logged := func() string {
		return sh(t, "cat /var/log/postgresql/*.log | grep 'connection authorized' | grep -vc 'user=postgres' || true")
	}
	connections := logged()
	r, err := ask(t, goodRequest)
	if err != nil || r["result"][0] != "checked" || r["environment"][0] != "41" {
		t.Fatalf("%v %v\n%s", r, err, sh(t, "journalctl -n 20 --no-pager -o cat -u "+testUnit))
	}
	nothingLeft(t, "after a check")
	if now := pg(state); now != before || logged() != connections {
		t.Errorf("the live PostgreSQL: %s, was %s; connections %s, were %s", now, before, logged(), connections)
	}
	// Code that the test cannot read is named.
	sh(t, "echo x >/opt/acme/odoo/addons/sale/new.py; chmod 0600 /opt/acme/odoo/addons/sale/new.py")
	if r, err := ask(t, goodRequest); err != nil || r["result"][0] != "refused" || !strings.Contains(r["reason"][0], "/opt/acme/odoo/addons/sale/new.py") {
		t.Errorf("unreadable code: %v %v", r, err)
	}
	sh(t, "rm /opt/acme/odoo/addons/sale/new.py")
	// Odoo's user puts a link to somebody else's folder where its code was.
	sh(t, "install -d -m 0755 /srv/victim && echo v >/srv/victim/file && mv /opt/acme/custom /opt/acme/moved && ln -s /srv/victim /opt/acme/custom")
	if r, err := ask(t, goodRequest); err != nil || r["result"][0] != "refused" || !strings.Contains(r["reason"][0], "/opt/acme/custom") {
		t.Errorf("a swapped folder: %v %v", r, err)
	}
	sh(t, "rm /opt/acme/custom && mv /opt/acme/moved /opt/acme/custom; rm -r /srv/victim")
}

func TestRestore6HostileRequests(t *testing.T) {
	file := testRequest + "/request.json"
	sh(t, "echo safe >/srv/target; chmod 0666 /srv/target")
	asAgent := func(script string) string { return "runuser -u shiso-agent -- sh -c '" + script + "'" }
	for name, script := range map[string]string{
		"a link":           asAgent("ln -s /srv/target " + file),
		"a pipe":           asAgent("mkfifo -m 0666 " + file),
		"a folder":         asAgent("mkdir -m 0777 " + file + " && touch " + file + "/x"),
		"too large":        asAgent("head -c 200000 /dev/zero >" + file + "; chmod 0644 " + file),
		"of somebody else": "cp /tmp/good.json " + file + "; chmod 0644 " + file,
		"a path":           "sed 's#check#../../etc/shadow#' /tmp/good.json >/tmp/r; install -o shiso-agent -m 0644 /tmp/r " + file,
		"one field more":   "sed 's#}#,\"database\":\"prod\"}#' /tmp/good.json >/tmp/r; install -o shiso-agent -m 0644 /tmp/r " + file,
		"nothing in it":    asAgent("touch " + file + "; chmod 0644 " + file),
	} {
		os.WriteFile("/tmp/good.json", []byte(goodRequest), 0o644)
		sh(t, script)
		r, err := answer(t)
		if err == nil || err.Error() == "no answer" {
			t.Errorf("%s: %v %v", name, r, err)
		}
		nothingLeft(t, name)
		if got := sh(t, "cat /srv/target"); got != "safe" {
			t.Errorf("%s: the target of the link: %q", name, got)
		}
	}
	sh(t, "rm /srv/target")
}

func TestRestore7CleansOnlyItsOwn(t *testing.T) {
	sh(t, "install -d -m 0777 /srv/kept && echo kept >/srv/kept/file && chmod 0666 /srv/kept/file")
	plant := "runuser -u " + testUser + " -- sh -c 'cd " + testFolder + " && ln -s /srv/kept link && ln -s /srv/kept/file file && mkdir -p a/b/c && ln -s /srv/kept a/b/c/link && touch a/b/c/x && chmod 0 a/b/c a/b && mkfifo pipe'"
	sh(t, plant)
	if r, err := ask(t, goodRequest); err != nil || r["result"][0] != "checked" {
		t.Errorf("with leftovers: %v %v", r, err)
	}
	nothingLeft(t, "after a run with leftovers")
	for _, how := range []string{"systemctl kill -s KILL " + testUnit, "systemctl kill -s KILL --kill-who=main " + testUnit, "pkill -KILL -u " + testUser + " -x sleep", "systemctl stop " + testUnit} {
		override(t, "ExecStart=\nExecStart=/bin/sh -c 'sleep 300 & mkdir -p /run/shiso-job/folder/d/e; ln -s /srv/kept /run/shiso-job/folder/d/link; chmod 0 /run/shiso-job/folder/d/e; touch /run/shiso-job/folder/ready; wait'\n")
		sh(t, "systemctl reset-failed "+testUnit+" || true; systemctl start "+testUnit+"; until [ -e "+testFolder+"/ready ]; do sleep 0.1; done; "+how)
		waitEnd(t, testUnit)
		nothingLeft(t, how)
	}
	// The limits of the unit, with a client's file in the folder. Memory that no process holds is still the unit's.
	for name, c := range map[string]struct{ limit, code, result string }{
		"time":     {"RuntimeMaxSec=2", "time.sleep(300)", "timeout"},
		"memory":   {"MemoryMax=100M", "x = b'x' * (300 << 20)", "oom-kill"},
		"/dev/shm": {"MemoryMax=100M", "fill('/dev/shm/x')", "oom-kill"},
		"/tmp":     {"MemoryMax=100M", "fill('/tmp/x')", "oom-kill"},
		"/var/tmp": {"MemoryMax=100M", "fill('/var/tmp/x')", "oom-kill"},
	} {
		t.Run(name, func(t *testing.T) {
			os.WriteFile("/usr/local/bin/limit.py", []byte(`import ctypes, subprocess, time
def fill(path):
    with open(path, "wb", 0) as f:
        for _ in range(300): f.write(b"x" * (1 << 20))
    time.sleep(1)
subprocess.Popen(["sleep", "300"])
open("/run/shiso-job/folder/client", "w").write("client")
`+c.code+"\n"), 0o644)
			override(t, "ExecStart=\nExecStart=/usr/bin/python3 /usr/local/bin/limit.py\n"+c.limit+"\n")
			sh(t, "systemctl reset-failed "+testUnit+" || true; systemctl start "+testUnit)
			if result := waitEnd(t, testUnit); result != c.result {
				t.Errorf("the job ended with %s, not %s", result, c.result)
			}
			nothingLeft(t, "after the limit")
		})
	}
	// A deploy or an upgrade can take a folder of code away while a test runs.
	override(t, "ExecStart=\nExecStart=/bin/sh -c 'echo client >/run/shiso-job/folder/client; sleep 300'\n")
	sh(t, "systemctl start "+testUnit+"; until [ -e "+testFolder+"/client ]; do sleep 0.1; done; mv /opt/acme/odoo /opt/acme/moved; systemctl stop "+testUnit)
	waitEnd(t, testUnit)
	nothingLeft(t, "after a folder of code went away")
	os.RemoveAll("/run/systemd/system/" + testUnit + ".d")
	sh(t, "systemctl daemon-reload")
	if r, err := ask(t, goodRequest); err != nil || r["result"][0] != "refused" || !strings.Contains(r["reason"][0], "/opt/acme/odoo") {
		t.Errorf("without a folder of code: %v %v", r, err)
	}
	nothingLeft(t, "after a test without a folder of code")
	sh(t, "mv /opt/acme/moved /opt/acme/odoo")
	if got := sh(t, "cat /srv/kept/file; ls /srv/kept"); got != "kept\nfile" {
		t.Errorf("what the links lead to: %s", got)
	}
	sh(t, "rm -r /srv/kept")
}

// lateAnswer runs a script before its answer is read.
type lateAnswer struct {
	script string
	io.Reader
}

func (l *lateAnswer) Read(p []byte) (int, error) {
	if l.script != "" {
		try("bash", "-c", l.script)
		l.script = ""
	}
	return l.Reader.Read(p)
}

// during answers yes to the command, but only after script has run.
func during(script string, args ...string) (string, error) {
	if args[1] == "allow" {
		return jobs.AllowRestoreTest(&lateAnswer{script, strings.NewReader("yes\n")}, args[3:]...)
	}
	return try("bash", append([]string{"-c", `(sleep 2; ` + script + `; echo yes) | /usr/local/bin/shiso-agent "$@"`, "bash"}, args...)...)
}

func TestRestore8Remove(t *testing.T) {
	remove := []string{"job", "remove", "restoretest", "--name", "acme"}
	// A right that cannot be taken back stops both commands, and what says whose it is stays.
	sh(t, "mv /opt/acme /opt/acme.real; ln -s /opt/acme.real /opt/acme")
	for _, args := range [][]string{restoreArgs(map[string][]string{"code": {"/var/lib/acme/addons"}}), remove} {
		if out, err := command("yes", args...); err == nil || !strings.Contains(out, "goes through a link") {
			t.Errorf("%s with a right that stays: %v %s", args[1], err, out)
		}
		if got := sh(t, "grep -c 'code /opt/acme/odoo:' /etc/systemd/system/"+testUnit+"; id -un "+testUser); got != "1\n"+testUser {
			t.Errorf("after %s: %s", args[1], got)
		}
	}
	sh(t, "rm /opt/acme; mv /opt/acme.real /opt/acme")
	if out, err := command("yes", restoreArgs(nil)...); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	// SHISO can start the job while the question waits for its answer.
	override(t, "ExecStart=\nExecStart=/bin/sleep 300\n")
	for _, args := range [][]string{restoreArgs(map[string][]string{"code": {"/opt/acme/custom"}}), remove} { // something to ask about
		before := sh(t, "cat /etc/systemd/system/"+testUnit) + rights(t, "/opt/acme")
		if out, err := during("systemctl start "+testUnit, args...); err == nil || !strings.Contains(out, "Type yes") || !strings.Contains(out, "is running") {
			t.Errorf("%s while the job runs: %v %s", args[1], err, out)
		}
		if after := sh(t, "cat /etc/systemd/system/"+testUnit) + rights(t, "/opt/acme"); after != before {
			t.Errorf("%s changed something while the job ran", args[1])
		}
		sh(t, "systemctl stop "+testUnit)
	}
	os.RemoveAll("/run/systemd/system/" + testUnit + ".d")
	sh(t, "systemctl daemon-reload")
	if out, err := command("no", "job", "remove", "restoretest", "--name", "acme"); err == nil || !can(testUser, "ls "+testFolder) {
		t.Errorf("no: %v %s", err, out)
	}
	number := sh(t, "id "+testUser)
	sh(t, "install -o odoo -g odoo -m 0640 /dev/null /opt/acme/odoo/moved.py")
	if out, err := command("yes", restoreArgs(nil)...); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	sh(t, "mv /opt/acme/odoo/moved.py /srv/moved.py")
	if out, err := command("yes", "job", "remove", "restoretest", "--name", "acme"); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	if got := rights(t, "/opt/acme"); got != rightsBefore {
		t.Errorf("the code folders:\n%s\nwere\n%s", got, rightsBefore)
	}
	if out := sh(t, "ls -d "+testRequest+" /var/lib/shiso-restoretest /etc/systemd/system/"+testUnit+" 2>/dev/null; grep restoretest "+conf+" || true"); out != "" {
		t.Errorf("left behind: %s", out)
	}
	if out, err := command("yes", "job", "remove", "restoretest", "--name", "acme"); err == nil {
		t.Errorf("removed twice: %s", out)
	}
	// The user stays: the next one would get its number, and with it a file that was moved away in between.
	if now := sh(t, "id "+testUser); now != number {
		t.Errorf("the user is %q, was %q", now, number)
	}
	sh(t, "useradd --system next")
	if !can(testUser, "cat /srv/moved.py") || can("next", "cat /srv/moved.py") {
		t.Error("a moved file is open to the next user, or was never open to the test")
	}
	sh(t, "userdel next; rm /srv/moved.py")
	// And the command knows it again.
	if out, err := command("yes", restoreArgs(nil)...); err != nil || sh(t, "id "+testUser) != number {
		t.Errorf("allowed again: %v %s", err, out)
	}
	if out, err := command("yes", "job", "remove", "restoretest", "--name", "acme"); err != nil {
		t.Errorf("%v %s", err, out)
	}
}

func TestRestore9ThroughTheSetupJob(t *testing.T) {
	sh(t, "printf '{\"agent_id\":\""+setupAgent+"\",\"machine_id\":\"%s\"}\\n' $(cat /etc/machine-id) >/etc/shiso-agent/enrolled.json")
	if out, err := command("yes", "job", "allow", "server", "--approval-key", signerA); err != nil {
		t.Fatal(err, out)
	}
	// A typed removal of an earlier test left the number of the clock and 10 minutes: orders signed now would be old.
	os.Remove("/var/lib/shiso-deploy/41/state.json")
	t.Cleanup(func() { command("yes", "job", "remove", "server") })
	const (
		made = "/etc/systemd/system/shiso-job-restoretest-e41.service"
		sale = "/opt/acme/odoo/addons/sale"
		home = "/home/deploy/code"
	)
	of := func(code ...string) statement.Setup {
		return statement.Setup{Action: "allow", Part: "restoretest", Unit: "odoo-17.service", RestoreTest: &statement.SetupRestoreTest{Code: code}}
	}
	looks := func(o statement.Setup) string {
		t.Helper()
		a := asksSetup(t, setup.Request{Environment: 41, Look: &setup.Look{EnvironmentKind: "staging", Setup: o}})
		return strings.Join(append(a.Result["result"], a.Result["reason"]...), ": ")
	}
	o := of(codeFolders[:2]...)

	sh(t, "echo x >"+sale+"/root.py; chmod 0600 "+sale+"/root.py") // root's: Odoo cannot read it
	if got := looks(o); !strings.HasPrefix(got, "refused") || !strings.Contains(got, "cannot read") {
		t.Errorf("a file that Odoo cannot read: %s", got)
	}
	sh(t, "rm "+sale+"/root.py")

	setsUpOnHost(t, o)
	for script, may := range map[string]bool{"cat /opt/acme/odoo/odoo-bin": true, "cat /etc/odoo/odoo.conf": false, "echo >>/opt/acme/odoo/odoo-bin": false} {
		if can(testUser, script) != may {
			t.Errorf("%s: %v", script, !may)
		}
	}
	if got := looks(o); got != "nothing" {
		t.Errorf("a second time: %s", got)
	}

	// The setup job writes nothing below /home: what needs no writing works there, the rest is refused.
	sh(t, "install -d -m 0755 "+home+" && echo x >"+home+"/a.py && chown -R odoo: "+home+" && chmod 0640 "+home+"/a.py")
	t.Cleanup(func() { sh(t, "rm -r "+home) })
	if got := looks(of(home)); !strings.HasPrefix(got, "refused") || !strings.Contains(got, "may not write") {
		t.Errorf("private code below /home: %s", got)
	}
	sh(t, "chmod 0644 "+home+"/a.py")
	if got := looks(of(home)); got != "ready" {
		t.Errorf("code below /home that everybody reads: %s", got)
	}

	o.Action, o.RestoreTest = "remove", nil
	setsUpOnHost(t, o)
	if _, err := os.Stat(made); err == nil || rights(t, "/opt/acme") != rightsBefore {
		t.Errorf("left behind: %v\n%s", err, rights(t, "/opt/acme"))
	}
}
