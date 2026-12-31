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
	"os/signal"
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
	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
	"github.com/shiso-dev/shiso/agent/internal/parts"
)

const (
	usage = `usage: shiso-agent job allow server --approval-key KEY [--approval-key KEY] [--backup-folder PATH] [--postgres-user USER]
       shiso-agent job allow databases --environment ID [--unit U.service]
       shiso-agent job list
       shiso-agent job last
       shiso-agent job remove server
       shiso-agent job remove databases --environment ID
       shiso-agent job remove backup|deploy|restoretest|transfer --name N`

	agentUnit  = "shiso-agent.service"
	helperUnit = "shiso-agent-helper.service"
	systemPath = "/usr/sbin:/usr/bin:/sbin:/bin" // where programs are looked for, whoever calls
	maxOutput  = 16 << 20                        // of a program that is asked something
	// transferComment stands in passwd by a user that this program made for an environment's backups.
	transferComment = "SHISO transfer"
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
	if len(args) < 2 || !slices.Contains(kinds, args[1]) || args[0] != "remove" {
		return errors.New(usage)
	}
	switch args[1] {
	case "deploy":
		return deployCommand(ctx, args[2:], in, out)
	case "restoretest":
		return restoreCommand(ctx, args[2:], in, out)
	case "fetch":
		return fetchCommand(ctx, args[0], args[2:], in, out)
	case "transfer":
		return transferCommand(ctx, args[2:], in, out)
	case "place":
		return placeCommand(ctx, args[0], args[2:], in, out)
	}
	// only `remove` is typed: the backups of a database are set up with a signed order
	var u backupUnit
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.StringVar(&u.Name, "name", "", "")
	if err := f.Parse(args[2:]); err != nil || f.NArg() > 0 {
		return errors.New(usage)
	}
	if !jobName.MatchString(u.Name) {
		return fmt.Errorf("--name %q: up to 40 small letters, digits and hyphens", u.Name)
	}
	if _, err := ready(ctx, u.unit()); err != nil {
		return err
	}
	return here.removeBackup(ctx, u, in, out)
}

var fetchListed = regexp.MustCompile(`^e([1-9][0-9]{0,15})$`)

// fetchCommand is `job remove fetch --name eN`. The fetch job comes with the deploys, and goes with them; a move to
// another SHISO removes each job by its own command, also one that its deploys did not take with them.
func fetchCommand(ctx context.Context, verb string, args []string, in io.Reader, out io.Writer) error {
	if verb != "remove" || len(args) != 2 || args[0] != "--name" || !fetchListed.MatchString(args[1]) {
		return errors.New(usage)
	}
	if err := asRoot(); err != nil {
		return err
	}
	environment, _ := strconv.ParseInt(fetchListed.FindStringSubmatch(args[1])[1], 10, 64) // at most 16 digits
	return here.removeFetchAlone(ctx, environment, in, out)
}

// transferCommand is `job remove transfer --name eN`.
func transferCommand(ctx context.Context, args []string, in io.Reader, out io.Writer) error {
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	name := f.String("name", "", "")
	err := f.Parse(args)
	environment, ok := strings.CutPrefix(*name, "e")
	if err != nil || f.NArg() > 0 || !ok || !environmentID.MatchString(environment) {
		return errors.New(usage)
	}
	if _, err := ready(ctx, "shiso-job-transfer-"+*name); err != nil {
		return err
	}
	return here.removeTransfer(ctx, environment, in, out)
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
	if state, _ := s.activeState(ctx, unit+".service"); state != "" && state != "inactive" && state != "failed" {
		return fmt.Errorf("%s is running: wait until it has ended", unit)
	}
	return nil
}

func (s server) activeState(ctx context.Context, unit string) (string, error) {
	text, err := s.systemctl(ctx, "show", "--property=ActiveState", "--", unit)
	return strings.TrimPrefix(strings.TrimSpace(text), "ActiveState="), err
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

// odooService is what a running Odoo says about itself: its user, its odoo.conf and what it uses.
func (s server) odooService(ctx context.Context, unit string) (p properties, who accountOf, path string, set odooSettings, err error) {
	if !service.MatchString(unit) {
		return nil, who, "", set, fmt.Errorf("--unit %q is not the name of a service", unit)
	}
	if p, who, err = s.serviceUnit(ctx, unit); err != nil {
		return nil, who, "", set, err
	}
	raw, _, err := s.readSmall("/proc/"+p.one("MainPID")+"/cmdline", 0)
	if err != nil {
		return nil, who, "", set, err
	}
	argv := strings.Split(strings.TrimRight(string(raw), "\x00"), "\x00")
	if path, err = namedConf(unit, argv); err != nil {
		return nil, who, "", set, err
	}
	conf, _, err := s.readSmall(path, 0)
	if err != nil {
		return nil, who, "", set, err
	}
	// The process chose the path: nothing of another file goes into an error that SHISO reads.
	if !isOdooConf(conf) {
		return nil, who, "", set, fmt.Errorf("%s is not an odoo.conf: it has no [options]", path)
	}
	set, err = settings(argv, conf, who.name, s.dataDefault(who))
	return p, who, path, set, err
}

// namedConf is the odoo.conf that the command line names. The process chose it: it goes on only as a plain path.
func namedConf(unit string, argv []string) (string, error) {
	path := configPath(argv)
	if path == "" {
		return "", fmt.Errorf("%s does not name its odoo.conf: add -c /full/path/odoo.conf to its command", unit)
	}
	return path, checkPath("the odoo.conf in the command of "+unit, path)
}

// dataDefault is where an Odoo of this user keeps its files when nothing names a folder.
func (s server) dataDefault(who accountOf) string {
	if info, err := os.Stat(s.at(who.home)); err == nil && info.IsDir() {
		return filepath.Join(who.home, ".local/share/Odoo")
	}
	return "/var/lib/odoo"
}

// isOdoo: the start line, which only root writes, or what runs, so that an Odoo behind a start script keeps its backups.
func (s server) isOdoo(p properties) error {
	if slices.ContainsFunc(startLines(p), startsOdoo) {
		return nil
	}
	running, err := s.running(p)
	if err != nil || slices.ContainsFunc(running, func(r process) bool { return startsOdoo(r.argv) }) {
		return err
	}
	return fmt.Errorf("%s is not an Odoo: neither its start line nor what runs in it starts one", p.one("Id"))
}

// inspect fills in what the running service says about itself, and what PostgreSQL says about the database.
func (s server) inspect(ctx context.Context, u *backupUnit) (accountOf, error) {
	p, who, conf, set, err := s.odooService(ctx, u.Service)
	if err != nil {
		return who, err
	}
	// Every unit that is added makes systemd read all of them again.
	if err := errors.Join(s.unitIsRoots(ctx, u.Service, p, who), s.isOdoo(p)); err != nil {
		return who, err
	}
	u.Conf = conf
	u.User, u.Role, u.Socket, u.Port = who.name, set.Role, set.Socket, set.Port
	// Both are a client's, and go into the reasons below.
	if err := errors.Join(checkPath("db_host of "+u.Service, set.Socket), checkPath("data_dir of "+u.Service, filepath.Clean(set.DataDir))); err != nil {
		return who, err
	}
	if info, err := os.Lstat(s.at(set.Socket)); err != nil || !info.IsDir() || s.filesRoot(set.Socket) != set.Socket {
		return who, fmt.Errorf("the socket folder %s is not there, is a link, or somebody other than root can replace it: Odoo's db_host must name the server's own folder, such as /run/postgresql", set.Socket)
	}
	if info, err := os.Stat(s.at(fmt.Sprintf("%s/.s.PGSQL.%d", set.Socket, set.Port))); err != nil || info.Mode()&fs.ModeSocket == 0 {
		return who, fmt.Errorf("no PostgreSQL socket in %s for port %d: a database in a container or on another server cannot be backed up by this job", set.Socket, set.Port)
	}
	if !database.MatchString(u.Database) {
		return who, fmt.Errorf("--database %q is not a name that Odoo accepts", u.Database)
	}
	// The one time a link is followed: a filestore on another disk. The result is shown to the administrator.
	store := filepath.Join(set.DataDir, "filestore")
	if _, err := os.Stat(s.at(store)); err != nil {
		return who, fmt.Errorf("the filestore of %s: %w", u.Service, err)
	}
	store = s.realFolder(store)
	if err := checkPath("the filestore of "+u.Service, store); err != nil {
		return who, err
	}
	if info, err := os.Lstat(s.at(filepath.Join(store, u.Database))); err != nil || !info.IsDir() {
		return who, fmt.Errorf("%s has no folder for the database %q (a link is not one)", store, u.Database)
	}
	// systemd opens the job's folders as root, also below one that is closed to Odoo's user.
	for _, path := range []string{set.Socket, filepath.Join(store, u.Database)} {
		if err := s.mayEnter(who, path); err != nil {
			return who, fmt.Errorf("the user %s cannot reach %s, which its Odoo is set to use: %w", who.name, path, err)
		}
	}
	// Last: a socket that Odoo's user cannot reach is said as that.
	if u.noLogin, err = s.databaseOfOdoo(ctx, *u, set, who); err != nil {
		return who, err
	}
	if u.shared, err = s.sameRoleElsewhere(ctx, u.Service, who, set); err != nil {
		return who, err
	}
	u.FilesRoot = s.filesRoot(store)
	u.Filestore, err = filepath.Rel(u.FilesRoot, store)
	return who, err
}

// databaseOfOdoo: the database is one that this Odoo serves, its role owns it, and it is an Odoo's. PostgreSQL is asked,
// not only odoo.conf, which deployed code can write. noLogin: nothing shows that the job can log in as that role.
func (s server) databaseOfOdoo(ctx context.Context, u backupUnit, set odooSettings, who accountOf) (noLogin bool, err error) {
	if !account.MatchString(set.Role) { // it goes into a question to PostgreSQL
		return false, fmt.Errorf("db_user of %s is not a name that can be used here", u.Service)
	}
	asking, stop := context.WithTimeout(ctx, s.limit/2)
	defer stop()
	pg, err := s.databasesOf(asking, set, who)
	if err != nil {
		return false, err
	}
	owned := slices.ContainsFunc(pg.databases, func(d databaseOf) bool { return d.name == u.Database && d.owned && !d.template })
	if !owned || len(set.Databases) > 0 && !slices.Contains(set.Databases, u.Database) {
		return false, fmt.Errorf("the database %q does not belong to the Odoo of %s: its role %s has to own it, and db_name has to name it when it names any", u.Database, u.Service, set.Role)
	}
	about, err := s.about(asking, pg.owner, set, u.Database)
	if err != nil {
		return false, fmt.Errorf("nobody can say whether the database %q is an Odoo's: %w", u.Database, err)
	}
	if !about.Odoo {
		return false, fmt.Errorf("%q is no database of an Odoo's: it has no table ir_module_module that the database's owner owns", u.Database)
	}
	rules, err := s.readRules(asking, pg.owner, set)
	return err != nil || !rules.letsIn(who.name, set.Role, u.Database), nil
}

// mayEnter asks, as who, whether he gets into the folder.
func (s server) mayEnter(who accountOf, path string) error {
	if s.reach != nil {
		return s.reach(who, path)
	}
	u, err := user.Lookup(who.name)
	if err != nil {
		return err
	}
	return reaches(u, path)
}

// reaches is an error when who cannot get into the folder at path.
func reaches(who *user.User, path string) error {
	return asUser(who, func() error { return unix.Stat(path+"/.", new(unix.Stat_t)) }) // needs the right to enter path itself
}

// asUser runs ask with who's rights to files. No program is started as who for that: it would run in root's terminal
// and folder, and who could stop it, look into it, take it over, or answer for it. A thread of this process asks
// instead, with who's rights to files and still root's in everything else. It is locked and never given back, so it
// ends with the question.
func asUser(who *user.User, ask func() error) error {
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
			return ask()
		}()
	}()
	return <-answer
}

// rootOnly: a real folder in which only root can create, rename or replace anything.
func (s server) rootOnly(path string) bool {
	info, err := os.Lstat(s.at(path))
	if err != nil || !info.IsDir() || info.Mode().Perm()&0o022 != 0 {
		return false
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && int(st.Uid) == s.uid
}

// filesRoot is the deepest folder on the way to path of which only root can change what it is.
func (s server) filesRoot(path string) string {
	at := "/"
	for _, name := range strings.Split(strings.Trim(path, "/"), "/") {
		if !s.rootOnly(at) {
			break
		}
		at = filepath.Join(at, name)
	}
	return at
}

// inside: a is b or lies below it.
func inside(a, b string) bool { return a == b || strings.HasPrefix(a, b+"/") }

// ownerOf is who owns what stands at path, a link itself and not what it leads to.
func (s server) ownerOf(path string) (info fs.FileInfo, uid, gid string, err error) {
	if info, err = os.Lstat(s.at(path)); err != nil {
		return nil, "", "", err
	}
	if s.owner != nil {
		uid, gid = s.owner(path, info)
		return info, uid, gid, nil
	}
	st := info.Sys().(*syscall.Stat_t)
	return info, strconv.Itoa(int(st.Uid)), strconv.Itoa(int(st.Gid)), nil
}

// groupInUse: the folder of this job, or of another backup job that is allowed here, belongs to the group. SHISO
// numbers its environments itself, so on a server that belonged to another one the name alone says nothing.
func (s server) groupInUse(u backupUnit, gid string) bool {
	folders := []string{u.Folder}
	for _, j := range s.installed() {
		folders = append(folders, j.folder)
	}
	return slices.ContainsFunc(folders, func(folder string) bool {
		_, _, group, err := s.ownerOf(folder)
		return err == nil && group == gid
	})
}

// madeForTransfers: the comment of the user says that this program made it, and the group is its own.
func (s server) madeForTransfers(ctx context.Context, name, gid string) bool {
	who, err := s.account(ctx, name)
	return err == nil && who.gid == gid && who.comment == transferComment
}

// databaseFile stands in a backup folder and says whose backups it holds. It stays with them when the job goes.
const databaseFile = "database"

// sameDatabase: a complete backup removes the ones before it, so a folder that holds the backups of one database is
// never given to another one.
func (s server) sameDatabase(u backupUnit) error {
	entries, err := os.ReadDir(s.at(u.Folder))
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !slices.ContainsFunc(entries, func(e fs.DirEntry) bool { return backup.IsFinished(e.Name()) }) {
		return nil
	}
	raw, _, err := s.readSmall(filepath.Join(u.Folder, databaseFile), unix.O_NOFOLLOW)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	had := strings.TrimSpace(string(raw))
	for _, j := range s.installed() { // a folder of an older version of this program has no such file
		if _, name, ok := strings.Cut(j.description, ": database "); had == "" && ok && j.unit == u.unit() {
			had = name
		}
	}
	// Odoo's user can write that folder: what is no name of a database counts as nothing, and is not repeated.
	if !database.MatchString(had) {
		had = ""
	}
	switch {
	case had == "" && s.approve != nil:
		return fmt.Errorf("%s holds backups, and nothing says of which database: move them away first", u.Folder)
	case had != "" && had != u.Database:
		called, _ := calledLike(had)
		return fmt.Errorf("%s holds backups of another database, %s, which the next backup of %s would remove: move them away first", u.Folder, called, u.Database)
	}
	return nil
}

// checkFolder looks at the backup folder before anything is made. What is there already must be a backup
// folder of this job or empty: the command gives the folder away.
func (s server) checkFolder(u backupUnit, uid, gid string) error {
	if err := checkPath(theFolder, u.Folder); err != nil {
		return err
	}
	store := filepath.Join(u.FilesRoot, u.Filestore)
	if inside(u.Folder, store) || inside(store, u.Folder) {
		return errors.New(theFolder + " must be outside Odoo's filestore")
	}
	if err := outsideOurs(theFolder, u.Folder); err != nil {
		return err
	}
	for _, other := range s.installed() {
		if backup := strings.HasPrefix(other.unit, "shiso-job-backup-"); backup && other.unit != u.unit() && (inside(u.Folder, other.folder) || inside(other.folder, u.Folder)) {
			return fmt.Errorf("%s is used by %s", theFolder, other.unit)
		}
	}
	if err := s.parents(u.Folder); err != nil {
		return fmt.Errorf("%s: %w", theFolder, err)
	}
	info, owner, group, err := s.ownerOf(u.Folder)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !info.IsDir() {
		return fmt.Errorf("%s %s is a link or a file", theFolder, u.Folder)
	}
	entries, err := os.ReadDir(s.at(u.Folder))
	if err != nil {
		return err
	}
	if ours := owner == uid && group == gid; len(entries) > 0 && !ours {
		if s.approve == nil {
			return fmt.Errorf("%s %s is not empty and not a backup folder of this environment", theFolder, u.Folder)
		}
		// A move leaves the folders: the new SHISO can give an environment and a database the same numbers.
		return withLines{fmt.Errorf("%s is not empty and not a backup folder of this environment. An earlier SHISO may have left it: move it away on the server, and check again. %s", u.Folder, seeLast),
			linesFor([]reached{{lines: "mv " + u.Folder + " " + u.Folder + ".old"}})}
	}
	return s.sameDatabase(u)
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
		if s.onTheWay != nil {
			s.onTheWay(at)
		}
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
	given, path := path, s.at(path)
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
	chown := s.chown
	if chown == nil {
		chown = func(_ string, fd, uid, gid int) error { return unix.Fchown(fd, uid, gid) }
	}
	if err := chown(given, fd, int(u), int(g)); err != nil {
		return err
	}
	return unix.Fchmod(fd, mode)
}

// The program catches Ctrl-C and would read on (cmd/shiso-agent), so the question listens for it too: it is a no.
func confirmed(in io.Reader, out io.Writer) error {
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(stop)
	// What waits at a terminal was typed before this question and answers nothing. A pipe has no such queue, and keeps it.
	if f, ok := in.(*os.File); ok {
		_ = unix.IoctlSetInt(int(f.Fd()), unix.TCFLSH, unix.TCIFLUSH)
	}
	fmt.Fprint(out, "\nType yes to go on: ")
	answer := make(chan string, 1)
	go func() {
		line, _ := bufio.NewReader(in).ReadString('\n')
		answer <- line
	}()
	select {
	case line := <-answer:
		if strings.TrimSpace(line) == "yes" {
			return nil
		}
	case <-stop:
		fmt.Fprintln(out)
	}
	return errors.New("nothing was changed")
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

func (u backupUnit) sayShared(out io.Writer) {
	if u.shared != "" {
		fmt.Fprintf(out, "\nSHARED: the database role of this backup may not be this Odoo's alone, so no lines for pg_ident.conf and pg_hba.conf are given:\n%s", u.shared)
	}
}

// allowBackup is the part "backup" of a setup.
func (s server) allowBackup(ctx context.Context, u backupUnit, environment, agent string, in io.Reader, out io.Writer) error {
	if !environmentID.MatchString(environment) {
		return fmt.Errorf("--environment %q is not the number of an environment in SHISO", environment)
	}
	unit := u.unit() + ".service"
	transferUnit := filepath.Join(unitDir, "shiso-job-transfer-e"+environment+".service")
	before := s.see(filepath.Join(unitDir, unit), transferUnit, helper.DefaultConfig, linesPath)
	who, err := s.inspect(ctx, &u)
	if err != nil {
		return err
	}
	agentUser, err := s.account(ctx, agent)
	if err != nil {
		return err
	}
	transfer := "shiso-transfer-" + environment
	gid, err := s.lone(ctx, transfer)
	if err != nil {
		return err
	}
	// A setup also takes a group by the comment of its user: a move takes that group's name away. A command goes by the folders.
	if gid != "" && !(s.approve != nil && s.madeForTransfers(ctx, transfer, gid)) && !s.groupInUse(u, gid) {
		return withLines{fmt.Errorf("the group %[1]s is there already, and this program did not make it: no backup folder here has it. It can read the backups of an earlier environment %[2]s, perhaps of another SHISO. "+
			"If they are of this environment, and lie elsewhere, name the folder above them with job allow server --backup-folder. If not, give the user and the group another name, and check again. %[3]s", transfer, environment, seeLast),
			linesFor([]reached{{lines: fmt.Sprintf("usermod -l shiso-old-%[2]s %[1]s; groupmod -n shiso-old-%[2]s %[1]s", transfer, gid)}})}
	}
	if err := s.checkFolder(u, who.uid, gid); err != nil {
		return err
	}
	if err := u.check(); err != nil {
		return err
	}
	// Before anything is made: a refusal leaves nothing behind.
	for _, dir := range []string{requestDir, RequestFolder(unit)} {
		info, err := os.Lstat(s.at(dir))
		if err == nil && (!info.IsDir() || dir == requestDir && !s.rootOnly(dir)) {
			return fmt.Errorf("%s is a link or a file, or somebody other than root can write there", dir)
		}
	}
	ticks, err := s.ticksUnder(ctx, environment)
	if err != nil {
		return err
	}
	if err := s.idle(ctx, "shiso-job-transfer-e"+environment); err != nil {
		return err
	}
	job, err := s.transferOf(ctx, environment, gid, "", &u)
	if err != nil {
		return err
	}
	store := filepath.Join(u.FilesRoot, u.Filestore)
	if i := slices.IndexFunc(job.copies, func(c string) bool { return inside(c, store) || inside(store, c) }); i >= 0 {
		return fmt.Errorf("--copies-to %s and the filestore %s cannot hold each other", job.copies[i], store)
	}
	text := u.render()
	if !ticks.changes() && s.backupIsThere(ctx, u, gid, who, agentUser) && s.transferIsThere(ctx, job) {
		fmt.Fprintln(out, "Everything is as this command would make it: nothing changes.")
		u.sayShared(out)
		return nil
	}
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
	u.sayShared(out)
	// Never for a role that another user's Odoo uses: the lines would let this user in as it.
	if u.noLogin && u.shared == "" {
		paste(out, linesFor([]reached{{lines: u.loginHint()}}))
	}
	job.say(out)
	ticks.say(out)
	lock, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()

	if err := s.systemUser(ctx, transfer, "--comment", transferComment); err != nil {
		return err
	}
	if gid, err = s.lone(ctx, transfer); err != nil || gid == "" {
		return errors.Join(err, fmt.Errorf("the group %s was not made", transfer))
	}
	// The group reads finished backups and nothing else: it has no right to write here.
	if err := s.ownFolder(u.Folder, who.uid, gid, backupFolderMode); err != nil {
		return err
	}
	if err := writeFile(s.at(filepath.Join(u.Folder, databaseFile)), u.Database+"\n", 0o644); err != nil {
		return err
	}
	if err := s.ownFolder(requestDir, "0", "0", 0o755); err != nil {
		return err
	}
	if err := s.ownFolder(RequestFolder(unit), agentUser.uid, who.gid, 0o750); err != nil {
		return err
	}
	if err := replaceFile(s.at(filepath.Join(unitDir, unit)), text); err != nil {
		return err
	}
	if err := s.startable(ctx, unit); err != nil {
		return err
	}
	job.gid = gid // the group may be new
	if err := s.makeTransfer(ctx, job); err != nil {
		return err
	}
	if err := s.writeTicks(ctx, ticks); err != nil {
		return err
	}
	fmt.Fprintf(out, "\nSHISO can now start %s and %s.\n", unit, job.unit())
	return nil
}

const backupFolderMode = 0o2750

// theFolder names the backup folder in a refusal: nobody types it.
const theFolder = "the backup folder"

// backupIsThere: all of it is as allowBackup would make it.
func (s server) backupIsThere(ctx context.Context, u backupUnit, gid string, who, agent accountOf) bool {
	named, _, _ := s.readSmall(filepath.Join(u.Folder, databaseFile), unix.O_NOFOLLOW)
	return gid != "" && string(named) == u.Database+"\n" && s.jobIsThere(ctx, u.unit()+".service", u.render()) &&
		s.foldersAre(folder{u.Folder, who.uid, gid, 0o2750}, folder{RequestFolder(u.unit()), agent.uid, who.gid, 0o750})
}

// jobIsThere: the unit has this text, systemd has read it, the helper may start it, and the agent can ask for it.
func (s server) jobIsThere(ctx context.Context, unit, text string) bool {
	there, _ := s.readOwn(filepath.Join(unitDir, unit))
	drop, _ := s.readOwn(agentDropIn)
	conf, err := os.ReadFile(s.at(helper.DefaultConfig))
	after, wrong := listed(string(conf), unit, true, nil)
	unread, unknown := s.unread(ctx, unit)
	agentUnread, agentUnknown := s.unread(ctx, agentUnit)
	return errors.Join(err, wrong, unknown, agentUnknown) == nil && !unread && !agentUnread && after == string(conf) &&
		string(there) == text && string(drop) == agentDropInText
}

// foldersAre: each of them is there with its owner and mode.
func (s server) foldersAre(folders ...folder) bool {
	for _, f := range folders {
		info, uid, gid, err := s.ownerOf(f.path)
		mode := uint32(0)
		if err == nil {
			mode = uint32(info.Mode().Perm())
			if info.Mode()&fs.ModeSetgid != 0 {
				mode |= 0o2000
			}
		}
		if err != nil || !info.IsDir() || mode != f.mode || uid != f.uid || gid != f.gid {
			return false
		}
	}
	return true
}

// lone is the number of a group in which only the user of the same name may be, "" when there is none. A member could read
// the backups that pass through its folder.
func (s server) lone(ctx context.Context, name string) (gid string, err error) {
	line, err := s.run(ctx, 0, "getent", "group", name)
	if err != nil {
		if strings.Contains(err.Error(), "exit status 2") { // getent: there is none
			return "", nil
		}
		return "", err
	}
	// name:password:number:members
	f := strings.Split(strings.TrimSpace(line), ":")
	if len(f) != 4 {
		return "", fmt.Errorf("the group %s cannot be read", name)
	}
	if f[3] != "" {
		return "", fmt.Errorf("the group %s has members (%s): only the user of the same name may be in it", name, f[3])
	}
	return f[2], nil
}

// systemUser makes a user, with a group of the same name, that nobody can log in as.
func (s server) systemUser(ctx context.Context, name string, options ...string) error {
	if _, err := s.account(ctx, name); err == nil {
		return nil
	}
	_, err := s.run(ctx, 0, "useradd", append(options, "--system", "--user-group", "--home-dir", "/nonexistent", "--no-create-home", "--shell", "/usr/sbin/nologin", name)...)
	return err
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
	return s.putConfig(ctx, string(before), after)
}

// putConfig writes the helper's configuration and restarts it. When it does not come back, it gets the old one again.
func (s server) putConfig(ctx context.Context, before, after string) error {
	conf := s.at(helper.DefaultConfig)
	if after != before {
		if err := replaceFile(conf, after); err != nil {
			return err
		}
	}
	if _, err := s.systemctl(ctx, "daemon-reload"); err != nil {
		return err
	}
	if err := s.restartHelper(ctx); err != nil {
		return errors.Join(err, replaceFile(conf, before), s.restartHelper(ctx))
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

// hasUnit: a job of that name is installed, whatever it is for.
func (s server) hasUnit(unit string) bool {
	return slices.ContainsFunc(s.installed(), func(j installedJob) bool { return j.unit == unit })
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
	var ticks ticking
	if m := backupOfEnvironment.FindStringSubmatch(u.unit()); m != nil {
		var err error
		if ticks, err = s.ticksUnder(ctx, m[1]); err != nil {
			return err
		}
	}
	// The transfer job of the environment goes with its last backup, and loses this folder otherwise.
	// removeServer takes every job away by itself, also with a helper's configuration that nobody can read.
	var job transferJob
	if _, _, gid, err := s.ownerOf(found.folder); err == nil && !s.taking {
		if environment := s.transferWithGroup(ctx, gid); environment != "" {
			if err := s.idle(ctx, "shiso-job-transfer-e"+environment); err != nil {
				return err
			}
			var err error
			if job, err = s.transferOf(ctx, environment, gid, u.unit(), nil); err != nil {
				return err
			}
		}
	}
	fmt.Fprintf(out, "%s: %s.\nIts unit goes and SHISO can no longer start it. The backups in %s stay, with their user and group.\n", unit, found.description, found.folder)
	switch {
	case job.environment == "":
	case len(job.backups) == 0:
		fmt.Fprintf(out, "It is the last backup of environment %s here: %s goes too.\n", job.environment, job.unit())
	default:
		fmt.Fprintf(out, "%s is made anew, without this folder.\n", job.unit())
	}
	ticks.say(out)
	lock, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()
	if m := backupOfEnvironment.FindStringSubmatch(u.unit()); m != nil { // one named by hand says no environment
		if err := s.removedByHandOf(m[1]); err != nil {
			return err
		}
	}
	// The transfer job first: a removal that is cut off then finds the backup job still there, and can be run again.
	switch {
	case job.environment == "":
	case len(job.backups) == 0:
		err = s.dropTransfer(ctx, job.environment)
	default:
		err = s.makeTransfer(ctx, job)
	}
	if err != nil {
		return err
	}
	// The unit goes last: as long as it is there, the removal can be run again.
	if err := s.writeTicks(ctx, ticks); err != nil {
		return err
	}
	if err := s.unlist(ctx, unit); err != nil {
		return err
	}
	if err := os.RemoveAll(s.at(RequestFolder(unit))); err != nil {
		return err
	}
	if err := os.Remove(s.at(filepath.Join(unitDir, unit))); err != nil || s.taking {
		return err
	}
	_, err = s.systemctl(ctx, "daemon-reload")
	return err
}

// unlist takes the unit off the helper's lists, unless removeServer did it for all of them.
func (s server) unlist(ctx context.Context, unit string) error {
	if s.taking {
		return nil
	}
	return s.listUnit(ctx, unit, false)
}
