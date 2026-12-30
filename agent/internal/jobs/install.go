package jobs

import (
	"bufio"
	"bytes"
	"cmp"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode"
	"unsafe"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/parts"
)

const (
	usage = `usage: shiso-agent job allow server --approval-key KEY [--approval-key KEY] [--backup-folder PATH] [--postgres-user USER]
       shiso-agent job allow backup --name N --environment ID --unit U.service --database D --folder PATH
       shiso-agent job allow databases --environment ID [--unit U.service]
       shiso-agent job allow restoretest --name N --environment ID --unit U.service --code FOLDER [--code FOLDER]...
       shiso-agent job list
       shiso-agent job last
       shiso-agent job remove server
       shiso-agent job remove databases --environment ID
       shiso-agent job remove backup|deploy|restoretest --name N`

	agentUnit  = "shiso-agent.service"
	helperUnit = "shiso-agent-helper.service"
	systemPath = "/usr/sbin:/usr/bin:/sbin:/bin" // where programs are looked for, whoever calls
	maxOutput  = 16 << 20                        // of a program that is asked something
	// agentDropIn lets the agent, whose unit an update does not change, write requests for the jobs.
	agentDropIn     = unitDir + "/shiso-agent.service.d/shiso-jobs.conf"
	agentDropInText = "[Service]\nReadWritePaths=-" + requestDir + "\n"
)

var environmentID = regexp.MustCompile(`^[1-9][0-9]{0,15}$`)

// SystemPath makes programs be looked for in the system's folders only, whoever started this one.
func SystemPath() error { return os.Setenv("PATH", systemPath) }

// Command is `shiso-agent job allow|list|remove`, which the server's administrator runs as root. It
// shows what it is going to do and does nothing before the answer yes.
func Command(ctx context.Context, args []string, in io.Reader, out io.Writer) error {
	if err := SystemPath(); err != nil {
		return err
	}
	if len(args) == 1 && args[0] == "list" {
		return list(out)
	}
	if len(args) == 1 && args[0] == "last" {
		if err := asRoot(); err != nil {
			return err
		}
		return here.last(out)
	}
	if len(args) > 1 && args[1] == "server" && (args[0] == "allow" || args[0] == "remove") {
		return serverCommand(ctx, args[0], args[2:], in, out)
	}
	if len(args) > 1 && args[1] == "databases" && (args[0] == "allow" || args[0] == "remove") {
		if err := asRoot(); err != nil {
			return err
		}
		if err := here.databasesCommand(ctx, args[0], args[2:], in, out); err != nil {
			return errors.New(plain(err.Error()))
		}
		return nil
	}
	if len(args) < 2 || !slices.Contains(kinds, args[1]) || args[0] != "allow" && args[0] != "remove" || args[0] == "allow" && args[1] == "deploy" {
		return errors.New(usage)
	}
	switch args[1] {
	case "deploy":
		return deployCommand(ctx, args[2:], in, out)
	case "restoretest":
		return restoreCommand(ctx, args[0], args[2:], in, out)
	case "fetch":
		return fetchCommand(ctx, args[0], args[2:])
	}
	var u backupUnit
	var environment string
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.StringVar(&u.Name, "name", "", "")
	if args[0] == "allow" {
		f.StringVar(&environment, "environment", "", "")
		f.StringVar(&u.Service, "unit", "", "")
		f.StringVar(&u.Database, "database", "", "")
		f.StringVar(&u.Folder, "folder", "", "")
	}
	if err := f.Parse(args[2:]); err != nil || f.NArg() > 0 {
		return errors.New(usage)
	}
	if !jobName.MatchString(u.Name) {
		return fmt.Errorf("--name %q: up to 40 small letters, digits and hyphens", u.Name)
	}
	conf, err := ready(ctx, u.unit())
	if err != nil {
		return err
	}
	if args[0] == "remove" {
		return here.removeBackup(ctx, u, in, out)
	}
	if err := allow(ctx, u, environment, conf.AgentUser, in, out); err != nil {
		return errors.New(plain(err.Error()))
	}
	return nil
}

var fetchListed = regexp.MustCompile(`^e([1-9][0-9]{0,15})$`)

// fetchCommand is `job remove fetch --name eN`. The fetch job comes with the deploys, and goes with them; a move to
// another SHISO removes each job by its own command, also one that its deploys did not take with them.
func fetchCommand(ctx context.Context, verb string, args []string) error {
	if verb != "remove" || len(args) != 2 || args[0] != "--name" || !fetchListed.MatchString(args[1]) {
		return errors.New(usage)
	}
	if err := asRoot(); err != nil {
		return err
	}
	environment, _ := strconv.ParseInt(fetchListed.FindStringSubmatch(args[1])[1], 10, 64) // at most 16 digits
	if err := here.idle(ctx, fetchName(environment)); err != nil {
		return err
	}
	return here.removeFetch(ctx, environment)
}

// ready: root asks, the helper is there, and the job does not run now.
func ready(ctx context.Context, unit string) (helper.Config, error) {
	conf, err := helperReady()
	if err != nil {
		return conf, err
	}
	return conf, here.idle(ctx, unit)
}

func helperReady() (helper.Config, error) {
	if err := asRoot(); err != nil {
		return helper.Config{}, err
	}
	conf, err := helper.LoadConfig(helper.DefaultConfig)
	if err != nil {
		return conf, err
	}
	if _, err := os.Stat(unitDir + "/" + helperUnit); err != nil {
		return conf, errors.New("the root helper is not installed on this server, and SHISO starts jobs through it")
	}
	return conf, nil
}

func (s server) idle(ctx context.Context, unit string) error {
	text, _ := s.systemctl(ctx, "show", "--property=ActiveState", "--", unit+".service")
	if state := strings.TrimPrefix(strings.TrimSpace(text), "ActiveState="); state != "" && state != "inactive" && state != "failed" {
		return fmt.Errorf("%s is running: wait until it has ended", unit)
	}
	return nil
}

// plain is a text without control characters: an error can repeat what the client's odoo.conf, command line or
// links say, and this one goes to root's terminal. What is printed otherwise has passed check.
func plain(s string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsPrint(r) {
			return r
		}
		return ' '
	}, s)
}

// systemctl runs with a fixed environment and returns what it printed.
func (s server) systemctl(ctx context.Context, args ...string) (string, error) {
	return s.run(ctx, 0, "systemctl", args...)
}

// run starts a program as root, or as another user of the server: then in a session of its own, so that
// nothing of root's terminal or folder is in its reach, and not for longer than a moment.
func run(ctx context.Context, uid int, name string, args ...string) (string, error) {
	if uid != 0 {
		short, stop := context.WithTimeout(ctx, 20*time.Second)
		defer stop()
		ctx = short
	}
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Env = []string{"PATH=" + systemPath, "LANG=C"}
	if uid != 0 {
		who, err := user.LookupId(strconv.Itoa(uid))
		if err != nil {
			return "", err
		}
		gid, err := strconv.ParseUint(who.Gid, 10, 32)
		if err != nil {
			return "", err
		}
		cmd.Dir, cmd.WaitDelay = "/", time.Second
		cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true, Credential: &syscall.Credential{Uid: uint32(uid), Gid: uint32(gid)}}
	}
	b := &limited{}
	cmd.Stdout, cmd.Stderr = b, b
	err := cmd.Run()
	if b.over {
		return "", fmt.Errorf("%s says more than %d MB", name, maxOutput>>20)
	}
	if err != nil {
		said := strings.TrimSpace(b.said.String())
		return "", failedRun{fmt.Errorf("%s %s: %w: %s", name, strings.Join(args, " "), err, said), cmp.Or(said, err.Error())}
	}
	return b.said.String(), nil
}

// limited keeps what a program says up to maxOutput; then the program is told that nobody listens.
type limited struct {
	said bytes.Buffer
	over bool
}

func (l *limited) Write(b []byte) (int, error) {
	if l.over = l.over || l.said.Len()+len(b) > maxOutput; l.over {
		return 0, errors.New("too much")
	}
	return l.said.Write(b)
}

// failedRun is the error of run, with what the program itself said.
type failedRun struct {
	error
	said string
}

func (f failedRun) Unwrap() error { return f.error }

var passwords = regexp.MustCompile(`(?i)(password\s*[=:]\s*|://[^\s:/@]*:)[^\s@]+`)

// reason is what the program said, shortened.
func reason(err error) string {
	text := err.Error()
	if f, ok := errors.AsType[failedRun](err); ok {
		text = f.said
	}
	return short(text)
}

// short is a text of somebody else's in one line of at most 300 letters and without a password.
func short(text string) string {
	text = strings.Join(strings.Fields(plain(passwords.ReplaceAllString(text, "$1***"))), " ")
	if letters := []rune(text); len(letters) > 300 {
		text = string(letters[:300]) + "..."
	}
	return text
}

func show(ctx context.Context, unit string) map[string]string {
	text, _ := here.systemctl(ctx, "show", "--property=Id,LoadState,ActiveState,MainPID,User", "--", unit)
	m := map[string]string{}
	for _, line := range strings.Split(text, "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			m[k] = v
		}
	}
	return m
}

// running is what a running Odoo says about itself: its user, its odoo.conf and what it uses.
func running(ctx context.Context, unit string) (who *user.User, path string, s odooSettings, err error) {
	if !service.MatchString(unit) {
		return nil, "", s, fmt.Errorf("--unit %q is not the name of a service", unit)
	}
	props := show(ctx, unit)
	if props["LoadState"] != "loaded" || props["Id"] != unit {
		return nil, "", s, fmt.Errorf("%s is not a service of this server, or only another name of one", unit)
	}
	if props["User"] == "" {
		return nil, "", s, fmt.Errorf("%s runs as root: give the service a user of its own first", unit)
	}
	who, err = user.Lookup(props["User"])
	if err != nil {
		return nil, "", s, err
	}
	if who.Uid == "0" {
		return nil, "", s, fmt.Errorf("%s runs as root: give the service a user of its own first", unit)
	}
	if props["MainPID"] == "" || props["MainPID"] == "0" {
		return nil, "", s, fmt.Errorf("%s is not running: start it, its settings are read from the running service", unit)
	}
	raw, _, err := here.readSmall("/proc/"+props["MainPID"]+"/cmdline", 0)
	if err != nil {
		return nil, "", s, err
	}
	argv := strings.Split(strings.TrimRight(string(raw), "\x00"), "\x00")
	path = configPath(argv)
	if path == "" {
		return nil, "", s, fmt.Errorf("%s does not name its odoo.conf: add -c /full/path/odoo.conf to its command", unit)
	}
	conf, _, err := here.readSmall(path, 0)
	if err != nil {
		return nil, "", s, err
	}
	data := "/var/lib/odoo" // Odoo's default without a home folder
	if info, err := os.Stat(who.HomeDir); err == nil && info.IsDir() {
		data = filepath.Join(who.HomeDir, ".local/share/Odoo")
	}
	s, err = settings(argv, conf, who.Username, data)
	return who, path, s, err
}

// inspect fills in what the running service says about itself.
func inspect(ctx context.Context, u *backupUnit) (*user.User, error) {
	who, conf, s, err := running(ctx, u.Service)
	if err != nil {
		return nil, err
	}
	u.Conf = conf
	u.User, u.Role, u.Socket, u.Port = who.Username, s.Role, s.Socket, s.Port
	if info, err := os.Lstat(s.Socket); err != nil || !info.IsDir() || filesRoot(s.Socket) != s.Socket {
		return nil, fmt.Errorf("the socket folder %s is not there, is a link, or somebody other than root can replace it: Odoo's db_host must name the server's own folder, such as /run/postgresql", s.Socket)
	}
	if info, err := os.Stat(fmt.Sprintf("%s/.s.PGSQL.%d", s.Socket, s.Port)); err != nil || info.Mode()&fs.ModeSocket == 0 {
		return nil, fmt.Errorf("no PostgreSQL socket in %s for port %d: a database in a container or on another server cannot be backed up by this job", s.Socket, s.Port)
	}
	if !database.MatchString(u.Database) {
		return nil, fmt.Errorf("--database %q is not a name that Odoo accepts", u.Database)
	}
	// The one time a link is followed: a filestore on another disk. The result is shown to the administrator.
	store, err := filepath.EvalSymlinks(filepath.Join(s.DataDir, "filestore"))
	if err != nil {
		return nil, fmt.Errorf("the filestore of %s: %w", u.Service, err)
	}
	if info, err := os.Lstat(filepath.Join(store, u.Database)); err != nil || !info.IsDir() {
		return nil, fmt.Errorf("%s has no folder for the database %q (a link is not one)", store, u.Database)
	}
	// systemd opens the job's folders as root, also below one that is closed to Odoo's user.
	for _, path := range []string{s.Socket, filepath.Join(store, u.Database)} {
		if err := reaches(who, path); err != nil {
			return nil, fmt.Errorf("the user %s cannot reach %s, which its Odoo is set to use: %w", who.Username, path, err)
		}
	}
	u.FilesRoot = filesRoot(store)
	u.Filestore, err = filepath.Rel(u.FilesRoot, store)
	return who, err
}

// reaches is an error when who cannot get into the folder at path. No program is started as who for that: it
// would run in root's terminal and folder, and who could stop it, look into it, take it over, or answer for it.
// A thread of this process asks instead, with who's rights to files and still root's in everything else. It is
// locked and never given back, so it ends with the question.
func reaches(who *user.User, path string) error {
	userID, err1 := strconv.ParseUint(who.Uid, 10, 32)
	groupID, err2 := strconv.ParseUint(who.Gid, 10, 32)
	names, err3 := who.GroupIds()
	if err := errors.Join(err1, err2, err3); err != nil {
		return err
	}
	uid, gid := int(userID), int(groupID)
	groups := []uint32{uint32(groupID)}
	for _, name := range names {
		g, err := strconv.ParseUint(name, 10, 32)
		if err != nil {
			return err
		}
		groups = append(groups, uint32(g))
	}
	answer := make(chan error)
	go func() {
		runtime.LockOSThread()
		answer <- func() error {
			// The raw call: Go's own would change every thread.
			if _, _, e := unix.RawSyscall(unix.SYS_SETGROUPS, uintptr(len(groups)), uintptr(unsafe.Pointer(&groups[0])), 0); e != 0 {
				return e
			}
			unix.SetfsgidRetGid(gid)
			unix.SetfsuidRetUid(uid)
			g, err1 := unix.SetfsgidRetGid(-1) // these calls do not say whether they worked
			u, err2 := unix.SetfsuidRetUid(-1)
			if err := errors.Join(err1, err2); err != nil || g != gid || u != uid {
				return fmt.Errorf("the rights of %s could not be taken: %w", who.Username, errors.Join(err, unix.EPERM))
			}
			return unix.Stat(path+"/.", new(unix.Stat_t)) // needs the right to enter path itself
		}()
	}()
	return <-answer
}

// rootOnly: a real folder in which only root can create, rename or replace anything.
func rootOnly(path string) bool { return here.rootOnly(path) }

func (s server) rootOnly(path string) bool {
	info, err := os.Lstat(s.at(path))
	if err != nil || !info.IsDir() || info.Mode().Perm()&0o022 != 0 {
		return false
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && int(st.Uid) == s.uid
}

// filesRoot is the deepest folder on the way to path of which only root can change what it is.
func filesRoot(path string) string {
	at := "/"
	for _, name := range strings.Split(strings.Trim(path, "/"), "/") {
		if !rootOnly(at) {
			break
		}
		at = filepath.Join(at, name)
	}
	return at
}

// inside: a is b or lies below it.
func inside(a, b string) bool { return a == b || strings.HasPrefix(a, b+"/") }

// groupInUse: the folder of this job, or of another backup job that is allowed here, belongs to the group. SHISO
// numbers its environments itself, so on a server that belonged to another one the name alone says nothing.
func (u backupUnit) groupInUse(gid string) bool {
	folders := []string{u.Folder}
	for _, j := range here.installed() {
		folders = append(folders, j.folder)
	}
	return slices.ContainsFunc(folders, func(folder string) bool {
		info, err := os.Lstat(folder)
		if err != nil {
			return false
		}
		st, ok := info.Sys().(*syscall.Stat_t)
		return ok && strconv.Itoa(int(st.Gid)) == gid
	})
}

// checkFolder looks at the backup folder before anything is made. What is there already must be a backup
// folder of this job or empty: the command gives the folder away.
func checkFolder(u backupUnit, uid, gid string) error {
	if err := checkPath("--folder", u.Folder); err != nil {
		return err
	}
	store := filepath.Join(u.FilesRoot, u.Filestore)
	if inside(u.Folder, store) || inside(store, u.Folder) {
		return errors.New("--folder must be outside Odoo's filestore")
	}
	if err := outsideOurs("--folder", u.Folder); err != nil {
		return err
	}
	for _, other := range here.installed() {
		if backup := strings.HasPrefix(other.unit, "shiso-job-backup-"); backup && other.unit != u.unit() && (inside(u.Folder, other.folder) || inside(other.folder, u.Folder)) {
			return fmt.Errorf("--folder is used by %s", other.unit)
		}
	}
	if err := here.parents(u.Folder); err != nil {
		return fmt.Errorf("--folder: %w", err)
	}
	info, err := os.Lstat(u.Folder)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !info.IsDir() {
		return fmt.Errorf("--folder %s is a link or a file", u.Folder)
	}
	entries, err := os.ReadDir(u.Folder)
	if err != nil {
		return err
	}
	st := info.Sys().(*syscall.Stat_t)
	if ours := strconv.Itoa(int(st.Uid)) == uid && strconv.Itoa(int(st.Gid)) == gid; len(entries) > 0 && !ours {
		return fmt.Errorf("--folder %s is not empty and not a backup folder of this environment", u.Folder)
	}
	return nil
}

func outsideOurs(option, folder string) error {
	holds := slices.ContainsFunc(parts.Paths(), func(own string) bool { return inside(own, folder) })
	if inside(folder, "/opt/shiso") || parts.Named(folder) || holds {
		return fmt.Errorf("%s: %s is SHISO's own or holds what is, choose a folder outside", option, folder)
	}
	return nil
}

// parents: every folder above path that is there already belongs to root alone.
func (s server) parents(path string) error {
	for at := filepath.Dir(path); ; at = filepath.Dir(at) {
		if _, err := os.Lstat(s.at(at)); err == nil && !s.rootOnly(at) {
			return fmt.Errorf("%s is a link, or somebody other than root can write there", at)
		}
		if at == "/" {
			return nil
		}
	}
}

// ownFolder makes a folder, or takes one that is there, and gives it an owner. Its parents are root's.
// The owner and mode are set on the opened folder, so never on what a link points at.
func (s server) ownFolder(path string, uid, gid string, mode uint32) error {
	if err := os.MkdirAll(filepath.Dir(s.at(path)), 0o755); err != nil {
		return err
	}
	if !s.rootOnly(filepath.Dir(path)) {
		return fmt.Errorf("%s: somebody other than root can write there", filepath.Dir(path))
	}
	path = s.at(path)
	if err := os.Mkdir(path, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return err
	}
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return fmt.Errorf("%s is a link or a file: %w", path, err)
	}
	defer unix.Close(fd)
	u, err1 := strconv.ParseUint(uid, 10, 32)
	g, err2 := strconv.ParseUint(gid, 10, 32)
	if err := errors.Join(err1, err2); err != nil {
		return err
	}
	if err := unix.Fchown(fd, int(u), int(g)); err != nil {
		return err
	}
	return unix.Fchmod(fd, mode)
}

func confirmed(in io.Reader, out io.Writer) error {
	fmt.Fprint(out, "\nType yes to go on: ")
	line, _ := bufio.NewReader(in).ReadString('\n')
	if strings.TrimSpace(line) != "yes" {
		return errors.New("nothing was changed")
	}
	return nil
}

// loginHint names one role. Without its quotes a role called all would mean every role, the superuser too.
func (u backupUnit) loginHint() string {
	return fmt.Sprintf(`
The user %[1]s has to log in to PostgreSQL as %[2]s without a password. Unless it can already, add
  to pg_ident.conf:                                      shiso-%[4]s  %[1]s  "%[2]s"
  to pg_hba.conf, above the other lines that say local:  local  "%[3]s"  "%[2]s"  peer  map=shiso-%[4]s
with the quotes, and reload PostgreSQL. Do not do this when %[2]s is a superuser or the role of another client: whatever
runs as %[1]s then gets everything that role can reach.
`, u.User, u.Role, u.Database, u.Name)
}

func allow(ctx context.Context, u backupUnit, environment, agent string, in io.Reader, out io.Writer) error {
	if !environmentID.MatchString(environment) {
		return fmt.Errorf("--environment %q is not the number of an environment in SHISO", environment)
	}
	before := here.see(filepath.Join(unitDir, u.unit()+".service"))
	who, err := inspect(ctx, &u)
	if err != nil {
		return err
	}
	agentUser, err := user.Lookup(agent)
	if err != nil {
		return err
	}
	transfer := "shiso-transfer-" + environment
	gid, err := lone(ctx, transfer)
	if err != nil {
		return err
	}
	if gid != "" && !u.groupInUse(gid) {
		return fmt.Errorf("the group %[1]s is there already, and neither --folder nor another backup job here has it. It can read the backups of an earlier environment %[2]s, perhaps of another SHISO. "+
			"If they are of this environment, name their folder with --folder. If not, or if an earlier run of this command was cut off, give the user and the group another name, and run this command again: "+
			"usermod -l shiso-old-%[3]s %[1]s; groupmod -n shiso-old-%[3]s %[1]s", transfer, environment, gid)
	}
	if err := checkFolder(u, who.Uid, gid); err != nil {
		return err
	}
	if err := u.check(); err != nil {
		return err
	}
	unit := u.unit() + ".service"
	// Before anything is made: a refusal leaves nothing behind.
	for _, dir := range []string{requestDir, RequestFolder(unit)} {
		info, err := os.Lstat(dir)
		if err == nil && (!info.IsDir() || dir == requestDir && !rootOnly(dir)) {
			return fmt.Errorf("%s is a link or a file, or somebody other than root can write there", dir)
		}
	}
	text := u.render()
	fmt.Fprintf(out, `SHISO may start this backup, and nothing else about it:

  service      %s, whose user %s runs the backup
  database     %s on %s, port %d, as role %s
  attachments  %s, read-only
  backups go   %s, group %s

Everything that runs as %s on this server, another Odoo too, can read these backups.
This command makes the user and group %s and the two folders %s and %s,
allows %s in %s, and restarts the helper. The unit, %s/%s:

%s`, u.Service, u.User, u.Database, u.Socket, u.Port, u.Role, filepath.Join(u.FilesRoot, u.Filestore, u.Database), u.Folder, transfer, u.User,
		transfer, u.Folder, RequestFolder(unit), unit, helper.DefaultConfig, unitDir, unit, text)
	if u.Role != u.User {
		fmt.Fprint(out, u.loginHint())
	}
	lock, err := here.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()

	if err := systemUser(ctx, transfer); err != nil {
		return err
	}
	group, err := user.LookupGroup(transfer)
	if err != nil {
		return err
	}
	if err := here.ownFolder(u.Folder, who.Uid, group.Gid, 0o2770); err != nil {
		return err
	}
	if err := here.ownFolder(requestDir, "0", "0", 0o755); err != nil {
		return err
	}
	if err := here.ownFolder(RequestFolder(unit), agentUser.Uid, who.Gid, 0o750); err != nil {
		return err
	}
	if err := replaceFile(filepath.Join(unitDir, unit), text); err != nil {
		return err
	}
	if err := here.startable(ctx, unit); err != nil {
		return err
	}
	fmt.Fprintf(out, "\nSHISO can now start %s.\n", unit)
	return nil
}

// lone is the number of a group in which only the user of the same name may be, "" when there is none. A member could read
// and delete the backups that pass through its folder.
func lone(ctx context.Context, name string) (gid string, err error) {
	g, err := user.LookupGroup(name)
	if err != nil {
		return "", nil
	}
	line, err := run(ctx, 0, "getent", "group", name)
	if err != nil {
		return "", err
	}
	// name:password:number:members
	if f := strings.Split(strings.TrimSpace(line), ":"); f[len(f)-1] != "" {
		return "", fmt.Errorf("the group %s has members (%s): only the user of the same name may be in it", name, f[len(f)-1])
	}
	return g.Gid, nil
}

// systemUser makes a user, with a group of the same name, that nobody can log in as.
func systemUser(ctx context.Context, name string, options ...string) error {
	if _, err := user.Lookup(name); err == nil {
		return nil
	}
	_, err := run(ctx, 0, "useradd", userAdd(name, options...)...)
	return err
}

func userAdd(name string, options ...string) []string {
	return append(options, "--system", "--user-group", "--home-dir", "/nonexistent", "--no-create-home", "--shell", "/usr/sbin/nologin", name)
}

// startable lets the agent write requests for the unit, and the helper start it.
func (s server) startable(ctx context.Context, unit string, readable ...string) error {
	old, _ := os.ReadFile(s.at(agentDropIn))
	restart, err := s.unread(ctx, agentUnit)
	if err != nil {
		return err
	}
	if string(old) != agentDropInText {
		restart = true
		if err := errors.Join(os.MkdirAll(filepath.Dir(s.at(agentDropIn)), 0o755), replaceFile(s.at(agentDropIn), agentDropInText)); err != nil {
			return err
		}
	}
	if err := s.listUnit(ctx, unit, true, readable...); err != nil {
		return err
	}
	if restart {
		if _, err := s.systemctl(ctx, "try-restart", agentUnit); err != nil {
			return err
		}
	}
	return nil
}

// listUnit puts the unit on the helper's two lists or takes it off, adds the patterns that it may read from now
// on, and restarts the helper. When the helper does not come back, it gets its old lists again. Its caller has the lock
// of the server.
func (s server) listUnit(ctx context.Context, unit string, allow bool, readable ...string) error {
	conf := s.at(helper.DefaultConfig)
	before, err := os.ReadFile(conf)
	if err != nil {
		return err
	}
	after, err := listed(string(before), unit, allow, readable)
	if err != nil {
		return err
	}
	if after != string(before) {
		if err := replaceFile(conf, after); err != nil {
			return err
		}
	}
	if _, err := s.systemctl(ctx, "daemon-reload"); err != nil {
		return err
	}
	if err := s.restartHelper(ctx); err != nil {
		return errors.Join(err, replaceFile(conf, string(before)), s.restartHelper(ctx))
	}
	return nil
}

// listed is the text of helper.toml with the unit and the patterns, or without the unit.
func listed(text, unit string, allow bool, readable []string) (string, error) {
	text, err := helper.EditUnits(text, unit, allow)
	for _, pattern := range readable {
		if err == nil {
			text, err = helper.AllowPath(text, pattern)
		}
	}
	if err != nil {
		return "", fmt.Errorf("%s: %w", helper.DefaultConfig, err)
	}
	return text, nil
}

func (s server) restartHelper(ctx context.Context) error {
	// systemd refuses the sixth start in ten seconds, and every job of a server restarts the helper once.
	s.systemctl(ctx, "reset-failed", helperUnit)
	if _, err := s.systemctl(ctx, "restart", helperUnit); err != nil {
		return err
	}
	time.Sleep(s.settle) // a helper that refuses its configuration ends at once
	_, err := s.systemctl(ctx, "is-active", helperUnit)
	return err
}

// replaceFile writes a file of root's in a folder of root's, whole or not at all.
func replaceFile(path, text string) error { return writeFile(path, text, 0o644) }

func writeFile(path, text string, mode fs.FileMode) error {
	f, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+"-")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	_, err = f.WriteString(text)
	if err := errors.Join(err, f.Chmod(mode), f.Sync(), f.Close()); err != nil {
		return err
	}
	return os.Rename(f.Name(), path)
}

type installedJob struct{ unit, description, folder string }

var (
	descriptionLine = regexp.MustCompile(`(?m)^Description=(.*)$`)
	folderLine      = regexp.MustCompile(`(?m)^BindPaths=(.*):/run/shiso-job/folder$`)
)

func (s server) installed() (jobs []installedJob) {
	files, _ := filepath.Glob(s.at(unitDir) + "/shiso-job-*.service")
	for _, f := range files {
		b, _ := os.ReadFile(f)
		j := installedJob{unit: strings.TrimSuffix(filepath.Base(f), ".service")}
		if m := descriptionLine.FindSubmatch(b); m != nil {
			j.description = string(m[1])
		}
		if m := folderLine.FindSubmatch(b); m != nil {
			j.folder = string(m[1])
		}
		jobs = append(jobs, j)
	}
	return jobs
}

func list(out io.Writer) error {
	switch y, err := here.readYes(); {
	case err == nil:
		fmt.Fprintf(out, "SHISO may work on this server since %s, with orders signed with %s\n", y.Since[:10], strings.Join(y.Keys, " or "))
	case errors.Is(err, fs.ErrNotExist):
		fmt.Fprintln(out, "no order of SHISO's counts on this server: nobody allowed it")
	default:
		fmt.Fprintf(out, "no order of SHISO's counts here: %s\n", plain(err.Error()))
	}
	for _, j := range here.installed() {
		in := ""
		if j.folder != "" {
			in = ", in " + j.folder
		}
		fmt.Fprintf(out, "%s  %s%s\n", j.unit, j.description, in)
	}
	exceptions, _ := filepath.Glob(here.at(listDir) + "/reach-*.json")
	for _, f := range exceptions {
		if id, err := strconv.ParseInt(strings.TrimSuffix(strings.TrimPrefix(filepath.Base(f), "reach-"), ".json"), 10, 64); err == nil {
			fmt.Fprintf(out, "environment %d has an exception for its databases: %s\n", id, takeBack(id))
		}
	}
	return nil
}

// removeBackup takes the unit away and leaves the backups, and with them the group they belong to: the next
// group on this server could otherwise get its number, and with it the backups.
func (s server) removeBackup(ctx context.Context, u backupUnit, in io.Reader, out io.Writer) error {
	unit := u.unit() + ".service"
	before := s.see(filepath.Join(unitDir, unit))
	var found *installedJob
	for _, j := range s.installed() {
		if j.unit == u.unit() {
			found = &j
		}
	}
	if found == nil {
		return fmt.Errorf("there is no %s", unit)
	}
	fmt.Fprintf(out, "%s: %s.\nIts unit goes and SHISO can no longer start it. The backups in %s stay, with their user and group.\n", unit, found.description, found.folder)
	lock, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := errors.Join(os.Remove(s.at(filepath.Join(unitDir, unit))), os.RemoveAll(s.at(RequestFolder(unit)))); err != nil {
		return err
	}
	return s.unlist(ctx, unit)
}

// unlist takes the unit off the helper's lists, unless removeServer did it for all of them.
func (s server) unlist(ctx context.Context, unit string) error {
	if s.taking {
		return nil
	}
	return s.listUnit(ctx, unit, false)
}
