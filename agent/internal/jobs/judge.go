package jobs

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/discover"
	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// This file decides two things about an Odoo of this server. The command, a check and the start of every run
// ask it, because things change after the command ran.
//
//   - Equal to root: code deployed here could take over the server. Always refused.
//   - Shared: code deployed here could reach another environment. Such a deploy needs a person with the code.
//     What cannot be found out counts as shared.

// properties are what systemd says about a unit; a property can come more than once.
type properties map[string][]string

func (p properties) one(key string) string { return strings.Join(p[key], " ") }

// Every command of a unit, with its flags: the properties without Ex leave out "+", "!" and "!!".
var commands = []string{"ExecConditionEx", "ExecStartPreEx", "ExecStartEx", "ExecStartPostEx", "ExecReloadEx", "ExecStopEx", "ExecStopPostEx"}

var asked = "Id,LoadState,ActiveState,MainPID,User,Group,SupplementaryGroups,DynamicUser,AmbientCapabilities,EnvironmentFiles,FragmentPath,DropInPaths,NeedDaemonReload,ControlGroup," + strings.Join(commands, ",")

// units asks systemd about several services at once.
func (s server) units(ctx context.Context, names ...string) ([]properties, error) {
	text, err := s.systemctl(ctx, append([]string{"show", "--property=" + asked, "--"}, names...)...)
	if err != nil {
		return nil, err
	}
	var all []properties
	for _, block := range strings.Split(strings.TrimRight(text, "\n"), "\n\n") {
		p := properties{}
		for _, line := range strings.Split(block, "\n") {
			if k, v, ok := strings.Cut(line, "="); ok {
				p[k] = append(p[k], v)
			}
		}
		all = append(all, p)
	}
	if len(all) != len(names) {
		return nil, fmt.Errorf("systemd answered for %d of %d services", len(all), len(names))
	}
	return all, nil
}

// everyService are the names of all services, running or not. A template gets a name of ours for its instance.
func (s server) everyService(ctx context.Context) ([]string, error) {
	seen := map[string]bool{}
	for _, what := range [][]string{{"list-unit-files"}, {"list-units", "--all"}} {
		text, err := s.systemctl(ctx, append(what, "--type=service", "--no-legend", "--plain", "--no-pager", "--full")...)
		if err != nil {
			return nil, err
		}
		for _, line := range strings.Split(text, "\n") {
			if f := strings.Fields(line); len(f) > 0 && strings.HasSuffix(f[0], ".service") {
				seen[strings.Replace(f[0], "@.service", "@shiso.service", 1)] = true
			}
		}
	}
	var names []string
	for name := range seen {
		names = append(names, name)
	}
	slices.Sort(names)
	return names, nil
}

type accountOf struct {
	name, uid, gid, comment, home string
}

// account looks a user up by name or number.
func (s server) account(ctx context.Context, name string) (accountOf, error) {
	text, err := s.run(ctx, 0, "getent", "passwd", "--", name)
	f := strings.Split(strings.TrimSpace(text), ":")
	if err != nil || len(f) != 7 {
		return accountOf{}, fmt.Errorf("there is no user %q", name)
	}
	return accountOf{name: f[0], uid: f[2], gid: f[3], comment: f[4], home: f[5]}, nil
}

// checkConf: where an odoo.conf may be. A deploy writes this file as root, and its place comes from the command
// line of a process of Odoo's user.
func checkConf(path string) error {
	if err := checkPath("odoo.conf", path); err != nil {
		return err
	}
	for _, closed := range []string{"/etc/shadow", "/etc/gshadow", "/etc/passwd", "/etc/group", "/etc/sudoers", "/etc/sudoers.d", "/etc/ssh", "/etc/pam.d", "/etc/security", "/etc/profile.d", "/etc/ld.so.conf.d",
		"/etc/systemd", "/etc/cron.d", "/etc/cron.daily", "/etc/cron.hourly", "/etc/cron.monthly", "/etc/cron.weekly", "/etc/crontab", "/etc/init.d", "/etc/shiso-agent",
		"/usr", "/bin", "/sbin", "/lib", "/lib64", "/root", "/boot", "/dev", "/proc", "/sys", "/run", "/var/run", "/var/spool",
		"/opt/shiso", stateDir, requestDir, helper.ClosedDir, "/var/lib/shiso-agent"} {
		if inside(path, closed) {
			return fmt.Errorf("odoo.conf is %s: SHISO changes nothing in %s. Move the file, for example to /etc/odoo", path, closed)
		}
	}
	return nil
}

// readConf reads the odoo.conf: a file that has this one name, reached without a link. It has an end: a folder on the
// way can be on a disk that does not answer.
func (s server) readConf(path string) ([]byte, error) {
	return within(readLimit, func() ([]byte, error) { return s.readConfNow(path) })
}

func (s server) readConfNow(path string) ([]byte, error) {
	if err := checkConf(path); err != nil {
		return nil, err
	}
	for at := path; at != "/"; at = filepath.Dir(at) {
		info, err := os.Lstat(s.at(at))
		if err != nil {
			return nil, fmt.Errorf("the odoo.conf %s: %w", path, err)
		}
		if at == path && (!info.Mode().IsRegular() || info.Sys().(*syscall.Stat_t).Nlink != 1) || at != path && !info.IsDir() {
			return nil, fmt.Errorf("the odoo.conf %s: %s is a link, has a second name or is not a file. Name the file itself in the service's -c", path, at)
		}
	}
	text, st, err := s.readSmall(path, unix.O_NOFOLLOW)
	if err != nil {
		return nil, fmt.Errorf("the odoo.conf %s: %w", path, err)
	}
	if st.Nlink != 1 || !isOdooConf(text) {
		return nil, fmt.Errorf("%s is not an odoo.conf: it has no [options], or a second name", path)
	}
	if err := discover.CheckOptions(text); err != nil {
		return nil, fmt.Errorf("the odoo.conf %s: %w", path, err)
	}
	return text, nil
}

var optionsLine = regexp.MustCompile(`(?m)^\[options\]`)

func isOdooConf(text []byte) bool { return optionsLine.Match(text) }

var commandLine = regexp.MustCompile(`argv\[\]=(.*?) ; flags=`)

// startLines are the commands with which a unit starts, as root wrote them.
func startLines(p properties) (lines [][]string) {
	for _, line := range p["ExecStartEx"] {
		if m := commandLine.FindStringSubmatch(line); m != nil && strings.TrimSpace(m[1]) != "" {
			lines = append(lines, strings.Fields(m[1]))
		}
	}
	return lines
}

// process is one that runs in a unit.
type process struct {
	pid  string
	uids []string // the user it was started as, the one it acts as, and two it can become again
	argv []string
	gids []string // its groups, which it keeps also when the user database takes one away
}

// running are the processes of a unit, also those in groups below its own. One that ends meanwhile is left out;
// anything else that the kernel does not tell is an error.
func (s server) running(p properties) (all []process, err error) {
	pids := map[string]bool{}
	if group := p.one("ControlGroup"); group != "" {
		err = filepath.WalkDir(s.at("/sys/fs/cgroup"+group), func(path string, d fs.DirEntry, err error) error {
			var text []byte
			if err == nil && d.Name() == "cgroup.procs" {
				text, _, err = s.readSmall(strings.TrimPrefix(path, s.root), 0)
			}
			for _, pid := range strings.Fields(string(text)) {
				pids[pid] = true
			}
			return ended(err)
		})
	}
	if main := p.one("MainPID"); err == nil && main != "" && main != "0" && !pids[main] {
		if _, gone := os.Lstat(s.at("/proc/" + main)); gone == nil {
			err = fmt.Errorf("the processes of %s cannot be seen in /sys/fs/cgroup", p.one("Id"))
		}
	}
	kept, tooMuch := 0, false
	for _, pid := range slices.Sorted(maps.Keys(pids)) {
		status, _, err1 := s.readSmall("/proc/"+pid+"/status", 0)
		argv, _, err2 := s.readSmall("/proc/"+pid+"/cmdline", 0)
		if failed := errors.Join(ended(err1), ended(err2)); failed != nil || err1 != nil || err2 != nil {
			err = errors.Join(err, failed)
			// A command line that is not read, which its user chooses, takes nothing from its user and groups.
			if err1 != nil || ended(err2) == nil {
				continue
			}
		}
		if kept += len(argv); kept > keptMax {
			if !tooMuch {
				tooMuch = true
				err = errors.Join(err, fmt.Errorf("the command lines of its processes are more than %d MB together", keptMax>>20))
			}
			argv = nil
		}
		m := uidLine.FindSubmatch(status)
		if m == nil {
			return nil, fmt.Errorf("the user of a process of %s cannot be read", p.one("Id"))
		}
		var gids []string
		for _, g := range gidLines.FindAllSubmatch(status, -1) {
			gids = append(gids, strings.Fields(string(g[1]))...)
		}
		all = append(all, process{pid, strings.Fields(string(m[1])), strings.Split(strings.TrimRight(string(argv), "\x00"), "\x00"), gids})
	}
	return all, err
}

var (
	uidLine  = regexp.MustCompile(`(?m)^Uid:([\t 0-9]+)$`)
	gidLines = regexp.MustCompile(`(?m)^(?:Gid|Groups):([\t 0-9]*)$`)
)

// ended drops the errors that mean that a process or a group is gone.
func ended(err error) error {
	if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ESRCH) || errors.Is(err, syscall.ENODEV) {
		return nil
	}
	return err
}

// startsOdoo: the program is called like Odoo, or it is an interpreter whose script or module is. A folder of
// Odoo's among the other arguments says nothing: a web server has that too.
func startsOdoo(argv []string) bool {
	named := func(arg string) bool {
		base := strings.ToLower(filepath.Base(arg))
		return strings.HasPrefix(base, "odoo") || strings.HasPrefix(base, "openerp")
	}
	for i, arg := range argv {
		if strings.HasSuffix(arg, ".conf") {
			continue // a settings file is often called odoo.conf, whatever reads it
		}
		if i > 0 && argv[i-1] == "-m" || i == 0 || !strings.HasPrefix(arg, "-") {
			if named(arg) {
				return true
			}
			if i > 0 {
				return false // the script or the module
			}
		}
	}
	return false
}

// Programs that start another one as somebody else.
var switchers = []string{"su", "sudo", "runuser", "setpriv", "start-stop-daemon", "chpst", "gosu", "su-exec", "doas"}

// anOdoo is one that runs in a unit, or that the unit starts.
type anOdoo struct {
	odooSettings
	unknown string // why nobody can tell how it logs in, "" when it is known
	environ string
}

// odoosOf are all Odoos of a unit. The line that starts the unit counts beside its processes, because it says how
// the next one logs in; what it leaves open says nothing when an Odoo runs there and is known.
func (s server) odoosOf(ctx context.Context, p properties, running []process, unitUser string) (all []anOdoo) {
	workers, kept := false, 0
	tooMuch := []anOdoo{{unknown: fmt.Sprintf("the variables and settings of its processes are more than %d MB together", keptMax>>20)}}
	for _, r := range running {
		if strings.HasPrefix(r.argv[0], "odoo: ") { // a worker's title; the process that started it says more
			workers = true
			continue
		}
		who, err := s.account(ctx, r.uids[1])
		if err != nil {
			who = accountOf{}
		}
		if o, size, is := s.odooOf(r.argv, who.name); is {
			environ, _, err := s.readSmall("/proc/"+r.pid+"/environ", 0)
			if kept += size + len(environ); kept > keptMax {
				return tooMuch
			}
			o.environ = string(environ)
			if m := loginInEnviron.FindStringSubmatch(o.environ); m != nil {
				o.unknown = "it has " + m[1]
			} else if ended(err) != nil {
				o.unknown = "its variables cannot be read"
			}
			all = append(all, o)
		}
	}
	for _, argv := range startLines(p) {
		o, size, is := s.odooOf(argv, unitUser)
		if kept += size; kept > keptMax {
			return tooMuch
		}
		if slices.Contains(switchers, filepath.Base(argv[0])) && anyOdoo.MatchString(strings.Join(argv, " ")) {
			is, o.unknown = true, "it is started as another user"
		}
		if !is {
			continue
		}
		if lines, err := s.unitLines(p, ""); err != nil {
			o.unknown = err.Error()
		} else if i := slices.IndexFunc(lines, func(l unitLine) bool { return loginVariable.MatchString(l.text) }); i >= 0 {
			o.unknown = "it has " + loginVariable.FindString(lines[i].text)
		}
		if o.unknown == "" || len(all) == 0 {
			all = append(all, o)
		}
	}
	if workers && len(all) == 0 {
		all = append(all, anOdoo{unknown: "only its workers are seen"})
	}
	return all
}

var anyOdoo = regexp.MustCompile(`(?i)odoo|openerp`)

// odooOf says whether a command line is one of an Odoo, and gives its settings when they can be read. They keep the
// text of the whole file in memory: size bytes.
func (s server) odooOf(argv []string, user string) (o anOdoo, size int, is bool) {
	path := configPath(argv)
	var text []byte
	if path != "" {
		text, _, _ = s.readSmall(path, 0)
	}
	if !isOdooConf(text) {
		return anOdoo{unknown: "its odoo.conf cannot be read"}, 0, startsOdoo(argv)
	}
	set, err := readSettings(argv, text, user, "")
	if err == nil {
		err = discover.CheckOptions(text)
	}
	switch {
	case err != nil:
		return anOdoo{unknown: err.Error()}, 0, true
	case set.Role == "":
		return anOdoo{unknown: "its user has no name"}, 0, true
	}
	return anOdoo{odooSettings: set}, len(text), true
}

// Odoo takes its database and its role from these variables too: before odoo.conf or after it, depending on its version.
const loginVariables = `PG(?:USER|HOST|HOSTADDR|PORT|DATABASE|SERVICE)`

var (
	loginVariable  = regexp.MustCompile(`\b` + loginVariables + `\b`)
	loginInEnviron = regexp.MustCompile(`(?:^|\x00)(` + loginVariables + `)=`)
)

// Whoever is in one of these groups can become root.
var rootGroups = []string{"root", "docker", "lxd", "incus-admin", "disk", "sudo", "wheel", "admin"}

var fullRights = regexp.MustCompile(`; flags=[^;]*\b(privileged|no-setuid|ambient)\b`)

// equalToRoot is an error when code of this service could take over the server, or would be loaded as root.
func (s server) equalToRoot(ctx context.Context, unit string, p properties, who accountOf) error {
	if who.uid == "0" {
		return fmt.Errorf("%s runs as root: give the service a user of its own first", unit)
	}
	text, err := s.run(ctx, 0, "id", "-Gn", "--", who.name)
	if err != nil {
		return err
	}
	for _, group := range append(strings.Fields(text), append(strings.Fields(p.one("SupplementaryGroups")), p.one("Group"))...) {
		if g, err := strconv.Atoi(group); err == nil {
			line, err := s.run(ctx, 0, "getent", "group", "--", strconv.Itoa(g))
			if err != nil {
				return err
			}
			group, _, _ = strings.Cut(line, ":")
		}
		if slices.Contains(rootGroups, group) {
			return fmt.Errorf("%s is in the group %s, which is as good as root", unit, group)
		}
	}
	for _, c := range strings.Fields(p.one("AmbientCapabilities")) {
		if c != "cap_net_bind_service" {
			return fmt.Errorf("%s has the added right %s (AmbientCapabilities)", unit, c)
		}
	}
	// "Not allowed" ends with an error in some versions of sudo.
	switch text, err := s.run(ctx, 0, "sudo", "-n", "-l", "-U", who.name); {
	case errors.Is(err, exec.ErrNotFound) || strings.Contains(fmt.Sprint(text, err), "not allowed to run sudo"):
	case err != nil || strings.Contains(text, "NOPASSWD") || strings.Contains(text, "!authenticate") || !strings.Contains(text, "may run the following"):
		return fmt.Errorf("the user %s has rights through sudo without a password, or they cannot be read (sudo -l -U %s)", who.name, who.name)
	}
	if len(p["ExecStartEx"]) == 0 {
		return fmt.Errorf("this systemd does not say with which rights %s is started: version 247 or later is needed", unit)
	}
	for _, c := range commands {
		for _, line := range p[c] {
			if fullRights.MatchString(line) {
				return fmt.Errorf("a command of %s is started with full rights (+, ! or !! in %s): it would load the packages of a release as root", unit, strings.TrimSuffix(c, "Ex"))
			}
		}
	}
	return nil
}

type unitLine struct{ file, text string }

// unitLines are the lines of a unit's own files, its drop-ins but one, and its files with variables, without comments.
func (s server) unitLines(p properties, but string) (lines []unitLine, err error) {
	files, _, err := s.ofUnit(p)
	if err != nil {
		return nil, err
	}
	for _, f := range files {
		if f == but {
			continue
		}
		text, _, err := s.readSmall(f, 0)
		if err != nil {
			if shownFile(f) != f { // the error names it too
				err = errors.New("it cannot be opened, or is too large")
			}
			return nil, fmt.Errorf("%s, a file of %s, cannot be read: %w", shownFile(f), p.one("Id"), err)
		}
		for _, line := range strings.Split(string(text), "\n") {
			if line = strings.TrimSpace(line); line != "" && line[0] != '#' && line[0] != ';' {
				lines = append(lines, unitLine{f, line})
			}
		}
	}
	return lines, nil
}

// variables gives the PYTHONPATH that the administrator set. It is an error when that one cannot be kept beside ours, and
// when the service has variables that say another database or role than its odoo.conf.
func (s server) variables(l List, p properties, who accountOf) (own string, err error) {
	lines, err := s.unitLines(p, dropInPath(l.systemd()))
	if err != nil {
		return "", err
	}
	others := false
	for _, c := range commands {
		others = others || c != "ExecStartEx" && len(p[c]) > 0
	}
	login := func(name string) (string, error) {
		return "", fmt.Errorf("%s has the variable %s: SHISO reads the database and its role from odoo.conf only. Take it away and set db_name, db_user, db_host or db_port there", l.systemd(), name)
	}
	for _, line := range lines {
		// systemd shows this old setting nowhere: every command but the start line then runs as root.
		if k, v, _ := strings.Cut(line.text, "="); strings.TrimSpace(k) == "PermissionsStartOnly" && others && !slices.Contains([]string{"no", "false", "0", "off", "n", "f"}, strings.ToLower(strings.TrimSpace(v))) {
			return "", fmt.Errorf("%s has PermissionsStartOnly in %s: its other commands run as root and would load the packages of a release", l.systemd(), line.file)
		}
		if name := loginVariable.FindString(line.text); name != "" {
			return login(name)
		}
	}
	environ, _, err := s.readSmall("/proc/"+p.one("MainPID")+"/environ", 0)
	if err != nil {
		return "", err
	}
	if m := loginInEnviron.FindSubmatch(environ); m != nil {
		return login(string(m[1]))
	}
	return s.pythonPathOf(l, p, lines, string(environ), who)
}

// accountOfUnit is the user that systemd runs a unit as; without one it can take its name from the unit. Two names can
// have one number, so users are compared by number. known keeps the answers.
func (s server) accountOfUnit(ctx context.Context, p properties, known map[string]accountOf) accountOf {
	user := p.one("User")
	if user == "" && p.one("DynamicUser") == "yes" {
		user = strings.TrimSuffix(p.one("Id"), ".service")
	} else if user == "" {
		user = "root"
	}
	if a, seen := known[user]; seen {
		return a
	}
	a, err := s.account(ctx, user)
	if err != nil {
		a = accountOf{name: user} // a user that is not there runs nothing
	}
	known[user] = a
	return a
}

// reached is one thing of another environment that the code of this one can reach.
type reached struct {
	what string // service:<unit>, database:<name>, or unknown
	text string
	// lines help against it, and are for an administrator at the server: they are never sent to SHISO.
	lines string
	// beyond is what belongs to no Odoo, or what nobody can look at: it refuses the deploy, unless the server's
	// administrator allowed it. nil: it is only shown, and a deploy needs a person with the code.
	beyond *finding
}

// sharedWith names whoever else the code of this service can reach.
func (s server) sharedWith(ctx context.Context, l List, who accountOf, outside []reached) ([]reached, error) {
	shared := outside
	names, err := s.everyService(ctx)
	if err != nil {
		return nil, err
	}
	all, err := s.units(ctx, names...)
	if err != nil {
		return nil, err
	}
	accounts := map[string]accountOf{who.name: who, who.uid: who}
	for _, p := range all {
		unit := p.one("Id")
		other := s.accountOfUnit(ctx, p, accounts)
		// The unit counts here, and not what runs in it: one job of cron's that runs as Odoo's user gives nobody root's rights.
		if unit != l.systemd() && p.one("LoadState") == "loaded" && other.uid == who.uid {
			if err := s.equalToRoot(ctx, unit, p, other); err != nil {
				return nil, fmt.Errorf("%w. It runs as the user of %s, so code that is deployed here could get there", err, l.systemd())
			}
		}
		if slices.Contains(l.Also, unit) {
			continue
		}
		running, err := s.running(p)
		if err != nil {
			shared = append(shared, reached{what: "service:" + unit, text: fmt.Sprintf("%s: nobody can say as whom it runs: %v", unit, err)})
			continue
		}
		if unit == l.systemd() || p.one("LoadState") != "loaded" && len(running) == 0 {
			continue
		}
		// Below a manager, an init script or sudo the unit says root, and the processes say who it is.
		if other.uid == who.uid || slices.ContainsFunc(running, func(r process) bool { return slices.Contains(r.uids, who.uid) }) {
			if !s.ownBackup(unit, l.systemd(), p) && !s.ownJob(unit, l.Environment, p) {
				shared = append(shared, reached{what: "service:" + unit, text: fmt.Sprintf("%s runs as the same user %s", unit, who.name)})
			}
			continue
		}
		odoos := s.odoosOf(ctx, p, running, other.name)
		why := s.reachedAsOdoo(l, odoos)
		if why == "" && len(odoos) > 0 {
			why = s.loadsCodeOf(who, p, running)
		}
		if why != "" {
			shared = append(shared, reached{what: "service:" + unit, text: unit + " " + why})
		}
	}
	lists, err := s.lists()
	if err != nil {
		return nil, err
	}
	for _, other := range lists {
		for _, d := range other.Databases {
			if other.Environment != l.Environment && other.Socket == l.Socket && other.Port == l.Port && slices.Contains(l.Databases, d) {
				shared = append(shared, reached{what: "service:" + other.systemd(), text: fmt.Sprintf("the database %s is on the list of %s too", d, other.unitName())})
			}
		}
	}
	return shared, nil
}

// reachedAsOdoo says why the code of l can reach one of these Odoos, "" when it cannot.
func (s server) reachedAsOdoo(l List, odoos []anOdoo) string {
	for _, o := range odoos {
		switch {
		case strings.Contains(o.environ, l.folder()+"/"):
			return "still loads the packages of this environment: restart it"
		case o.unknown != "":
			return "is an Odoo, and nobody can say with which database role: " + o.unknown
		case s.logsInAs(l, o):
			return sameRole + l.Role
		}
	}
	return ""
}

const sameRole = "logs in to PostgreSQL as the same role "

// logsInAs: this Odoo is let in to the PostgreSQL of l as its role.
func (s server) logsInAs(l List, o anOdoo) bool {
	return o.unknown == "" && o.Role == l.Role && s.oneServer(l, o.odooSettings)
}

// sameRoleElsewhere names the Odoos of other users that log in as the role of set, and the services of other users that
// cannot be seen in full or hold an Odoo that cannot be read: each may use the role. "" when there is none.
func (s server) sameRoleElsewhere(ctx context.Context, service string, who accountOf, set odooSettings) (string, error) {
	names, err := s.everyService(ctx)
	if err != nil {
		return "", err
	}
	all, err := s.units(ctx, names...)
	if err != nil {
		return "", err
	}
	var found strings.Builder
	l := List{Role: set.Role, Socket: set.Socket, Port: set.Port}
	accounts := map[string]accountOf{who.name: who, who.uid: who}
	for _, p := range all {
		unit, other := p.one("Id"), s.accountOfUnit(ctx, p, accounts)
		if unit == service || other.uid == who.uid {
			continue
		}
		running, err := s.running(p)
		if err != nil {
			fmt.Fprintf(&found, "  %s: nobody can say as whom it runs: %v\n", unit, err)
			continue
		}
		if p.one("LoadState") != "loaded" && len(running) == 0 {
			continue
		}
		// A unit of root's can run this user's processes beside another's: only his own are left out.
		running = slices.DeleteFunc(running, func(r process) bool { return slices.Contains(r.uids, who.uid) })
		if why := s.reachedAsOdoo(l, s.odoosOf(ctx, p, running, other.name)); why != "" {
			fmt.Fprintf(&found, "  %s %s\n", unit, why)
		}
	}
	return found.String(), nil
}

// oneServer: two database servers can be the same one. Another name of this server, or another way to its socket, is
// not taken for another PostgreSQL.
func (s server) oneServer(l List, other odooSettings) bool {
	if !filepath.IsAbs(other.Socket) {
		return true
	}
	a, err1 := os.Stat(s.at(l.Socket))
	b, err2 := os.Stat(s.at(other.Socket))
	return other.Port == l.Port && (err1 != nil || err2 != nil || os.SameFile(a, b))
}

// ownJob: the unit is the facts job, its question about modules, the check job or the database copy of this environment, which a setup runs as Odoo's user. Its text is not
// compared: a unit of an older setup would then refuse the setup that writes it anew.
func (s server) ownJob(unit string, environment int64, p properties) bool {
	path := unitDir + "/" + unit
	if !slices.Contains([]string{factsName(environment), pendingName(environment), tryName(environment), copyUnitName(environment)}, strings.TrimSuffix(unit, ".service")) || p.one("FragmentPath") != path || p.one("DropInPaths") != "" {
		return false
	}
	_, err := s.readOwn(path)
	return err == nil
}

// ownBackup: the unit is this service's backup job, letter for letter as a setup writes it.
func (s server) ownBackup(unit, service string, p properties) bool {
	path := unitDir + "/" + unit
	if !IsBackupUnit(unit) || p.one("FragmentPath") != path || !s.onlyMemory(unit, p.one("DropInPaths")) {
		return false
	}
	raw, err := s.readOwn(path)
	if err != nil {
		return false
	}
	u, ok := parseBackupUnit(strings.TrimSuffix(strings.TrimPrefix(unit, "shiso-job-backup-"), ".service"), string(raw))
	return ok && u.Service == service
}

var memoryText = regexp.MustCompile(`^(?:#[^\n]*\n|\n)*\[Service\]\nMemoryMax=[0-9]+\n$`)

// onlyMemory: nothing is added to a backup's unit, or only what `systemctl --runtime set-property` writes for the
// memory of its job, which stays until the server restarts.
func (s server) onlyMemory(unit, dropIns string) bool {
	if dropIns == "" {
		return true
	}
	path := "/run/systemd/system.control/" + unit + ".d/50-MemoryMax.conf"
	if dropIns != path {
		return false
	}
	raw, err := s.readOwn(path)
	return err == nil && memoryText.Match(raw)
}

var backupValues = regexp.MustCompile(`(?s)\nDescription=SHISO backup of ([^\n]*): database [^\n]*\n.*\nUser=([^\n]*)\n.* --database (\S+) --filestore (\S+) --socket (\S+) --port ([0-9]+) --role (\S+)\n.*` +
	`\nBindReadOnlyPaths=([^\n]*):/run/shiso-job/data\n.*\nBindPaths=([^\n]*):/run/shiso-job/folder\nInaccessiblePaths=-/srv -/mnt -/media -([^\n]*)\n`)

// The first line of a backup's unit while the backup was allowed by a typed command; all else is the same.
const typedBackup = "# Made by \"shiso-agent job allow backup\". Run that command again to change it.\n"

// parseBackupUnit reads the values out of a unit and accepts them when they give the same unit again.
func parseBackupUnit(name, text string) (backupUnit, bool) {
	m := backupValues.FindStringSubmatch(text)
	if m == nil {
		return backupUnit{}, false
	}
	port, _ := strconv.Atoi(m[6])
	u := backupUnit{Name: name, Service: m[1], User: m[2], Database: m[3], Filestore: m[4], Socket: m[5], Port: port, Role: m[7], FilesRoot: m[8], Folder: m[9], Conf: m[10]}
	made := u.render()
	_, rest, _ := strings.Cut(made, "\n")
	return u, u.check() == nil && (text == made || text == typedBackup+rest)
}

// roleQuery asks what a role reaches, through every role it is a member of. The list of names are roles that read or
// write everything, or make themselves a member of others. pg_shdepend knows for all databases at once what a role owns
// in them and what it was given a right on; it does not know what is given to everybody (PUBLIC): for that each of the
// doors is asked itself, unless somebody holds or waits for a lock on it that keeps every new connection waiting. A
// template can be copied, with all that is in it, by every role that may create databases.
const roleQuery = `WITH r AS (SELECT oid FROM pg_roles WHERE rolname = '%s')
SELECT json_build_object(
 'found', EXISTS (SELECT FROM r),
 'strong', EXISTS (SELECT FROM r, pg_roles p WHERE pg_has_role(r.oid, p.oid, 'MEMBER') AND (p.rolsuper OR p.rolcreaterole OR p.rolreplication
  OR p.rolname IN ('pg_read_all_data', 'pg_write_all_data', 'pg_read_server_files', 'pg_write_server_files', 'pg_execute_server_program'))),
 'super', EXISTS (SELECT FROM r, pg_roles p WHERE pg_has_role(r.oid, p.oid, 'MEMBER') AND (p.rolsuper OR p.rolcreaterole AND current_setting('server_version_num')::int < 160000
  OR p.rolname IN ('pg_read_server_files', 'pg_write_server_files', 'pg_execute_server_program'))),
 'databases', coalesce((SELECT json_agg(json_build_array(d.datname, pg_has_role(r.oid, d.datdba, 'MEMBER') OR EXISTS (
   SELECT FROM pg_shdepend s JOIN pg_roles p ON p.oid = s.refobjid WHERE s.refclassid = 'pg_authid'::regclass AND pg_has_role(r.oid, p.oid, 'MEMBER')
    AND (s.dbid = d.oid OR s.dbid = 0 AND s.classid = 'pg_database'::regclass AND s.objid = d.oid))
   OR d.datistemplate AND EXISTS (SELECT FROM pg_roles p WHERE p.rolcreatedb AND pg_has_role(r.oid, p.oid, 'MEMBER')), d.datdba = r.oid, d.datistemplate, pg_get_userbyid(d.datdba)) ORDER BY d.datname)
  FROM r, pg_database d WHERE d.datname NOT IN ('postgres', 'template0', 'template1')), '[]'::json),
 'broken', coalesce((SELECT json_agg(datname) FROM pg_database WHERE datconnlimit = -2), '[]'::json),
 'doors', coalesce((SELECT json_agg(json_build_array(d.datname, has_database_privilege(r.oid, d.oid, 'CONNECT'), EXISTS (
   SELECT FROM pg_roles p WHERE p.rolcanlogin AND p.oid NOT IN (10, r.oid) AND has_database_privilege(p.oid, d.oid, 'CONNECT')), EXISTS (
   SELECT FROM pg_locks k WHERE k.locktype = 'object' AND k.classid = 'pg_database'::regclass AND k.objid = d.oid
    AND k.mode IN ('ShareLock', 'ShareRowExclusiveLock', 'ExclusiveLock', 'AccessExclusiveLock'))) ORDER BY d.datname)
  FROM r, pg_database d WHERE d.datallowconn AND d.datconnlimit <> -2), '[]'::json))`

type databaseOf struct {
	name                     string
	reached, owned, template bool
	owner                    string
}

// databasesOf are the databases of the PostgreSQL server and what the role can do with them. It asks as the user
// the server runs as, who sees all of them anyway; never as Odoo's user, and never with a password of Odoo's.
func (s server) databasesOf(ctx context.Context, set odooSettings, odoo accountOf) (pg cluster, err error) {
	place := set.Socket
	if !namedServer(place) {
		place = "of db_host"
	}
	if !filepath.IsAbs(set.Socket) {
		return pg, fmt.Errorf("the database server %s is not this server, so it cannot be asked", place)
	}
	// The place comes from Odoo's settings. Whoever can replace the folder or the socket can answer in the
	// server's name.
	folder, err := os.Lstat(s.at(set.Socket))
	if err != nil || !folder.IsDir() || folder.Mode().Perm()&0o002 != 0 || s.parents(set.Socket) != nil {
		return pg, fmt.Errorf("the database server cannot be asked: the socket folder %s is not there, is a link, or anybody can change it", place)
	}
	info, err := os.Lstat(s.at(fmt.Sprintf("%s/.s.PGSQL.%d", set.Socket, set.Port)))
	if err != nil || info.Mode()&os.ModeSocket == 0 {
		return pg, fmt.Errorf("the database server cannot be asked: no PostgreSQL socket in %s for port %d", place, set.Port)
	}
	owner := int(info.Sys().(*syscall.Stat_t).Uid)
	// Only the user that PostgreSQL runs as is believed: Odoo's settings choose the folder.
	if user, err := s.postgresUser(ctx); err != nil || user.uid != strconv.Itoa(owner) {
		return pg, fmt.Errorf("the database server cannot be asked: its socket in %s does not belong to the user that PostgreSQL runs as", place)
	}
	if holder := int(folder.Sys().(*syscall.Stat_t).Uid); owner == 0 || strconv.Itoa(owner) == odoo.uid || holder != owner && holder != s.uid {
		return pg, fmt.Errorf("the database server cannot be asked: its socket in %s does not belong to a user of its own", place)
	}
	if pg, err = s.roleOf(ctx, owner, set, set.Role); err != nil {
		return pg, fmt.Errorf("the database server cannot be asked: %w", err)
	}
	return pg, nil
}

// roleOf asks a PostgreSQL about one role. The name goes into the question: it has to have passed account.
func (s server) roleOf(ctx context.Context, owner int, set odooSettings, role string) (pg cluster, err error) {
	var answer struct {
		Found, Strong, Super bool
		Databases            [][5]any
		Broken               []string
		Doors                [][4]any
	}
	if err := s.ask(ctx, owner, set, "postgres", fmt.Sprintf(roleQuery, role), &answer); err != nil {
		return pg, err
	}
	pg.owner, pg.found, pg.super, pg.broken = owner, answer.Found, answer.Super, answer.Broken
	for _, d := range answer.Databases {
		name, _ := d[0].(string)
		of, _ := d[4].(string)
		pg.databases = append(pg.databases, databaseOf{name, answer.Strong || d[1] == true, d[2] == true, d[3] == true, of})
	}
	for _, d := range answer.Doors {
		name, _ := d[0].(string)
		pg.doors = append(pg.doors, doorOf{name, d[1] == true, d[2] == true, d[3] == true})
	}
	return pg, nil
}

// serviceUnit is what is asked first of every service that SHISO is to get a hand on: it is one of this server under
// its own name, it runs, and its user is not root and has a number of its own.
func (s server) serviceUnit(ctx context.Context, unit string) (p properties, who accountOf, err error) {
	units, err := s.units(ctx, unit)
	if err != nil {
		return nil, who, err
	}
	p = units[0]
	if p.one("LoadState") != "loaded" || p.one("Id") != unit {
		return nil, who, fmt.Errorf("%s is not a service of this server, or only another name of one", unit)
	}
	if p.one("User") == "" || p.one("DynamicUser") == "yes" {
		return nil, who, fmt.Errorf("%s runs as root, or without a user of its own: give the service one first", unit)
	}
	if pid := p.one("MainPID"); pid == "" || pid == "0" {
		return nil, who, fmt.Errorf("%s is not running: start it, its settings are read from the running service", unit)
	}
	if who, err = s.account(ctx, p.one("User")); err != nil {
		return nil, who, err
	}
	if who.uid == "0" {
		return nil, who, fmt.Errorf("%s runs as root: give the service a user of its own first", unit)
	}
	// The user of an Odoo has a number of its own, so that a rule of PostgreSQL means this user and no other.
	if first, err := s.account(ctx, who.uid); err != nil || first.name != who.name {
		return nil, who, errors.Join(err, fmt.Errorf("the user %q of %s shares its number with %q: give it a number of its own", who.name, unit, first.name))
	}
	return p, who, nil
}

// look reads everything about a service that the list says or that the rules need: it fills in the list, names
// with whom the service is shared, and is an error for what is never allowed.
func (s server) look(ctx context.Context, l *List) (shared []reached, err error) {
	unit := l.systemd()
	p, who, err := s.serviceUnit(ctx, unit)
	if err != nil {
		return nil, err
	}
	if err := s.equalToRoot(ctx, unit, p, who); err != nil {
		return nil, err
	}
	if err := s.unitIsRoots(ctx, unit, p, who); err != nil {
		return nil, err
	}
	if l.PythonPath, err = s.variables(*l, p, who); err != nil {
		return nil, err
	}
	if err := errors.Join(s.onlyOdoo(*l), s.alsoIsNoOdoo(ctx, *l)); err != nil {
		return nil, err
	}
	raw, _, err := s.readSmall("/proc/"+p.one("MainPID")+"/cmdline", 0)
	if err != nil {
		return nil, err
	}
	argv := strings.Split(strings.TrimRight(string(raw), "\x00"), "\x00")
	if l.Conf, err = namedConf(unit, argv); err != nil {
		return nil, err
	}
	conf, err := s.readConf(l.Conf)
	if err != nil {
		return nil, err
	}
	set, err := readSettings(argv, conf, who.name, "")
	if err != nil {
		return nil, err
	}
	// Odoo's user can rewrite the command line of its own process, and not the unit.
	if !slices.ContainsFunc(startLines(p), func(line []string) bool {
		same, err := readSettings(line, conf, who.name, "")
		return err == nil && configPath(line) == l.Conf && same.String() == set.String() && slices.Equal(same.Databases, set.Databases)
	}) {
		return nil, fmt.Errorf("%s runs with another odoo.conf (%s), database or role than its start line says: write them in full in ExecStart, with -c /full/path/odoo.conf, and restart it", unit, l.Conf)
	}
	// Odoo's user chooses the socket folder, and whoever owns it answers there: only the administrator can say yes to
	// another one, and the command has no list yet.
	moved := l.Socket != "" && (l.Socket != set.Socket || l.Port != set.Port)
	l.User, l.Role, l.Socket, l.Port = who.name, set.Role, set.Socket, set.Port
	if !account.MatchString(l.Role) { // it goes into a question to PostgreSQL
		return nil, fmt.Errorf("db_user of %s is not a name that can be used here", unit)
	}
	asking, stop := context.WithTimeout(ctx, s.limit/2) // for all questions to PostgreSQL together
	defer stop()
	outside, err := s.readDatabases(asking, l, set, who, moved)
	if err != nil {
		return nil, err
	}
	if !moved { // no order counts until the list names this PostgreSQL, and then this is looked at
		outside = append(outside, s.otherLogins(asking, *l, who)...)
	}
	said := map[string]bool{} // two roles can meet the same open database
	outside = slices.DeleteFunc(outside, func(r reached) bool {
		key := r.text
		if r.beyond != nil {
			key += "\x00" + r.beyond.Server
		}
		again := said[key]
		said[key] = true
		return again
	})
	if err := s.refuseBeyond(*l, who, outside); err != nil {
		return nil, err
	}
	return s.sharedWith(ctx, *l, who, outside)
}

// readDatabases fills in the databases: those that Odoo's settings name, or all that its role owns, which is what
// Odoo then serves. It names what the role reaches beside them. A PostgreSQL that is not that of the list (moved) is not
// asked.
func (s server) readDatabases(ctx context.Context, l *List, set odooSettings, who accountOf, moved bool) (outside []reached, err error) {
	if moved {
		if len(set.Databases) > 0 {
			l.Databases = slices.Clone(set.Databases)
		}
		return []reached{{what: "unknown", text: "the database server or its port is not the one that the administrator said yes to, so it was not asked"}}, nil
	}
	pg, asking := s.databasesOf(ctx, set, who)
	pg.databases = s.withoutCopies(*l, pg.databases)
	all := pg.databases
	l.Databases = slices.Clone(set.Databases)
	if asking != nil {
		if len(l.Databases) == 0 {
			return nil, fmt.Errorf("%w. Name the databases of this environment in db_name of %s", asking, l.Conf)
		}
		return []reached{{what: "unknown", text: asking.Error(), beyond: &finding{Server: s.serverOf(set), Role: l.Role, Unclear: "cannot-ask"}}}, nil
	}
	if !pg.found {
		return nil, fmt.Errorf("PostgreSQL does not know the role %s of %s", l.Role, l.systemd())
	}
	for _, d := range all {
		if len(set.Databases) == 0 && d.owned && !d.template { // Odoo does not serve a template
			l.Databases = append(l.Databases, d.name)
		}
	}
	if len(l.Databases) == 0 {
		return nil, fmt.Errorf("the role %s has no database yet", l.Role)
	}
	slices.Sort(l.Databases)
	l.Databases = slices.Compact(l.Databases)
	for _, name := range l.Databases {
		if !slices.ContainsFunc(all, func(d databaseOf) bool { return d.name == name }) {
			called, line := calledLike(name) // db_name is a client's
			return nil, withLines{fmt.Errorf("the database %s, which %s names, is not there", called, l.Conf), line}
		}
	}
	own, err := s.ownDatabases(ctx, pg, set, *l)
	if err != nil {
		return nil, err
	}
	outside = own
	if pg.super {
		outside = append(outside, reached{what: "unknown", text: fmt.Sprintf("the role %s is a superuser: he reaches every database of this PostgreSQL, and can also start programs as PostgreSQL's own user", l.Role),
			beyond: &finding{Server: s.serverOf(set), Role: l.Role, Superuser: true}})
	}
	for _, d := range all {
		called, line := calledLike(d.name)
		listed, text := slices.Contains(l.Databases, d.name), ""
		switch {
		case listed && !d.owned:
			text = fmt.Sprintf("the database %s, which db_name names, does not belong to the role %s", called, l.Role)
		case !listed && d.reached:
			text = fmt.Sprintf("the role %s reaches the database %s too", l.Role, called)
		default:
			continue
		}
		if pg.super { // the finding above covers each one
			outside = append(outside, reached{what: "database:" + strings.Trim(called, `"`), text: text, lines: line})
		} else {
			outside = append(outside, s.outsideDatabase(ctx, pg, set, l.Role, d.name, text)...)
		}
	}
	if len(set.Databases) == 0 && len(l.Databases) > 1 {
		outside = append(outside, reached{what: "unknown", text: fmt.Sprintf("%s has no db_name, so this Odoo serves all %d databases of its role, and one can belong to somebody else", l.Conf, len(l.Databases))})
	}
	return append(outside, s.openToAll(ctx, pg, set, l)...), nil
}

// ownDatabases judges those of the list. At least one has to be an Odoo's, or this is no Odoo; each of the others
// is a finding, whatever db_name says: deployed code can write odoo.conf.
func (s server) ownDatabases(ctx context.Context, pg cluster, set odooSettings, l List) (found []reached, err error) {
	odoos, unanswered := 0, 0
	for _, name := range l.Databases {
		called, line := calledLike(name)
		at := finding{Server: s.serverOf(set), Role: l.Role, Database: name}
		a, err := s.about(ctx, pg.owner, set, name)
		switch {
		case err != nil:
			unanswered++
			at.Unclear = "database"
			found = append(found, reached{what: "unknown", text: fmt.Sprintf("nobody can say whether the database %s is an Odoo's: %v", called, err), lines: line, beyond: &at})
			continue
		case a.Odoo:
			odoos++
		default:
			found = append(found, reached{what: "database:" + strings.Trim(called, `"`), text: fmt.Sprintf("the database %s of %s is no database of an Odoo's", called, l.systemd()), lines: line, beyond: &at})
		}
		if a.Foreign != "" {
			found = append(found, s.foreignLogin(set, l.Role, name, a.Foreign))
		}
	}
	if odoos == 0 && unanswered == 0 { // no exception covers this
		return nil, fmt.Errorf("none of the databases of %s is an Odoo's: it has no table ir_module_module that the database's owner owns", l.systemd())
	}
	return found, nil
}

// alsoIsNoOdoo: what --also names is not counted as shared, so it must not be somebody's Odoo.
func (s server) alsoIsNoOdoo(ctx context.Context, l List) error {
	lists, err := s.lists()
	if err != nil {
		return err
	}
	for _, unit := range l.Also {
		units, err := s.units(ctx, unit)
		if err != nil {
			return err
		}
		p := units[0]
		if p.one("LoadState") != "loaded" || p.one("Id") != unit {
			return fmt.Errorf("--also %s is not a service of this server, or only another name of one", unit)
		}
		for _, other := range lists {
			if other.Environment != l.Environment && (other.systemd() == unit || slices.Contains(other.Also, unit)) {
				return fmt.Errorf("--also %s belongs to another environment: it is on the list of %s", unit, other.unitName())
			}
		}
		running, err := s.running(p)
		if err != nil {
			return err
		}
		if len(s.odoosOf(ctx, p, running, "")) > 0 {
			return fmt.Errorf("--also %s is an Odoo: each has an environment of its own", unit)
		}
		if pid := p.one("MainPID"); pid == "" || pid == "0" {
			return fmt.Errorf("--also %s is not running, so nobody can see whether it is an Odoo: start it first", unit)
		}
	}
	return nil
}
