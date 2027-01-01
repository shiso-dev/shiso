package jobs

// What `job allow deploy` refuses and what it writes, against a server that is a folder: the files are real,
// the programs answer from a table, and systemctl answers only the properties it was asked for, in the form that
// systemd 252 and 255 print them.

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"fmt"
	"io/fs"
	"maps"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

const (
	// The public keys of the first two test vectors of RFC 8032.
	signerA  = "11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo="
	signerB  = "PUAXw+hDiVqStwqnTRt+vJyYLM8uxJaMwM1V8Sr0Zgw="
	hostKey  = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
	odoo     = "odoo-17.service"
	list41   = "/etc/shiso-agent/jobs/deploy-acme-prod.json"
	state41  = "/var/lib/shiso-deploy/41/state.json"
	dropIn17 = "/etc/systemd/system/odoo-17.service.d/shiso.conf"
	unit41   = "/etc/systemd/system/shiso-job-deploy-acme-prod.service"
	ourPath  = "/opt/shiso/envs/41/current/python"
)

type world struct {
	t      *testing.T
	s      server
	units  map[string]map[string]string // properties by unit; a value with line breaks is a repeated property
	users  map[string]string            // name: "uid groups..."
	groups map[string]string            // the group database: name or number: number
	sudo   string
	pg     string            // the answer of PostgreSQL about the role, "" for none
	inside map[string]string // and of one database about everybody, "" for none
	rest   string            // the same for every other database
	asked  []string          // these databases
	// What a database is, by its name; one that is not named is an Odoo's. "" gives no answer.
	about map[string]string
	// The rules of a login, by the folder of the socket; one that is not named has those of Debian. "" gives no answer.
	logins     map[string]string
	maps       string            // pg_ident_file_mappings
	roles      map[string]string // the answer about a role, by "folder role"; else pg
	containers string
	calls      []string
	broken     bool                 // the helper does not start
	fails      string               // this program ends with an error
	repairs    bool                 // the deploy job puts a change back that was cut off
	comments   map[string]string    // of users
	owned      map[string][2]string // who owns what was given away, which a test cannot do on its disk
	// what happens on this server when systemd starts or stops a unit
	starts, stopped func(unit string)
	unitPath        string    // where systemd looks for units; "": the usual folders
	loaded          time.Time // when systemd read its units last; zero: after everything that is there
}

func newWorld(t *testing.T) *world {
	t.Helper()
	os.Chmod(t.TempDir(), 0o755)
	root := t.TempDir()
	os.Chmod(root, 0o755)
	w := &world{t: t, units: map[string]map[string]string{}, groups: map[string]string{}, comments: map[string]string{}, owned: map[string][2]string{}, sudo: "User odoo is not allowed to run sudo on host.",
		users: map[string]string{"odoo": "4041 odoo", "other": "4042 other", "postgres": strconv.Itoa(os.Getuid()) + " postgres", "root": "0 root",
			"shiso-agent": strconv.Itoa(os.Getuid()) + " shiso-agent"},
		pg: `{"found":true,"strong":false,"databases":[["prod",true,true],["else",false,false]]}`}
	w.s = server{root: root, uid: os.Getuid(), gid: os.Getgid(), run: w.run, now: func() time.Time { return time.UnixMilli(1_800_000_000_000) }, limit: time.Minute}
	w.s.lookup = func(context.Context, string) ([]netip.Addr, error) { return nil, nil } // never the real name server
	w.s.chown = func(path string, _, uid, gid int) error {
		w.owned[path] = [2]string{strconv.Itoa(uid), strconv.Itoa(gid)}
		return nil
	}
	w.s.owner = func(path string, info fs.FileInfo) (string, string) {
		if o, ok := w.owned[path]; ok {
			return o[0], o[1]
		}
		st := info.Sys().(*syscall.Stat_t)
		return strconv.Itoa(int(st.Uid)), strconv.Itoa(int(st.Gid))
	}
	w.rest = `{"create":false,"tables":0,"lines":""}`
	w.maps = "[]"
	w.write("/proc/net/unix", "Num RefCount Protocol Flags Type St Inode Path\n"+unixSocket("/run/postgresql/.s.PGSQL.5432"))
	// the start scripts of the services that run one by itself
	w.write("/usr/bin/odoo", "#!/usr/bin/python3\n")
	w.write("/opt/odoo/odoo-bin", "#!/usr/bin/env python3\n")
	w.write("/etc/shiso-agent/helper.toml", "agent_user = \"shiso-agent\"\n")
	w.write(yesPath, yesFor(signerA).text())
	w.write("/etc/odoo/odoo.conf", "[options]\nadmin_passwd = planted-secret\ndb_password = planted-secret\ndb_name = prod\n")
	os.MkdirAll(root+"/run/postgresql", 0o755)
	if err := unix.Mknod(root+"/run/postgresql/.s.PGSQL.5432", unix.S_IFSOCK|0o777, 0); err != nil {
		t.Fatal(err)
	}
	w.service(odoo, "odoo", "/usr/bin/python3 /opt/odoo/odoo-bin -c /etc/odoo/odoo.conf")
	w.service("nginx.service", "root", "/usr/sbin/nginx -g daemon off;")
	return w
}

func (w *world) write(path, text string) {
	w.t.Helper()
	os.MkdirAll(filepath.Dir(w.s.at(path)), 0o755)
	if err := os.WriteFile(w.s.at(path), []byte(text), 0o644); err != nil {
		w.t.Fatal(err)
	}
}

func (w *world) read(path string) string {
	b, _ := os.ReadFile(w.s.at(path))
	return string(b)
}

// service is a running one. set changes its properties; the unit file is what the properties say.
func (w *world) service(name, user, command string) {
	pid := strconv.Itoa(100 + len(w.units))
	w.units[name] = map[string]string{"Id": name, "LoadState": "loaded", "ActiveState": "active", "MainPID": pid, "User": user, "Group": "",
		"SupplementaryGroups": "", "DynamicUser": "no", "AmbientCapabilities": "", "EnvironmentFiles": "", "ControlGroup": "/system.slice/" + name,
		"FragmentPath": "/etc/systemd/system/" + name, "DropInPaths": "", "ExecStartEx": execLine(command, "")}
	w.write("/etc/systemd/system/"+name, "[Service]\nUser="+user+"\nExecStart="+command+"\n")
	w.write("/proc/"+pid+"/cmdline", strings.ReplaceAll(command, " ", "\x00")+"\x00")
	w.write("/proc/"+pid+"/environ", "LANG=C\x00HOME=/x\x00")
	w.write("/sys/fs/cgroup/system.slice/"+name+"/cgroup.procs", pid+"\n")
	w.runsAs(pid, strings.Fields(w.users[user] + " " + user)[0])
}

// runsAs is what the kernel says about the user of a process, which has the group of his number.
func (w *world) runsAs(pid, uid string) {
	w.hasGroups(pid, uid, uid, uid)
}

func (w *world) stop(name string) {
	w.units[name]["MainPID"], w.units[name]["ActiveState"], w.units[name]["ControlGroup"] = "0", "inactive", ""
}

func execLine(command, flags string) string {
	return "{ path=" + strings.Fields(command)[0] + " ; argv[]=" + command + " ; flags=" + flags + " ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }"
}

func (w *world) run(_ context.Context, uid int, name string, args ...string) (string, error) {
	w.calls = append(w.calls, name+" "+strings.Join(args, " "))
	last := args[len(args)-1]
	if name == w.fails {
		return "", fmt.Errorf("%s failed", name)
	}
	switch name {
	case "systemctl":
		return w.systemctl(args)
	case "getent":
		if gid, ok := w.groups[last]; ok && args[0] == "group" {
			return fmt.Sprintf("%s:x:%s:\n", last, gid), nil
		}
		_, number := strconv.Atoi(last) // getent takes a number for a number, and answers with the name
		if f := strings.Fields(w.users[last]); args[0] == "passwd" && len(f) > 0 && number != nil {
			return fmt.Sprintf("%s:x:%s:%s:%s:/var/lib/%s:/bin/false\n", last, f[0], f[0], w.comments[last], last), nil
		}
		for _, name := range slices.Sorted(maps.Keys(w.users)) {
			if _, odd := strconv.Atoi(name); odd == nil {
				continue
			}
			if f := strings.Fields(w.users[name]); args[0] == "passwd" && f[0] == last { // by its number
				return fmt.Sprintf("%s:x:%s:%s::/var/lib/%s:/bin/false\n", name, last, last, name), nil
			}
		}
		return "", fmt.Errorf("getent: exit status 2")
	case "userdel":
		delete(w.users, last)
		delete(w.groups, last)
		delete(w.comments, last)
		return "", nil
	case "id":
		if args[0] == "-G" {
			groups := strings.Fields(w.users[last])[0]
			if strings.HasSuffix(w.users[last], " staff") {
				groups += " " + strconv.Itoa(os.Getgid())
			}
			return groups + "\n", nil
		}
		return strings.Join(strings.Fields(w.users[last])[1:], " ") + "\n", nil
	case "useradd":
		uid := strconv.Itoa(5000 + len(w.users))
		w.users[last], w.groups[last] = uid+" "+last, uid
		if i := slices.Index(args, "--comment"); i >= 0 {
			w.comments[last] = args[i+1]
		}
		return "", nil
	case "sudo":
		if w.sudo == "" {
			return "", exec.ErrNotFound
		}
		return w.sudo, nil
	case "psql":
		if w.pg == "" || uid != os.Getuid() {
			return "", fmt.Errorf("psql: no answer")
		}
		dir := args[slices.Index(args, "-h")+1]
		database := func() string {
			_, place, _ := strings.Cut(args[slices.Index(args, "-d")+1], "'")
			name, _, _ := strings.Cut(place, "' options=")
			return name
		}
		switch {
		case strings.Contains(last, "'foreign'"):
			if answer, ok := w.about[database()]; ok {
				return answered(answer)
			}
			return aboutOdoo + "\n", nil
		case strings.Contains(last, "pg_hba_file_rules"):
			if answer, ok := w.logins[dir]; ok {
				return answered(answer)
			}
			return loginsOf(peerForAll) + "\n", nil
		case strings.Contains(last, "pg_ident_file_mappings"):
			return w.maps + "\n", nil
		case strings.Contains(last, "pg_shdepend"):
			for key, answer := range w.roles {
				if in, role, _ := strings.Cut(key, " "); in == dir && strings.Contains(last, "rolname = '"+role+"'") {
					return answered(answer)
				}
			}
		}
		if last == everybodyQuery {
			_, place, _ := strings.Cut(args[slices.Index(args, "-d")+1], "'")
			name, _, _ := strings.Cut(place, "' options=")
			w.asked = append(w.asked, name)
			if answer, ok := w.inside[name]; ok && answer == "" {
				return "", fmt.Errorf("psql: no answer")
			} else if ok {
				return answer + "\n", nil
			}
			return w.rest + "\n", nil
		}
		return w.pg + "\n", nil
	case "docker":
		if args[1] == "ls" {
			return "x\n", nil
		}
		return w.containers, nil
	}
	return "", fmt.Errorf("%s: not found", name)
}

func (w *world) systemctl(args []string) (string, error) {
	switch args[0] {
	case "show":
		if !slices.Contains(args, "--") { // systemd itself
			var up unix.Timespec
			unix.ClockGettime(unix.CLOCK_MONOTONIC, &up)
			at := time.Duration(up.Nano()) + 2*time.Second
			if !w.loaded.IsZero() {
				at -= time.Since(w.loaded) + 2*time.Second
			}
			return fmt.Sprintf("UnitPath="+cmp.Or(w.unitPath, "/etc/systemd/system /run/systemd/system /usr/lib/systemd/system /nothing")+"\nUnitsLoadTimestampMonotonic=%d\n", at.Microseconds()), nil
		}
		var b strings.Builder
		want := strings.Split(strings.TrimPrefix(args[1], "--property="), ",")
		for i, unit := range args[slices.Index(args, "--")+1:] {
			if i > 0 {
				b.WriteString("\n")
			}
			props, ok := w.units[unit]
			if !ok {
				props = map[string]string{"Id": unit, "LoadState": "not-found", "ActiveState": "inactive", "MainPID": "0"}
			}
			for _, k := range want {
				v, ok := props[k]
				if !ok && k == "NeedDaemonReload" {
					v = "no" // systemd always says it
				}
				if !ok && strings.HasPrefix(k, "Exec") {
					continue // systemd prints no line for a command that is not set
				}
				for _, line := range strings.Split(v, "\n") {
					b.WriteString(k + "=" + line + "\n")
				}
			}
		}
		return b.String(), nil
	case "list-unit-files", "list-units":
		var b strings.Builder
		for name := range w.units {
			if (w.units[name]["MainPID"] != "0") == (args[0] == "list-units") {
				b.WriteString(name + " enabled enabled\n")
			}
		}
		return b.String(), nil
	case "is-active":
		if w.broken {
			return "", fmt.Errorf("systemctl: failed")
		}
	case "start":
		if unit := args[len(args)-1]; w.repairs && unit == filepath.Base(unit41) {
			w.start()
		} else if w.starts != nil {
			w.starts(unit)
		}
	case "stop":
		if w.stopped != nil {
			w.stopped(args[len(args)-1])
		}
		if unit := w.units[args[len(args)-1]]; unit != nil {
			unit["ActiveState"] = "inactive"
		}
	case "enable", "disable":
		if _, err := os.Lstat(w.s.at("/etc/systemd/system/" + args[len(args)-1])); err != nil {
			return "", err // systemd knows no such unit
		}
		link := w.s.at("/etc/systemd/system/multi-user.target.wants/" + args[len(args)-1])
		if args[0] == "disable" {
			return "", gone(os.Remove(link))
		}
		os.MkdirAll(filepath.Dir(link), 0o755)
		return "", os.Symlink("../"+args[len(args)-1], link)
	}
	return "", nil
}

const (
	aboutOdoo  = `{"odoo":true,"empty":false,"foreign":""}`
	aboutOther = `{"odoo":false,"empty":false,"foreign":""}`
	aboutEmpty = `{"odoo":false,"empty":true,"foreign":""}`
	peerForAll = `{"type":"local","database":["all"],"user_name":["all"],"auth_method":"peer","options":null,"error":null}`
)

// loginsOf is what a PostgreSQL says about who may log in: these rules, and the roles odoo, acme, clientb and postgres.
func loginsOf(rules ...string) string {
	return `{"version":160000,"stale":false,"files":["/etc/pg/pg_hba.conf","/etc/pg/pg_ident.conf"],"ident":null,"rules":[` + strings.Join(rules, ",") +
		`],"roles":[{"name":"odoo","groups":["odoo"]},{"name":"acme","groups":["acme"]},{"name":"clientb","groups":["clientb","staff"]},{"name":"postgres","groups":["postgres"]}]}`
}

func unixSocket(path string) string {
	return "0000000000000000: 00000002 00000000 00010000 0001 01  1234 " + path + "\n"
}

func answered(text string) (string, error) {
	if text == "" {
		return "", fmt.Errorf("psql: no answer")
	}
	return text + "\n", nil
}

// tree is every file and folder of the server with its content, to see that a refusal leaves nothing behind.
func (w *world) tree() string {
	var b strings.Builder
	filepath.Walk(w.s.root, func(p string, info os.FileInfo, _ error) error {
		var text []byte
		if info.Mode()&os.ModeNamedPipe == 0 {
			text, _ = os.ReadFile(p)
		}
		fmt.Fprintf(&b, "%s %v %q\n", p, info.Mode(), text)
		return nil
	})
	return b.String()
}

func argsOf(change ...string) []string {
	args := []string{"--name", "acme-prod", "--environment", "41", "--kind", "production", "--unit", odoo,
		"--repository", "git@git.example.com:acme/odoo.git", "--submodule", "git@git.example.com:OCA/server-tools.git", "--host-key", hostKey}
	for i := 0; i+1 < len(change); i += 2 {
		if at := slices.Index(args, change[i]); at >= 0 {
			args[at+1] = change[i+1]
		} else {
			args = append(args, change[i], change[i+1])
		}
	}
	return args
}

func (w *world) allow(answer string, args []string) (string, error) {
	var out bytes.Buffer
	err := w.s.allowDeploy(context.Background(), args, "shiso-agent", strings.NewReader(answer+"\n"), &out)
	return out.String(), err
}

func (w *world) mustAllow(args []string) string {
	w.t.Helper()
	out, err := w.allow("yes", args)
	if err != nil {
		w.t.Fatalf("%v\n%s", err, out)
	}
	return out
}

func (w *world) refuses(what, want string, args []string) {
	w.t.Helper()
	before := w.tree()
	out, err := w.allow("yes", args)
	if err == nil || !strings.Contains(err.Error(), want) {
		w.t.Errorf("%s: %v, want %q", what, err, want)
	}
	if strings.Contains(out, "Type yes") {
		w.t.Errorf("%s: asked before it refused", what)
	}
	if w.tree() != before {
		w.t.Errorf("%s: something was written", what)
	}
	if text := fmt.Sprint(out, err); strings.Contains(text, "planted-secret") || strings.ContainsAny(plain(text), "\x1b\x00") {
		w.t.Errorf("%s: %q", what, text)
	}
}

// Case 1: SHISO shows the arguments, and a taken-over one shows hostile ones. The refusal comes before
// anything on the server is asked, and nothing that is started talks to anybody but this server.
func TestDeployHostileArguments(t *testing.T) {
	for name, c := range map[string][3]string{
		"name with a path":     {"--name", "../acme", "--name"},
		"environment":          {"--environment", "41;x", "--environment"},
		"environment 0":        {"--environment", "0", "--environment"},
		"kind":                 {"--kind", "test", "--kind"},
		"unit with a path":     {"--unit", "/etc/shadow", "--unit"},
		"unit with an option":  {"--unit", "--root=/x.service", "--unit"},
		"unit instance":        {"--unit", "odoo@1.service", "--unit"},
		"unit with percent":    {"--unit", "%h.service", "--unit"},
		"ssh":                  {"--unit", "ssh.service", "--unit"},
		"cron":                 {"--unit", "cron.service", "--unit"},
		"systemd's own":        {"--unit", "systemd-logind.service", "--unit"},
		"SHISO's helper":       {"--unit", "shiso-agent-helper.service", "--unit"},
		"a job of SHISO's":     {"--unit", "shiso-job-backup-acme.service", "--unit"},
		"a key":                {"--approval-key", signerA, "usage"},
		"local repository":     {"--repository", "/etc", "--repository"},
		"file repository":      {"--repository", "file:///etc", "--repository"},
		"command repository":   {"--repository", "ext::sh -c x", "--repository"},
		"option as repository": {"--repository", "--upload-pack=x", "--repository"},
		"option as host":       {"--repository", "ssh://-oProxyCommand=x/y", "--repository"},
		"password in address":  {"--repository", "https://user:secret@git.example.com/a/b", "--repository"},
		"repository leaves":    {"--repository", "git@git.example.com:../../x", "--repository"},
		"submodule":            {"--submodule", "git@git.example.com:a/b\nevil", "--submodule"},
		"host key":             {"--host-key", "github.com ssh-ed25519 !!", "--host-key"},
		"host key, other type": {"--host-key", strings.Replace(hostKey, "ssh-ed25519", "ssh-rsa", 1), "--host-key"},
		"host key, pattern":    {"--host-key", strings.Replace(hostKey, "github.com", "*", 1), "--host-key"},
		"also":                 {"--also", "../x.service", "--also"},
	} {
		w := newWorld(t)
		w.refuses(name, c[2], argsOf(c[0], c[1]))
		if len(w.calls) > 0 {
			t.Errorf("%s: %v was started before the refusal", name, w.calls)
		}
	}
	for _, args := range [][]string{{}, append(argsOf(), "x"), append(argsOf(), "--url", "https://shiso")} {
		w := newWorld(t)
		w.refuses("arguments", "", args)
	}
	w := newWorld(t)
	w.mustAllow(argsOf())
	for _, call := range w.calls {
		if name, _, _ := strings.Cut(call, " "); !slices.Contains([]string{"systemctl", "getent", "id", "sudo", "psql", "useradd"}, name) {
			t.Errorf("started: %s", call)
		}
	}
}

// Case 2: the one path that the command takes from outside is the odoo.conf on the service's command line.
func TestDeployRefusesAConfigurationElsewhere(t *testing.T) {
	for _, path := range []string{"/etc/shadow", "/etc/sudoers.d/odoo", "/etc/ssh/sshd_config", "/etc/cron.d/odoo", "/etc/systemd/system/x.conf", "/usr/lib/odoo.conf",
		"/root/odoo.conf", "/boot/odoo.conf", "/etc/shiso-agent/helper.toml", "/opt/shiso/envs/42/odoo.conf", "/var/lib/shiso-deploy/42/state.json",
		"/var/lib/shiso-jobs/x", "/proc/1/environ", "/etc/odoo/../shadow", "/etc/odoo/a:b", "/etc/odoo/%h"} {
		w := newWorld(t)
		w.write(path, "[options]\ndb_name = prod\n")
		w.service(odoo, "odoo", "/usr/bin/odoo -c "+path)
		w.refuses(path, "odoo.conf", argsOf())
	}
	for name, script := range map[string]string{
		"a link":           "cd etc/odoo && mv odoo.conf real && ln -s real odoo.conf",
		"a linked folder":  "mv etc/odoo etc/real && ln -s real etc/odoo",
		"two hard links":   "ln etc/odoo/odoo.conf etc/odoo/second",
		"a pipe":           "rm etc/odoo/odoo.conf && mkfifo etc/odoo/odoo.conf",
		"a folder":         "rm etc/odoo/odoo.conf && mkdir etc/odoo/odoo.conf",
		"not Odoo's":       "echo root:x:0 >etc/odoo/odoo.conf",
		"nothing is there": "rm etc/odoo/odoo.conf",
	} {
		w := newWorld(t)
		cmd := exec.Command("sh", "-c", script)
		cmd.Dir = w.s.root
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatal(name, string(out))
		}
		_, err := w.allow("yes", argsOf())
		if err == nil || !strings.Contains(err.Error(), "odoo.conf") || w.read(list41) != "" {
			t.Errorf("%s: %v", name, err)
		}
	}
	// Links where the command makes folders: nothing is written through them.
	for _, planted := range []string{"/opt/shiso", "/opt/shiso/envs/41", "/var/lib/shiso-deploy", "/var/lib/shiso-deploy/41", "/var/lib/shiso-closed", "/etc/shiso-agent/jobs", "/etc/systemd/system/odoo-17.service.d"} {
		w := newWorld(t)
		os.MkdirAll(w.s.at("/srv/target"), 0o755)
		os.MkdirAll(filepath.Dir(w.s.at(planted)), 0o755)
		os.Symlink(w.s.at("/srv/target"), w.s.at(planted))
		w.refuses("a link at "+planted, planted, argsOf())
	}
}

// Case 3.
func TestDeployAsksAndMarksWhatChanges(t *testing.T) {
	w := newWorld(t)
	before := w.tree()
	out, err := w.allow("no", argsOf())
	if err == nil || !strings.Contains(err.Error(), "nothing was changed") || w.tree() != before {
		t.Fatalf("no: %v", err)
	}
	for _, want := range []string{odoo, "production", "/etc/odoo/odoo.conf", "prod", "git@git.example.com:acme/odoo.git", "git@git.example.com:OCA/server-tools.git", "SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU", ourPath} {
		if !strings.Contains(out, want) {
			t.Errorf("the first list does not say %s:\n%s", want, out)
		}
	}
	w.mustAllow(argsOf())
	w.units[odoo]["DropInPaths"] = dropIn17 // systemd has read it
	before = w.tree()
	out, err = w.allow("", argsOf())
	if err != nil || !strings.Contains(out, "nothing changes") || strings.Contains(out, "Type yes") || w.tree() != before {
		t.Errorf("the same again: %v\n%s", err, out)
	}
	out, err = w.allow("no", argsOf("--submodule", "git@git.example.com:OCA/web.git"))
	if err == nil || !regexp.MustCompile(`(?m)^\+ submodule .*OCA/web.git$`).MatchString(out) || !regexp.MustCompile(`(?m)^- submodule .*OCA/server-tools.git$`).MatchString(out) || strings.Contains(out, signerA) || !regexp.MustCompile(`(?m)^  code from .*acme/odoo.git$`).MatchString(out) || w.tree() != before {
		t.Errorf("one change: %v\n%s", err, out)
	}
	// A file that somebody changed is a change too, though the list is the same.
	for _, path := range []string{unit41, dropIn17} {
		text := w.read(path)
		w.write(path, text+"# x\n")
		if out, _ := w.allow("yes", argsOf()); strings.Contains(out, "nothing changes") || !strings.Contains(out, path) || w.read(path) != text {
			t.Errorf("%s was not written again:\n%s", path, out)
		}
	}
	releases := "/opt/shiso/envs/41/releases"
	if err := os.Remove(w.s.at(releases)); err != nil {
		t.Fatal(err)
	}
	if out, _ := w.allow("no", argsOf()); !strings.Contains(out, "  "+releases+"\n") {
		t.Errorf("a folder that is gone is not asked for:\n%s", out)
	}
	os.Remove(w.s.at(agentDropIn))
	if out, _ := w.allow("yes", argsOf()); !strings.Contains(out, agentDropIn) || w.read(agentDropIn) != agentDropInText {
		t.Errorf("the agent's drop-in was not written again:\n%s", out)
	}
	w.write(list41, "{}")
	if _, err := w.allow("yes", argsOf()); err == nil || !strings.Contains(err.Error(), list41) {
		t.Errorf("a broken list: %v", err)
	}
}

// Case 4: shared is allowed, said, and never together with "accept rules".
func TestDeployShared(t *testing.T) {
	staging := func(more ...string) []string {
		return append(argsOf(append([]string{"--kind", "staging"}, more...)...), "--accept-rules")
	}
	if w := newWorld(t); strings.Contains(w.mustAllow(staging()), "SHARED") {
		t.Error("alone, and called shared")
	}
	for name, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"another service, same user": {func(w *world) { w.service("odoo-dev.service", "odoo", "/usr/bin/odoo -c /etc/odoo/dev.conf") }, "odoo-dev.service"},
		"it is stopped": {func(w *world) {
			w.service("odoo-dev.service", "odoo", "/usr/bin/odoo")
			w.stop("odoo-dev.service")
		}, "odoo-dev.service"},
		"the user by its number": {func(w *world) { w.service("x.service", "4041", "/usr/bin/x"); w.users["4041"] = "4041 odoo" }, "x.service"},
		"another name of it":     {func(w *world) { w.service("x.service", "odoo2", "/usr/bin/x"); w.users["odoo2"] = "4041 odoo" }, "x.service"},
		"the role of another Odoo": {func(w *world) {
			w.write("/etc/odoo/b.conf", "[options]\ndb_user = odoo\ndb_name = b\n")
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
		}, "b.service"},
		"role owns another": {func(w *world) {
			w.pg = `{"found":true,"strong":false,"databases":[["else",true,true],["prod",true,true]]}`
		}, `"else"`},
		"member of the owner": {func(w *world) {
			w.pg = `{"found":true,"strong":false,"databases":[["else",true,false],["prod",true,true]]}`
		}, `"else"`},
		"superuser": {func(w *world) {
			w.pg = `{"found":true,"strong":true,"databases":[["else",true,false],["prod",true,true]]}`
		}, `"else"`},
		"database elsewhere": {func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_host = db.example.com\ndb_name = prod\n")
		}, "db.example.com"},
		"a link to the server": {func(w *world) {
			os.Symlink("postgresql", w.s.at("/run/pg"))
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_host = /run/pg\ndb_name = prod\n")
		}, "cannot be asked"},
		"a folder others write in": {func(w *world) { os.Chmod(w.s.at("/run/postgresql"), 0o777) }, "cannot be asked"},
		"below such a folder": {func(w *world) {
			w.folder("/srv/pg", 0o755)
			os.Rename(w.s.at("/run/postgresql/.s.PGSQL.5432"), w.s.at("/srv/pg/.s.PGSQL.5432"))
			os.Chmod(w.s.at("/srv"), 0o777)
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_host = /srv/pg\ndb_name = prod\n")
		}, "cannot be asked"},
		"the socket is a link": {func(w *world) {
			p := w.s.at("/run/postgresql/.s.PGSQL.5432")
			os.Rename(p, p+"1")
			os.Symlink(p+"1", p)
		}, "cannot be asked"},
		"listed for another":  {func(w *world) { w.other("other-41", 7, "z.service", "prod") }, "deploy-other-41"},
		"named like our job":  {func(w *world) { w.service("shiso-job-backup-x.service", "odoo", "/usr/bin/x") }, "shiso-job-backup-x"},
		"a job, then changed": {func(w *world) { w.backup("odoo-17.service", "\nExecStartPre=/bin/x\n") }, "shiso-job-backup-acme"},
		"a job of another":    {func(w *world) { w.backup("odoo-dev.service", "") }, "shiso-job-backup-acme"},
	} {
		w := newWorld(t)
		c.change(w)
		w.refuses(name, c.want, staging())
		if c.want == "cannot be asked" || c.want == "db.example.com" { // nobody can see there: refused
			w.refuses(name, c.want, argsOf())
			continue
		}
		w.refuses(name, "--accept-rules", staging())
		if out := w.mustAllow(argsOf()); !strings.Contains(out, "SHARED") || !strings.Contains(out, c.want) {
			t.Errorf("%s: not said:\n%s", name, out)
		}
	}
	// Nobody can tell: that is refused, not shown.
	w := newWorld(t)
	w.pg = ""
	w.refuses("nobody can tell", "cannot be asked", argsOf())
	// Case 14: the backup job of this environment, as a setup wrote it.
	w = newWorld(t)
	w.backup(odoo, "")
	if out := w.mustAllow(staging()); strings.Contains(out, "SHARED") {
		t.Error(out)
	}
	// What --also names is not counted.
	w = newWorld(t)
	w.service("files.service", "odoo", "/usr/bin/python3 -m http.server -d /var/lib/odoo")
	if out := w.mustAllow(staging("--also", "files.service")); !strings.Contains(out, "\n  also             files.service") {
		t.Error(out)
	}
}

// other is another environment's list, as the command wrote it.
func (w *world) other(name string, environment int64, unit, database string) {
	b, _ := json.Marshal(List{Version: 1, Name: name, Environment: environment, Kind: "production", Service: "systemd:" + unit, Also: []string{}, Conf: "/etc/odoo/z.conf",
		Databases: []string{database}, Socket: "/run/postgresql", Port: 5432, User: "other", Role: "other", Repository: "git@git.example.com:z/z.git", Submodules: []string{}, HostKeys: []string{}})
	w.write("/etc/shiso-agent/jobs/deploy-"+name+".json", string(b)+"\n")
}

func (w *world) backup(service, more string) {
	u := good()
	u.Name, u.Service = "acme", service
	w.service("shiso-job-backup-acme.service", "odoo", "/usr/local/bin/shiso-agent")
	w.stop("shiso-job-backup-acme.service")
	w.write("/etc/systemd/system/shiso-job-backup-acme.service", u.render()+more)
}

// Cases 5 and 7: what is equal to root, and what would load the package folder as root.
func TestDeployEqualToRoot(t *testing.T) {
	set := func(k, v string) func(*world) { return func(w *world) { w.units[odoo][k] = v } }
	account := func(groups string) func(*world) { return func(w *world) { w.users["odoo"] = "4041 " + groups } }
	flags := func(property, command, flags string) func(*world) { return set(property, execLine(command, flags)) }
	unitText := func(line string) func(*world) {
		return func(w *world) { w.write("/etc/systemd/system/"+odoo, w.read("/etc/systemd/system/"+odoo)+line+"\n") }
	}
	for name, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"no user":         {set("User", ""), "root"},
		"root":            {set("User", "root"), "root"},
		"root's number":   {func(w *world) { w.units[odoo]["User"] = "toor"; w.users["toor"] = "0 root" }, "root"},
		"group of docker": {account("odoo docker"), "docker"},
		"group of lxd":    {account("odoo lxd"), "lxd"},
		"group of disk":   {account("disk odoo"), "disk"},
		"group of sudo":   {account("odoo sudo"), "sudo"},
		"group of wheel":  {account("odoo wheel"), "wheel"},
		"group in unit":   {set("SupplementaryGroups", "video docker"), "docker"},
		"main group":      {set("Group", "disk"), "disk"},
		"capability":      {set("AmbientCapabilities", "cap_net_bind_service cap_sys_admin"), "cap_sys_admin"},
		"sudo right": {func(w *world) {
			w.sudo = "User odoo may run the following commands on host:\n    (root) NOPASSWD: /bin/systemctl"
		}, "sudo"},
		"sudo, no asking": {func(w *world) { w.sudo = "Matching Defaults entries for odoo on host:\n    !authenticate\n" }, "sudo"},
		"sudo is broken":  {func(w *world) { w.sudo = "sudo: parse error" }, "sudo"},
		"+":               {flags("ExecStartEx", "/usr/bin/odoo", "privileged"), "full rights"},
		"!":               {flags("ExecStartEx", "/usr/bin/odoo", "ignore-failure no-setuid"), "full rights"},
		"!!":              {flags("ExecStartEx", "/usr/bin/odoo", "ambient"), "full rights"},
		"+ before":        {set("ExecStartPreEx", execLine("/bin/x", "privileged")+"\n"+execLine("/bin/y", "")), "full rights"},
		"+ after a stop":  {flags("ExecStopPostEx", "/bin/x", "privileged"), "full rights"},
		"older systemd":   {func(w *world) { delete(w.units[odoo], "ExecStartEx") }, "systemd"},
		"in the unit":     {unitText(`Environment=PYTHONPATH=/opt/odoo`), "PYTHONPATH"},
		"in quotes":       {unitText(`Environment="A=b" "PYTHONPATH=/opt/odoo"`), "PYTHONPATH"},
		"taken away":      {unitText(`UnsetEnvironment=PYTHONPATH`), "PYTHONPATH"},
		"in the process":  {func(w *world) { w.write("/proc/100/environ", "A=b\x00PYTHONPATH=/opt/odoo\x00") }, "PYTHONPATH"},
		"in a file": {func(w *world) {
			set("EnvironmentFiles", "/etc/default/a (ignore_errors=yes)\n/etc/default/o* (ignore_errors=no)")(w)
			w.write("/etc/default/odoo", "PYTHONPATH=/x\n")
		}, "PYTHONPATH"},
		"the old setting": {func(w *world) { flags("ExecStartPreEx", "/bin/x", "")(w); unitText("PermissionsStartOnly = yes")(w) }, "PermissionsStartOnly"},
		"in a drop-in": {func(w *world) {
			set("DropInPaths", "/run/systemd/system/a.conf")(w)
			w.write("/run/systemd/system/a.conf", "[Service]\nEnvironment=PYTHONPATH=/x\n")
		}, "PYTHONPATH"},
		"in another's own": {func(w *world) { set("DropInPaths", "/etc/systemd/system/odoo-17.service.d/z.conf")(w) }, "z.conf"},
	} {
		w := newWorld(t)
		c.change(w)
		w.refuses(name, c.want, argsOf())
	}
	w := newWorld(t)
	w.units[odoo]["AmbientCapabilities"] = "cap_net_bind_service"
	w.sudo = "" // not installed
	unitText("# PYTHONPATH is not set")(w)
	w.mustAllow(argsOf())
	// Its own value, in the process too, does not stop the second run.
	w.units[odoo]["DropInPaths"] = dropIn17
	w.write("/proc/100/environ", "PYTHONPATH="+ourPath+"\x00")
	if out := w.mustAllow(argsOf()); !strings.Contains(out, "nothing changes") {
		t.Error(out)
	}
}

// Case 6.
func TestDeployRulesNeedAPerson(t *testing.T) {
	w := newWorld(t)
	w.refuses("production", "production", append(argsOf(), "--accept-rules"))
	w.service("shiso-copy-9.service", "copy9", "/usr/bin/odoo -c /etc/odoo/odoo.conf")
	w.users["copy9"] = "4049 copy9"
	delete(w.units, odoo)
	w.refuses("a staging copy", "shiso-copy-", append(argsOf("--kind", "staging", "--unit", "shiso-copy-9.service"), "--accept-rules"))
	w.mustAllow(argsOf("--kind", "staging", "--unit", "shiso-copy-9.service"))
}

// Case 15, and one environment, one service, one name.
func TestDeployAlsoAndOtherLists(t *testing.T) {
	for name, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"by its command":  {func(w *world) { w.service("x.service", "other", "/opt/odoo/odoo-bin") }, "Odoo"},
		"by its settings": {func(w *world) { w.service("x.service", "other", "/usr/bin/erp -c /etc/odoo/odoo.conf") }, "Odoo"},
		"below a script": {func(w *world) {
			w.service("x.service", "other", "/bin/sh /run.sh")
			w.write("/sys/fs/cgroup/system.slice/x.service/cgroup.procs", "102\n990\n")
			w.write("/proc/990/cmdline", "python3\x00/srv/odoo-bin\x00")
			w.runsAs("990", "4042")
		}, "Odoo"},
		"it is stopped": {func(w *world) { w.service("x.service", "other", "/bin/sh /run.sh"); w.stop("x.service") }, "not running"},
		"not there":     {func(w *world) {}, "x.service"},
		"listed":        {func(w *world) { w.service("x.service", "other", "/bin/x"); w.other("z", 7, "x.service", "z") }, "deploy-z"},
	} {
		w := newWorld(t)
		c.change(w)
		w.refuses("--also, "+name, c.want, argsOf("--also", "x.service"))
	}
	w := newWorld(t)
	w.refuses("--also itself", "--also", argsOf("--also", odoo))
	w.other("z", 41, "z.service", "z")
	w.refuses("the environment has another name", "deploy-z", argsOf())
	w = newWorld(t)
	w.other("z", 7, odoo, "z")
	w.refuses("the service has another environment", "deploy-z", argsOf())
	w = newWorld(t)
	w.other("acme-prod", 7, "z.service", "z")
	w.refuses("the name is another environment's", "acme-prod", argsOf())
}

func TestDeployDatabases(t *testing.T) {
	w := newWorld(t)
	w.write("/etc/odoo/odoo.conf", "[options]\n")
	w.pg = `{"found":true,"strong":false,"databases":[["a1",true,true],["b1",true,true],["c1",true,false]]}`
	w.mustAllow(argsOf())
	if l := w.list(); !slices.Equal(l.Databases, []string{"a1", "b1"}) || l.Role != "odoo" || l.User != "odoo" || l.Conf != "/etc/odoo/odoo.conf" {
		t.Errorf("%+v", l)
	}
	for name, c := range map[string][3]string{
		"none":        {"", `{"found":true,"strong":false,"databases":[]}`, "database"},
		"not there":   {"db_name = gone", w.pg, "gone"},
		"no role":     {"db_name = a1", `{"found":false,"strong":false,"databases":[]}`, "role"},
		"a bad name":  {"", `{"found":true,"strong":false,"databases":[["a\u001b[2K",true,true]]}`, "database"},
		"cannot tell": {"", "", "db_name"},
	} {
		w := newWorld(t)
		w.write("/etc/odoo/odoo.conf", "[options]\n"+c[0]+"\n")
		w.pg = c[1]
		w.refuses(name, c[2], argsOf())
	}
}

func (w *world) list() List {
	w.t.Helper()
	l, err := w.s.readList("acme-prod")
	if err != nil {
		w.t.Fatal(err)
	}
	return l
}

// Case 8, and what the unit may do.
func TestDeployWhatIsWritten(t *testing.T) {
	w := newWorld(t)
	w.mustAllow(argsOf())
	var lines []string
	for _, line := range strings.Split(w.read(dropIn17), "\n") {
		if line != "" && line[0] != '#' && line[0] != '[' {
			lines = append(lines, line)
		}
	}
	if !slices.Equal(lines, []string{"ConditionPathExists=!/var/lib/shiso-closed/systemd:odoo-17.service", "Environment=PYTHONPATH=" + ourPath}) {
		t.Errorf("%q", lines)
	}
	for _, call := range w.calls {
		if f := strings.Fields(call); f[0] == "systemctl" && slices.Contains([]string{"restart", "stop", "start", "try-restart"}, f[1]) && !strings.HasPrefix(f[len(f)-1], "shiso-agent") {
			t.Errorf("%s", call)
		}
	}
	for path, mode := range map[string]os.FileMode{"/var/lib/shiso-closed": 0o755, "/opt/shiso/envs/41": 0o750, "/var/lib/shiso-deploy/41": 0o700, state41: 0o600, list41: 0o644, RequestFolder("/var/lib/shiso-jobs/shiso-job-deploy-acme-prod")[len("/var/lib/shiso-jobs"):]: 0o750} {
		if info, err := os.Lstat(w.s.at(path)); err != nil || info.Mode().Perm() != mode { // case 11: nobody else reads the requests
			t.Errorf("%s: %v %v", path, info, err)
		}
	}
	if got := w.read(state41); got != `{"change":null,"current":null,"last_number":0,"version":1}`+"\n" {
		t.Errorf("state: %s", got)
	}
	unit := w.read(unit41)
	for _, line := range []string{"Description=SHISO deploy to odoo-17.service: environment 41", "ExecStart=/usr/local/bin/shiso-agent job run deploy --name acme-prod",
		"ReadWritePaths=/opt/shiso/envs/41 /var/lib/shiso-deploy/41 /var/lib/shiso-jobs/shiso-job-deploy-acme-prod /var/lib/shiso-closed", "ProtectSystem=strict", "IPAddressDeny=any", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6", "WantedBy=multi-user.target", "After=postgresql.service docker.service"} {
		if !strings.Contains(unit, "\n"+line+"\n") {
			t.Errorf("the unit does not say %s", line)
		}
	}
	for _, never := range []string{"Requires=", "BindsTo=", "PartOf=", "PropagatesStopTo="} {
		if strings.Contains(unit, never) {
			t.Error(never)
		}
	}
	conf, err := helper.ParseConfig(w.read("/etc/shiso-agent/helper.toml"))
	if err != nil || !slices.Contains(conf.AllowUnits, "shiso-job-deploy-acme-prod.service") || !slices.Contains(conf.AllowPaths, "/opt/shiso/envs/41/releases/*/code/__manifest__.py") || len(conf.AllowPaths) <= len(helper.DefaultAllowPaths) {
		t.Errorf("helper.toml: %v %v", conf, err)
	}
}

// recordOf is the record of a release, as the state repeats it.
func recordOf(name string) string {
	return `{"version":1,"name":"` + name + `","commit":"` + strings.Repeat("a", 40) + `","content_number":"` + strings.Repeat("0", 64) + `","python_number":null,"packages":[],"enterprise":null}`
}

// The number of the last order outlives a run of the command. The keys and the lowest number are the server's (yes_test.go).
func TestDeployTheLastNumber(t *testing.T) {
	number := func(w *world) string {
		var s map[string]json.RawMessage
		json.Unmarshal([]byte(w.read(state41)), &s)
		return string(s["last_number"])
	}
	put := func(w *world, n string) {
		os.WriteFile(w.s.at(state41), []byte(`{"change":null,"current":`+recordOf("r2")+`,"last_number":`+n+`,"version":1}`+"\n"), 0o600)
	}
	for name, c := range map[string]struct {
		number string
		then   []string
		want   string
	}{
		"the same command":         {"5", argsOf(), "5"},
		"the name of the database": {"5", argsOf("--submodule", "git@git.example.com:a/b"), "5"},
	} {
		w := newWorld(t)
		w.mustAllow(argsOf())
		put(w, c.number)
		w.mustAllow(c.then)
		if got := number(w); got != c.want {
			t.Errorf("%s: %s, want %s", name, got, c.want)
		}
		if !strings.Contains(w.read(state41), `"current":`+recordOf("r2")+``) {
			t.Errorf("%s: the job's own facts are gone: %s", name, w.read(state41))
		}
	}
	w := newWorld(t)
	const removed = "1800000600000" // a typed removal writes the clock and 10 minutes
	for last, want := range map[string]string{"5": removed, "0": removed, "9007199254740991": removed, "1800000900000": "1800000900000"} {
		w.mustAllow(argsOf())
		put(w, last)
		if _, err := w.remove("yes"); err != nil {
			t.Fatal(err)
		}
		if w.mustAllow(argsOf()); number(w) != want {
			t.Errorf("%s, after a remove: %s, want %s", last, number(w), want)
		}
	}
	for _, bad := range []string{"", "{}", "null", `{"last_number":null}`, `{"last_number":-1}`, `{"last_number":"5"}`, `{"last_number":5.5}`} {
		os.WriteFile(w.s.at(state41), []byte(bad), 0o600)
		w.refuses("state "+bad, "state.json", argsOf())
	}
}

type during struct {
	act  func()
	text *strings.Reader
}

func (d *during) Read(b []byte) (int, error) {
	if d.act != nil {
		d.act()
		d.act = nil
	}
	return d.text.Read(b)
}

// A deploy can run while the question waits for its answer: what it wrote stays, and one that still runs is not
// disturbed.
func TestDeployWhileTheQuestionWaits(t *testing.T) {
	w := newWorld(t)
	w.mustAllow(argsOf())
	later := `{"change":null,"current":` + recordOf("r2") + `,"last_number":9,"version":1}` + "\n"
	answer := func(act func()) error {
		return w.s.allowDeploy(context.Background(), argsOf("--submodule", "git@git.example.com:a/b"), "shiso-agent", &during{act, strings.NewReader("yes\n")}, &bytes.Buffer{})
	}
	if err := answer(func() { os.WriteFile(w.s.at(state41), []byte(later), 0o600) }); err != nil || w.read(state41) != later {
		t.Errorf("%v: %s", err, w.read(state41))
	}
	was := w.list()
	w.units["shiso-job-deploy-acme-prod.service"] = map[string]string{"Id": "shiso-job-deploy-acme-prod.service", "LoadState": "loaded", "ActiveState": "inactive", "MainPID": "0"}
	err := w.s.allowDeploy(context.Background(), argsOf(), "shiso-agent", &during{func() { w.units["shiso-job-deploy-acme-prod.service"]["ActiveState"] = "active" }, strings.NewReader("yes\n")}, &bytes.Buffer{})
	if err == nil || !strings.Contains(err.Error(), "running") || w.list().text() != was.text() {
		t.Errorf("a run that began meanwhile: %v", err)
	}
}

func (w *world) remove(answer string) (string, error) {
	var out bytes.Buffer
	err := w.s.removeDeploy(context.Background(), []string{"--name", "acme-prod"}, strings.NewReader(answer+"\n"), &out)
	return out.String(), err
}

// deployed is the state while a release runs that was deployed here.
func (w *world) deployed() {
	os.WriteFile(w.s.at(state41), []byte(`{"change":null,"current":`+recordOf("r2")+`,"last_number":7,"version":1}`+"\n"), 0o600)
}

// Case 9: the job believes only a list that nobody but root can have written.
func TestDeployTheJobReadsItsList(t *testing.T) {
	run := func(w *world) (int, string) {
		var out bytes.Buffer
		before := w.tree()
		code := w.s.runDeploy([]string{"--name", "acme-prod"}, &out)
		if w.tree() != before {
			t.Error("the job changed something")
		}
		return code, out.String()
	}
	w := newWorld(t)
	w.mustAllow(argsOf())
	if code, out := run(w); code != 0 || out != `{"v":1,"event":"done"}`+"\n" {
		t.Errorf("%d %s", code, out)
	}
	path := w.s.at(list41)
	was := w.read(list41)
	for name, change := range map[string]func(){
		"others can write":   func() { os.Chmod(path, 0o666) },
		"the group can":      func() { os.Chmod(path, 0o664) },
		"a link":             func() { os.Rename(path, path+".x"); os.Symlink(path+".x", path) },
		"a hard link":        func() { os.Link(path, path+".y") },
		"a folder":           func() { os.Remove(path); os.Mkdir(path, 0o755) },
		"gone":               func() { os.Remove(path) },
		"open folder":        func() { os.Chmod(filepath.Dir(path), 0o777) },
		"empty":              func() { os.WriteFile(path, nil, 0o644) },
		"a field is missing": func() { os.WriteFile(path, []byte(strings.Replace(was, `"accepts_rules":false,`, "", 1)), 0o644) },
		"a field is unknown": func() { os.WriteFile(path, []byte(strings.Replace(was, `{"version"`, `{"x":1,"version"`, 1)), 0o644) },
		"a field twice": func() {
			os.WriteFile(path, []byte(strings.Replace(was, `{"version"`, `{"kind":"staging","version"`, 1)), 0o644)
		},
		"another name": func() {
			os.WriteFile(path, []byte(strings.Replace(was, `"name":"acme-prod"`, `"name":"other"`, 1)), 0o644)
		},
		"a bad value": func() { os.WriteFile(path, []byte(strings.Replace(was, `"production"`, `"none"`, 1)), 0o644) },
	} {
		change()
		if code, out := run(w); code == 0 || out != `{"v":1,"event":"failed","error":"bad_list"}`+"\n" {
			t.Errorf("%s: %d %s", name, code, out)
		}
		os.Chmod(filepath.Dir(path), 0o755)
		os.RemoveAll(path)
		os.RemoveAll(path + ".x")
		os.RemoveAll(path + ".y")
		os.WriteFile(path, []byte(was), 0o644)
	}
	w.s.uid++
	if code, _ := run(w); code == 0 {
		t.Error("a list that is not root's")
	}
	w.s.uid--
	if code := w.s.runDeploy([]string{"--name", "../x"}, &bytes.Buffer{}); code == 0 {
		t.Error("a name with a path")
	}
}

// Case 13.
func TestDeployRemove(t *testing.T) {
	w := newWorld(t)
	w.mustAllow(argsOf())
	w.deployed()
	before := w.tree()
	if _, err := w.remove("no"); err == nil || w.tree() != before {
		t.Errorf("no: %v", err)
	}
	w.write("/var/lib/shiso-closed/systemd:"+odoo, "")
	if _, err := w.remove("yes"); err == nil || !strings.Contains(err.Error(), "/var/lib/shiso-closed/systemd:"+odoo) {
		t.Errorf("Odoo is closed by an unfinished run: %v", err)
	}
	os.Remove(w.s.at("/var/lib/shiso-closed/systemd:" + odoo))
	out, err := w.remove("yes")
	if err != nil {
		t.Fatal(err, out)
	}
	for _, path := range []string{unit41, list41, "/etc/systemd/system/multi-user.target.wants/" + filepath.Base(unit41), "/var/lib/shiso-jobs/shiso-job-deploy-acme-prod"} {
		if _, err := os.Lstat(w.s.at(path)); err == nil {
			t.Errorf("%s is still there", path)
		}
	}
	if text := w.read(dropIn17); strings.Contains(text, "ConditionPathExists") || !strings.Contains(text, "\nEnvironment=PYTHONPATH="+ourPath+"\n") {
		t.Errorf("drop-in: %s", text)
	}
	for _, stays := range []string{"/opt/shiso/envs/41", dropIn17, "/etc/odoo/odoo.conf"} {
		if _, err := os.Lstat(w.s.at(stays)); err != nil || !strings.Contains(out, stays) {
			t.Errorf("%s: %v, or not named:\n%s", stays, err, out)
		}
	}
	if text := w.read("/etc/shiso-agent/helper.toml"); strings.Contains(text, "shiso-job-deploy") {
		t.Error(text)
	}
	// The helper does not come back: the command says so, and can be run again.
	w.mustAllow(argsOf())
	w.broken = true
	if _, err := w.remove("yes"); err == nil {
		t.Error("the helper did not start, and nobody said so")
	}
	w.broken = false
	if out, err := w.remove("yes"); err != nil || w.read(list41) != "" {
		t.Errorf("run again: %v\n%s", err, out)
	}
	if _, err := w.remove("yes"); err == nil {
		t.Error("removed twice")
	}
	w.mustAllow(argsOf())
	w.write("/etc/shiso-agent/jobs/restore-acme.json", `{"service":"systemd:odoo-17.service","x":1}`)
	if _, err := w.remove("yes"); err != nil || !strings.Contains(w.read(dropIn17), "ConditionPathExists") {
		t.Errorf("another job still needs the line: %v %s", err, w.read(dropIn17))
	}
}

// The backup's command beside a deploy job, whose unit names no folder.
func TestBackupFolderBesideADeployJob(t *testing.T) {
	was := here
	defer func() { here = was }()
	w := newWorld(t)
	w.mustAllow(argsOf())
	here = w.s
	if jobs := here.installed(); len(jobs) != 7 || slices.ContainsFunc(jobs, func(j installedJob) bool { return j.folder != "" }) { // the deploy, the facts and its question about modules, the fetch, the place, the check and the copy
		t.Fatalf("%+v", jobs)
	}
	u := good()
	u.Folder = "/var/backups/new"
	if err := here.checkFolder(u, "1", "1"); err != nil {
		t.Error(err)
	}
	u.Folder = "/opt/shiso/envs/41/x"
	if err := here.checkFolder(u, "1", "1"); err == nil {
		t.Error("a backup folder below the code of an environment")
	}
	var out bytes.Buffer
	if list(&out); !strings.HasSuffix(out.String(), "\nshiso-job-deploy-acme-prod  SHISO deploy to odoo-17.service: environment 41\nshiso-job-facts-e41  SHISO facts for environment 41\nshiso-job-facts-pending-e41  SHISO waiting modules for environment 41\nshiso-job-fetch-e41  SHISO fetch for environment 41\nshiso-job-place-e41  SHISO place for environment 41\nshiso-job-try-copy-e41  SHISO database copy for environment 41\nshiso-job-try-e41  SHISO try for environment 41\n") {
		t.Error(out.String())
	}
}

// The code is for root and the group of the Odoo service alone, also in a folder that an earlier setup left open.
func TestDeployClosesTheCodeToOtherUsers(t *testing.T) {
	const envFolder = "/opt/shiso/envs/41"
	w := newWorld(t)
	out := w.mustAllow(argsOf())
	if got := w.owned[envFolder]; got != [2]string{strconv.Itoa(os.Getuid()), "4041"} {
		t.Errorf("owner: %v of %v", got, w.owned)
	}
	if !strings.Contains(out, "group number 4041") {
		t.Errorf("the group is not said: %s", out)
	}
	if unit := w.read("/etc/systemd/system/shiso-job-place-e41.service"); !strings.Contains(unit, "ExecStartPre=+/usr/local/bin/shiso-agent job run place --environment 41 --group 4041\n") {
		t.Errorf("unit: %s", unit)
	}
	os.Chmod(w.s.at(envFolder), 0o755)
	w.mustAllow(argsOf())
	if info, err := os.Lstat(w.s.at(envFolder)); err != nil || info.Mode().Perm() != 0o750 {
		t.Errorf("not closed again: %v %v", info, err)
	}
	if out := w.mustAllow(argsOf()); !strings.Contains(out, "nothing changes") {
		t.Errorf("again: %s", out)
	}
	w.units[odoo]["Group"], w.groups["web"] = "web", "4077"
	w.mustAllow(argsOf())
	if got := w.owned[envFolder][1]; got != "4077" {
		t.Errorf("Group= of the unit: %s", got)
	}
}
