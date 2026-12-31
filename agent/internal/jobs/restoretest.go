package jobs

import (
	"cmp"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"text/template"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/restoretest"
	"github.com/shiso-dev/shiso/agent/internal/parts"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	restoreDir  = "/var/lib/shiso-restoretest" // one folder per environment; only the test's own user can write in its files
	testComment = "SHISO restore test"         // in passwd, by which the command knows a user that it made
)

// restoreUnit is everything the unit of a restore test says.
type restoreUnit struct {
	homes                      [][2]string // the users of this server and their home folders
	Name, Environment, Service string
	Port                       int         // of the live PostgreSQL
	Closed                     []string    // odoo.conf and the live files, by every name they have
	Code                       [][2]string // folders the test may read, and what was mounted there
	others                     []neighbourFile
	unseen                     []string // services of which the setup cannot say what an Odoo there keeps
}

func (u restoreUnit) unit() string   { return "shiso-job-restoretest-" + u.Name }
func (u restoreUnit) User() string   { return "shiso-test-" + u.Environment }
func (u restoreUnit) Folder() string { return restoreDir + "/" + u.Environment }
func (u restoreUnit) Files() string  { return u.Folder() + "/files" }

// Root is an empty folder in which the unit builds what the test sees.
func (u restoreUnit) Root() string { return u.Folder() + "/root" }

// restoreCommand is `job remove restoretest`. A restore test is set up by the setup job.
func restoreCommand(ctx context.Context, args []string, in io.Reader, out io.Writer) error {
	var u restoreUnit
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.StringVar(&u.Name, "name", "", "")
	if err := f.Parse(args); err != nil || f.NArg() > 0 {
		return errors.New(usage)
	}
	if !jobName.MatchString(u.Name) {
		return fmt.Errorf("--name %q: up to 40 small letters, digits and hyphens", u.Name)
	}
	if _, err := ready(ctx, u.unit()); err != nil {
		return err
	}
	if err := here.removeRestoreTest(ctx, u, in, out); err != nil {
		return errors.New(onTerminal(err))
	}
	return nil
}

// restoreTestOf is the name of the environment's restore test, "" when it has none.
func (s server) restoreTestOf(environment string) string {
	for _, j := range s.installed() {
		name, ok := strings.CutPrefix(j.unit, "shiso-job-restoretest-")
		if m := restoreOfEnvironment.FindStringSubmatch(j.description); ok && m != nil && m[1] == environment {
			return name
		}
	}
	return ""
}

// restorePart is the restore test of an environment: its job is named by the environment's number. One that was
// allowed by hand keeps its name.
func (s server) restorePart(ctx context.Context, environment int64, o statement.Setup, out io.Writer) error {
	u := restoreUnit{Environment: fmt.Sprint(environment), Service: o.Unit}
	there := s.restoreTestOf(u.Environment)
	u.Name = cmp.Or(there, "e"+u.Environment)
	if err := s.idle(ctx, u.unit()); err != nil {
		return err
	}
	s.ticks = &o
	if o.Action == "remove" {
		if !s.hasUnit(u.unit()) {
			return s.allowService(ctx, environment, o, out)
		}
		description := "SHISO restore test of " + o.Unit + ": environment " + u.Environment
		if !slices.ContainsFunc(s.installed(), func(j installedJob) bool { return j.unit == u.unit() && j.description == description }) {
			return fmt.Errorf("a restore test of %s is not set up for environment %d", o.Unit, environment)
		}
		return s.removeRestoreTest(ctx, u, strings.NewReader(""), out)
	}
	conf, err := s.helperConfig()
	if err != nil {
		return err
	}
	return s.allowRestoreTest(ctx, u, o.RestoreTest.Code, conf.AgentUser, strings.NewReader(""), out)
}

func (s server) allowRestoreTest(ctx context.Context, u restoreUnit, code []string, agent string, in io.Reader, out io.Writer) error {
	if !environmentID.MatchString(u.Environment) {
		return fmt.Errorf("--environment %q is not the number of an environment in SHISO", u.Environment)
	}
	unit := u.unit() + ".service"
	before := s.see(filepath.Join(unitDir, unit), helper.DefaultConfig, linesPath)
	old, err := s.restoreBeside(ctx, u)
	if err != nil {
		return err
	}
	who, err := s.inspectCode(ctx, &u, code)
	if err != nil {
		return err
	}
	agentUser, err := s.account(ctx, agent)
	if err != nil {
		return err
	}
	for _, dir := range []string{u.Files(), u.Root(), RequestFolder(unit)} { // before anything is made
		if err := s.parents(dir); err != nil {
			return err
		}
		if info, err := os.Lstat(s.at(dir)); err == nil && !info.IsDir() {
			return fmt.Errorf("%s is a link or a file", dir)
		}
	}
	ticks, err := s.ticksUnder(ctx, u.Environment)
	if err != nil {
		return err
	}
	open, err := s.toOpen(ctx, u, old, who)
	if err != nil {
		return err
	}
	text := u.render()
	if !ticks.changes() && !open.missing && s.restoreIsThere(ctx, u, text, agentUser) {
		fmt.Fprintln(out, "Everything is as this command would make it: nothing changes.")
		sayUnseen(out, u.unseen)
		return nil
	}
	fmt.Fprintf(out, `SHISO may restore backups of this environment here and test them in a closed place, and nothing else about it:

  environment  %s, service %s
  reads        %s
  never reads  %s
  works in     %s, which every test empties

Look at the folders that it reads. This command knows the live files of the Odoos that run as services here and the usual
folder of PostgreSQL, but not the data of another program.

The test has no network and sees no other file of this server. This command makes the user and group %s, which gets the
right to read in the folders of code what %s can read already, and the folders %s and %s,
allows %s in %s, and restarts the helper. The unit, %s/%s:

%s`, u.Environment, u.Service, strings.Join(u.folders(), "\n               "), strings.Join(u.Closed, "\n               "), u.Files(),
		u.User(), who.name, u.Folder(), RequestFolder(unit), unit, helper.DefaultConfig, unitDir, unit, text)
	sayUnseen(out, u.unseen)
	ticks.say(out)
	lock, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := s.idle(ctx, u.unit()); err != nil {
		return err
	}
	if err := s.makeRestoreTest(ctx, u, text, old, agentUser, open.files); err != nil {
		return err
	}
	if err := s.writeTicks(ctx, ticks); err != nil {
		return err
	}
	fmt.Fprintf(out, "\nSHISO can now start %s.\n", unit)
	return nil
}

// restoreFolders are those of the job, with their owner. gid is that of the test's own group.
func (s server) restoreFolders(u restoreUnit, gid string, agent accountOf) []folder {
	return []folder{{restoreDir, "0", "0", 0o755}, {u.Folder(), "0", "0", 0o755}, {u.Root(), "0", "0", 0o755}, {u.Files(), "0", gid, 0o2770},
		{requestDir, "0", "0", 0o755}, {RequestFolder(u.unit() + ".service"), agent.uid, gid, 0o2770}} // the test takes its request away
}

// restoreIsThere: all but the rights in the code is as makeRestoreTest would make it.
func (s server) restoreIsThere(ctx context.Context, u restoreUnit, text string, agent accountOf) bool {
	who, err := s.account(ctx, u.User())
	return err == nil && s.jobIsThere(ctx, u.unit()+".service", text) && s.foldersAre(s.restoreFolders(u, who.gid, agent)...)
}

// makeRestoreTest writes everything. The unit comes first: it says that the user, the folders and the rights are ours,
// for the next setup and for its removal, also when this one is cut off.
func (s server) makeRestoreTest(ctx context.Context, u restoreUnit, text string, old restoreUnit, agent accountOf, open map[fileID]bool) error {
	unit := u.unit() + ".service"
	if who, err := s.account(ctx, u.User()); err == nil {
		for _, folder := range old.folders() {
			if err := s.unshareFrom(folder, who, stored); !slices.Contains(u.folders(), folder) && err != nil {
				return s.inFolder(folder, err)
			}
		}
	}
	if err := replaceFile(s.at(filepath.Join(unitDir, unit)), text); err != nil {
		return err
	}
	if err := s.systemUser(ctx, u.User(), "--comment", testComment); err != nil {
		return err
	}
	who, err := s.account(ctx, u.User())
	if err != nil {
		return err
	}
	for _, f := range s.restoreFolders(u, who.gid, agent) {
		if err := s.ownFolder(f.path, f.uid, f.gid, f.mode); err != nil {
			return err
		}
	}
	uid, err := strconv.ParseUint(who.uid, 10, 32)
	if err != nil {
		return err
	}
	for _, folder := range u.folders() {
		if err := share(s.at(folder), uint32(uid), s.allAt(u.Closed), func(path string, f *os.File, was, list []aclEntry) error {
			if id, err := idOf(f); (err != nil || !open[id]) && !slices.Equal(was, list) {
				return s.codeFile(folder, path, "its files changed while the setup ran: check again")
			}
			return stored(path, f, was, list)
		}); err != nil {
			return s.inFolder(folder, err)
		}
	}
	return s.startable(ctx, unit)
}

func (s server) allAt(paths []string) (all []string) {
	for _, p := range paths {
		all = append(all, s.at(p))
	}
	return all
}

func (s server) unshareFrom(folder string, who accountOf, write listWrite) error {
	uid, err := strconv.ParseUint(who.uid, 10, 32)
	if err != nil {
		return err
	}
	return unshare(s.at(folder), uint32(uid), write)
}

// fileID is a file, whatever its names.
type fileID struct{ disk, number uint64 }

func idOf(f *os.File) (fileID, error) {
	var st unix.Stat_t
	err := unix.Fstat(int(f.Fd()), &st)
	return fileID{uint64(st.Dev), st.Ino}, err
}

// isReadOnly: the disk on which path lies is one that this process may not write, as the setup job sees /usr, /home
// and /root.
func (s server) isReadOnly(path string) bool {
	if s.readOnly != nil {
		return s.readOnly(path)
	}
	var st unix.Statfs_t
	return unix.Statfs(path, &st) == nil && st.Flags&unix.ST_RDONLY != 0
}

// inFolder keeps the name of a file out of an error: Odoo's user chooses the names below a folder of code.
func (s server) inFolder(folder string, err error) error {
	if err == nil || errors.As(err, new(withLines)) {
		return err
	}
	why := "a file in it cannot be opened or closed for the test"
	if errors.Is(err, errThroughLink) {
		why = "the way to it goes through a link"
	}
	return withLines{fmt.Errorf("%s: %s. %s", folder, why, seeLast), linesFor([]reached{{lines: "# " + spelled(err.Error())}})}
}

// unclosable is a folder or file of an Odoo that stays closed and cannot be named in the unit. Its user chooses the name.
func unclosable(path string) error {
	return withLines{errors.New("an Odoo of this server keeps files under a name that the unit cannot close, or that is not there. " + seeLast),
		linesFor([]reached{{lines: "# " + spelled(path)}})}
}

// codeFile is a refusal about one file of a folder of code. Odoo's user chooses the names in there, so the name is
// for the server alone.
func (s server) codeFile(folder, path, why string) error {
	return withLines{fmt.Errorf("%s: %s. %s", folder, why, seeLast), linesFor([]reached{{lines: "# " + spelled(strings.TrimPrefix(path, s.root))}})}
}

const notWritable = "it has files that not everybody can read, and the setup job may not write there (it keeps /usr, /home and /root read-only). Keep the code outside these folders, or let everybody read it, then check again"

// opening is what a setup of a restore test does in the folders of code.
type opening struct {
	files   map[fileID]bool // those that not everybody can read: the only ones that may get an entry
	missing bool            // the test's user lacks an entry
}

// toOpen looks at the folders of code and writes nothing. A file is opened only when the user of this Odoo can read it
// already, asked as that user along the whole path, and only when it has one name: a second one can be a closed file's.
func (s server) toOpen(ctx context.Context, u, old restoreUnit, odoo accountOf) (all opening, err error) {
	all.files = map[fileID]bool{}
	uid := uint64(aclNobody) // no user yet: nothing has an entry of its
	if who, err := s.account(ctx, u.User()); err == nil {
		if uid, err = strconv.ParseUint(who.uid, 10, 32); err != nil {
			return all, err
		}
		for _, folder := range old.folders() { // what goes back has to be writable too
			if slices.Contains(u.folders(), folder) {
				continue
			}
			if err := s.unshareFrom(folder, who, s.writable(folder)); err != nil {
				return all, s.inFolder(folder, err)
			}
		}
	}
	for _, folder := range u.folders() {
		var paths []string
		var ids []fileID
		if err := share(s.at(folder), uint32(uid), s.allAt(u.Closed), func(path string, f *os.File, was, list []aclEntry) error {
			info, err := f.Stat()
			if err != nil {
				return err
			}
			id, err := idOf(f)
			if err != nil {
				return err
			}
			if !info.IsDir() && info.Sys().(*syscall.Stat_t).Nlink > 1 {
				return s.codeFile(folder, path, "a file in it that not everybody can read has a second name, which can be that of a closed file")
			}
			if !slices.Equal(was, list) {
				all.missing = true
				if s.isReadOnly(path) {
					return s.codeFile(folder, path, notWritable)
				}
			}
			all.files[id] = true
			paths, ids = append(paths, path), append(ids, id)
			return nil
		}); err != nil {
			return all, s.inFolder(folder, err)
		}
		if path, err := s.mayRead(odoo, paths, ids); err != nil {
			return all, s.codeFile(folder, path, fmt.Sprintf("the user %s cannot read everything in it, and the test gets no more than its Odoo has", odoo.name))
		}
	}
	return all, nil
}

// writable is a listWrite that writes nothing, and is an error on a disk that may not be written.
func (s server) writable(folder string) listWrite {
	return func(path string, _ *os.File, _, _ []aclEntry) error {
		if s.isReadOnly(path) {
			return s.codeFile(folder, path, notWritable)
		}
		return nil
	}
}

// mayRead asks, as who, whether he can read each of these files. It names the first that he cannot.
func (s server) mayRead(who accountOf, paths []string, ids []fileID) (string, error) {
	if len(paths) == 0 {
		return "", nil
	}
	if s.reach != nil { // the tests are not root
		for _, path := range paths {
			if err := s.reach(who, strings.TrimPrefix(path, s.root)); err != nil {
				return path, err
			}
		}
		return "", nil
	}
	u, err := user.Lookup(who.name)
	if err != nil {
		return paths[0], err
	}
	at := ""
	err = asUser(u, func() error {
		for i, path := range paths {
			at = path
			if err := opens(path, ids[i]); err != nil {
				return err
			}
		}
		return nil
	})
	return at, err
}

// opens is an error when path, opened for reading, is not this file, or cannot be opened or entered.
func opens(path string, id fileID) error {
	f, err := os.OpenFile(path, os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0)
	if err != nil {
		return err
	}
	defer f.Close()
	now, err := idOf(f)
	if err == nil && now != id {
		err = errors.New("another file is there now")
	}
	if info, failed := f.Stat(); err == nil && failed == nil && info.IsDir() {
		err = unix.Stat(path+"/.", new(unix.Stat_t))
	}
	return err
}

var (
	codeOption      = regexp.MustCompile(` --code (\S+?):`)
	environmentLine = regexp.MustCompile(`(?m)^User=shiso-test-([0-9]+)$`)
)

// installedRestoreTest reads back what the command wrote into a unit.
func (s server) installedRestoreTest(name string) (u restoreUnit, found bool) {
	u.Name = name
	text, err := s.readOwn(unitDir + "/" + u.unit() + ".service")
	m := environmentLine.FindSubmatch(text)
	if err != nil || m == nil {
		return u, false
	}
	u.Environment = string(m[1])
	for _, c := range codeOption.FindAllSubmatch(text, -1) {
		u.Code = append(u.Code, [2]string{string(c[1])})
	}
	return u, true
}

func (u restoreUnit) folders() (all []string) {
	for _, c := range u.Code {
		all = append(all, c[0])
	}
	return all
}

// restoreBeside finds the unit of an earlier run. Without one, a user that is there must be the one that the removal left:
// somebody else made any other, for something that a test may not get.
func (s server) restoreBeside(ctx context.Context, u restoreUnit) (old restoreUnit, err error) {
	// Before anything else, every time: a member of the group reads what a test restores.
	gid, err := s.lone(ctx, u.User())
	if err != nil {
		return old, err
	}
	for _, j := range s.installed() {
		name, ok := strings.CutPrefix(j.unit, "shiso-job-restoretest-")
		if !ok {
			continue
		}
		other, _ := s.installedRestoreTest(name)
		switch {
		case name == u.Name && other.Environment != u.Environment:
			return old, fmt.Errorf("--name %s belongs to environment %s here: take another name, or remove that one first", u.Name, other.Environment)
		case name != u.Name && other.Environment == u.Environment:
			return old, fmt.Errorf("--environment %s is allowed here already, as %s", u.Environment, j.unit)
		case name == u.Name:
			return other, nil
		}
	}
	who, err1 := s.account(ctx, u.User())
	left := err1 == nil && gid != "" && who.comment == testComment && who.gid == gid
	if (err1 == nil || gid != "") && !left {
		var rename []string
		if err1 == nil {
			rename = append(rename, fmt.Sprintf("usermod -l shiso-old-%s %s", who.uid, u.User()))
		}
		if gid != "" {
			rename = append(rename, fmt.Sprintf("groupmod -n shiso-old-%s %s", gid, u.User()))
		}
		return old, withLines{fmt.Errorf("the user or group %s is there already, and this program did not make it: give it another name on the server, and check again. %s", u.User(), seeLast),
			linesFor([]reached{{lines: strings.Join(rename, "; ")}})}
	}
	return old, nil
}

// inspectCode asks the running Odoo what has to stay closed, and looks at the folders of code. It gives Odoo's user.
func (s server) inspectCode(ctx context.Context, u *restoreUnit, code []string) (accountOf, error) {
	p, who, conf, set, err := s.odooService(ctx, u.Service)
	if err != nil {
		return who, err
	}
	// Every unit that is added makes systemd read all of them again.
	if err := errors.Join(s.unitIsRoots(ctx, u.Service, p, who), s.isOdoo(p)); err != nil {
		return who, err
	}
	if u.homes, err = s.homes(); err != nil {
		return who, err
	}
	u.Port = set.Port
	var confs []string // may lie beside the code, where the unit hides it
	closed := func(path string, isConf bool) error {
		real, err := s.real(path)
		if err != nil {
			return err
		}
		for _, name := range []string{filepath.Clean(path), real} {
			if err := checkPath("a path that stays closed", name); err != nil {
				return err
			}
			u.Closed = append(u.Closed, name)
			if isConf {
				confs = append(confs, name)
			}
		}
		return nil
	}
	for i, path := range []string{conf, set.DataDir, set.DataDir + "/filestore"} {
		if err := closed(path, i == 0); err != nil {
			return who, unclosable(path)
		}
	}
	// The process says what it likes about itself. The start line is root's: what it names stays closed too.
	for _, argv := range startLines(p) {
		path := configPath(argv)
		if !startsOdoo(argv) || path == "" {
			continue
		}
		paths := []string{path}
		if text, _, err := s.readSmall(path, 0); err == nil && isOdooConf(text) {
			if set, err := readSettings(argv, text, who.name, s.dataDefault(who)); err == nil && filepath.IsAbs(set.DataDir) {
				paths = append(paths, set.DataDir, set.DataDir+"/filestore")
			}
		}
		for i, path := range paths {
			if err := closed(path, i == 0); err != nil && !errors.Is(err, fs.ErrNotExist) {
				return who, unclosable(path)
			}
		}
	}
	others, unseen, err := s.otherOdoos(ctx, u.Service, who)
	u.unseen = unseen
	if err != nil {
		return who, err
	}
	for _, n := range others {
		real, err := s.real(n.path)
		if err != nil {
			continue // one that never ran has no data folder
		}
		for _, name := range []string{filepath.Clean(n.path), real} {
			u.others = append(u.others, neighbourFile{n.unit, name, n.conf})
		}
	}
	for _, folder := range code {
		real, err := s.codeAt(*u, who, folder, confs)
		if err != nil {
			return who, err
		}
		source, err := restoretest.SourceIn(s.at(mountTable), real)
		if err != nil {
			return who, err
		}
		if err := errors.Join(checkPath("--code", real), checkPath("the place of --code on its disk", source)); err != nil {
			return who, err
		}
		if !slices.Contains(u.folders(), real) {
			u.Code = append(u.Code, [2]string{real, source})
		}
	}
	if len(u.Code) == 0 {
		return who, errors.New("--code FOLDER is missing: once for each folder with code of this Odoo, its Python included")
	}
	mounts, err := restoretest.Mounts(s.at(mountTable))
	if err != nil {
		return who, err
	}
	// Of the other Odoos only what would be in the test needs closing. The rest is named nowhere.
	for _, n := range u.others {
		if !s.inTest(ground(mounts), *u, n.path) {
			continue
		}
		if checkPath("a path that stays closed", n.path) != nil {
			return who, unclosable(n.unit + ": " + n.path)
		}
		u.Closed = append(u.Closed, n.path)
	}
	slices.Sort(u.Closed)
	u.Closed = slices.Compact(u.Closed)
	return who, nil
}

// libraryFolders are those that the unit puts into the test beside /usr.
var libraryFolders = []string{"/bin", "/sbin", "/lib", "/lib64"}

// inTest: path lies below something that the unit puts into the test. What is or holds a folder of the system, or is a
// folder right in /usr, is left as it is: the test could not run without it.
func (s server) inTest(g ground, u restoreUnit, path string) bool {
	system := append([]string{"/usr"}, libraryFolders...)
	for _, folder := range system {
		if _, holds := g.overlap(path, s.realFolder(folder)); holds {
			return false
		}
	}
	if info, err := os.Stat(s.at(path)); err == nil && info.IsDir() && filepath.Dir(path) == "/usr" {
		return false
	}
	return slices.ContainsFunc(append(system, u.folders()...), func(folder string) bool {
		in, _ := g.overlap(path, s.realFolder(folder))
		return in
	})
}

// neighbourFile is an odoo.conf or a data folder of another Odoo.
type neighbourFile struct {
	unit, path string
	conf       bool
}

// codeAt is where a folder of code really is. The name is judged before the disk is looked at, and one answer covers
// all that Odoo's user cannot reach: the setup runs as root, and says nothing of what only root sees.
func (s server) codeAt(u restoreUnit, who accountOf, folder string, confs []string) (string, error) {
	if err := checkPath("--code", folder); err != nil {
		return "", err
	}
	judged := func(rules func(restoreUnit, string, []string) error, path string) error {
		if err := rules(u, path, confs); err != nil {
			return fmt.Errorf("--code %s: %w", folder, err)
		}
		return nil
	}
	if err := judged(s.codeName, folder); err != nil {
		return "", err
	}
	unreachable := fmt.Errorf("--code %s: it is not there, is no folder, or the user %s cannot reach it: the test gets no more than its Odoo has", folder, who.name)
	if s.mayEnter(who, folder) != nil {
		return "", unreachable
	}
	real, err := s.real(folder)
	if err != nil || s.mayEnter(who, real) != nil { // a link can be changed between the two looks
		return "", unreachable
	}
	return real, judged(s.checkCode, real)
}

// otherOdoos are the odoo.conf and the data folders of every other Odoo that is a service here: they are not for the
// test either.
// One that runs as the same user and cannot be read is an error, because nothing would keep its files from the test;
// a service that cannot be seen in full, or holds another Odoo whose files nobody can see, is named in unseen.
func (s server) otherOdoos(ctx context.Context, unit string, who accountOf) (files []neighbourFile, unseen []string, err error) {
	names, err := s.everyService(ctx)
	if err != nil {
		return nil, nil, err
	}
	all, err := s.units(ctx, names...)
	if err != nil {
		return nil, nil, err
	}
	accounts := map[string]accountOf{who.name: who, who.uid: who}
	for _, p := range all {
		if p.one("Id") == unit || p.one("LoadState") != "loaded" {
			continue
		}
		running, unread := s.running(p)
		if !slices.ContainsFunc(startLines(p), startsOdoo) && !slices.ContainsFunc(running, func(r process) bool { return startsOdoo(r.argv) }) {
			if unread != nil { // an Odoo can be among what was not read
				unseen = append(unseen, p.one("Id"))
			}
			continue
		}
		hidden := false // one of the same user that nobody can read
		missed := false // one of any user
		// look reads one Odoo of the unit, which runs as the user of this name or number.
		look := func(argv []string, name string) (read bool) {
			user, err := s.account(ctx, name)
			path := configPath(argv)
			if err == nil && path != "" {
				if text, _, err := s.readSmall(path, 0); err == nil && isOdooConf(text) {
					set, err := readSettings(argv, text, user.name, s.dataDefault(user))
					if read = err == nil && filepath.IsAbs(set.DataDir); read {
						id := p.one("Id")
						files = append(files, neighbourFile{id, path, true}, neighbourFile{id, set.DataDir, false},
							neighbourFile{id, set.DataDir + "/filestore", false})
					}
				}
			}
			hidden = hidden || !read && (err != nil || user.uid == who.uid)
			missed = missed || !read
			return read
		}
		running = slices.DeleteFunc(running, func(r process) bool { return !startsOdoo(r.argv) || strings.HasPrefix(r.argv[0], "odoo: ") })
		known := false
		for _, r := range running {
			known = look(r.argv, r.uids[1]) || known
		}
		// What a start line leaves open says nothing when the Odoo that runs there is known.
		was, wasMissed := hidden, missed
		for _, argv := range startLines(p) {
			if startsOdoo(argv) {
				look(argv, s.accountOfUnit(ctx, p, accounts).name)
			}
		}
		if known {
			hidden, missed = was, wasMissed
		}
		if hidden || unread != nil && s.accountOfUnit(ctx, p, accounts).uid == who.uid {
			err = errors.Join(err, fmt.Errorf("%s is an Odoo of the user %s too, and nobody can see which files are its: name its odoo.conf with -c /full/path/odoo.conf in its command", p.one("Id"), who.name))
		}
		if missed || unread != nil {
			unseen = append(unseen, p.one("Id"))
		}
	}
	return files, unseen, err
}

// sayUnseen: the names of the services can be those of clients, so only the server shows them.
func sayUnseen(out io.Writer, unseen []string) {
	if len(unseen) == 0 {
		return
	}
	fmt.Fprintf(out, "\nNOT CLOSED: %d other service(s) of this server cannot be seen in full, or run an Odoo whose files nobody can see.\n", len(unseen))
	paste(out, "# "+strings.Join(unseen, "\n# "))
}

// real is path without links, when something is there.
func (s server) real(path string) (string, error) {
	if _, err := os.Stat(s.at(path)); err != nil {
		return "", err
	}
	return s.realFolder(path), nil
}

// systemFolders hold more than code, or what a unit makes itself.
var systemFolders = []string{"/etc", "/run", "/proc", "/sys", "/dev", "/boot", "/root", "/tmp", "/var/tmp"}

const mountTable = "/proc/self/mountinfo"

func (s server) checkCode(u restoreUnit, path string, confs []string) error {
	if info, err := os.Stat(s.at(path)); err != nil || !info.IsDir() {
		return errors.New("not a folder")
	}
	return s.codeName(u, path, confs)
}

// codeName is what a folder's name says against it, without a look at the folder.
func (s server) codeName(u restoreUnit, path string, confs []string) error {
	if strings.Count(path, "/") < 2 {
		return errors.New("a folder of the first level holds more than code: name the folders in it")
	}
	mounts, err := restoretest.Mounts(s.at(mountTable))
	if err != nil {
		return err
	}
	g := ground(mounts)
	if below := g.below(path); len(below) > 0 {
		return fmt.Errorf("%s is mounted in it: name the folders with code one by one", below[0].At)
	}
	// Of /opt/shiso the block below says what may be read.
	ours := slices.DeleteFunc(parts.Paths(), func(p string) bool { return inside(p, "/opt/shiso") })
	for _, own := range slices.Concat(systemFolders, ours) { // the wider folder first: it is the one to name
		if in, holds := g.overlap(path, s.realFolder(own)); in || holds {
			return fmt.Errorf("%s is not for the code of an Odoo", own)
		}
	}
	if in, holds := g.overlap(path, s.realFolder("/opt/shiso")); in || holds {
		own := envDir + "/" + u.Environment
		if in, _ := g.overlap(path, s.realFolder(own)); !in {
			return fmt.Errorf("of /opt/shiso, only %s can hold code of this environment", own)
		}
	}
	// An entry in the access list of a private file shows as a right of the group, and ssh and PostgreSQL then refuse their
	// keys and passwords: Odoo would lose its own.
	for _, h := range u.homes {
		in, holds := g.overlap(path, h[1])
		if in && h[0] == "postgres" {
			return fmt.Errorf("it lies in %s, where PostgreSQL keeps its data", h[1])
		}
		if holds {
			return fmt.Errorf("it is or holds %s, the home of the user %s: name the folders with code one by one", h[1], h[0])
		}
	}
	for _, closed := range u.Closed {
		// The unit hides an odoo.conf by its name, so only one that has its name in this folder may lie here.
		hidden := slices.Contains(confs, closed) && inside(closed, path)
		if in, holds := g.overlap(path, closed); in || holds && !hidden {
			return fmt.Errorf("it is or holds %s, which stays closed: name the folders with code one by one", closed)
		}
	}
	for _, n := range u.others {
		// As above, one that the unit hides by its name may lie in the folder.
		if in, holds := g.overlap(path, n.path); in || holds && !(n.conf && inside(n.path, path)) {
			return withLines{errors.New("it is, holds or lies in what another Odoo of this server keeps, which stays closed: name the folders with code one by one. " + seeLast),
				linesFor([]reached{{lines: "# " + spelled(n.unit+": "+n.path)}})}
		}
	}
	for _, j := range s.installed() {
		if j.folder == "" {
			continue
		}
		if in, holds := g.overlap(path, s.realFolder(j.folder)); in || holds {
			return fmt.Errorf("%s uses %s", j.unit, j.folder)
		}
	}
	return nil
}

// homes are the home folders in /etc/passwd. Many a user of a service has "/", which says nothing.
func (s server) homes() (all [][2]string, err error) {
	text, err := os.ReadFile(s.at("/etc/passwd"))
	for line := range strings.Lines(string(text)) {
		if f := strings.Split(line, ":"); len(f) == 7 && filepath.IsAbs(f[5]) && s.realFolder(f[5]) != "/" {
			all = append(all, [2]string{f[0], s.realFolder(f[5])})
		}
	}
	return all, err
}

// ground is what is mounted on this server. A mount gives a folder a second name.
type ground []restoretest.Mount

// below is what is mounted somewhere in path.
func (g ground) below(path string) (all ground) {
	for _, m := range g {
		if m.At != path && inside(m.At, path) {
			all = append(all, m)
		}
	}
	return all
}

// overlap: path is other or lies in it, and path is other or holds it, by name or by the place on the disk. What is
// mounted in other belongs to it.
func (g ground) overlap(path, other string) (in, holds bool) {
	in, holds = inside(path, other), inside(other, path)
	place := restoretest.On(g, path).Place(path)
	places := []string{restoretest.On(g, other).Place(other)}
	for _, m := range g.below(other) {
		places = append(places, m.Place(m.At))
	}
	for _, p := range places {
		in, holds = in || inside(place, p), holds || inside(p, place)
	}
	return in, holds
}

// removeRestoreTest takes everything back but the user, as the removal of a backup leaves its group: a file that was moved
// out of a folder of code still names it, and the next user of this server could get its number.
func (s server) removeRestoreTest(ctx context.Context, u restoreUnit, in io.Reader, out io.Writer) error {
	unit := u.unit() + ".service"
	before := s.see(filepath.Join(unitDir, unit), helper.DefaultConfig, linesPath)
	u, found := s.installedRestoreTest(u.Name)
	if !found {
		return fmt.Errorf("there is no %s", unit)
	}
	ticks, err := s.ticksUnder(ctx, u.Environment)
	if err != nil {
		return err
	}
	if who, err := s.account(ctx, u.User()); err == nil {
		for _, folder := range u.folders() { // before anything goes
			if err := s.unshareFrom(folder, who, s.writable(folder)); errors.As(err, new(withLines)) {
				return withLines{fmt.Errorf("%s: the setup job may not write there. Take the restore test away on the server. %s", folder, seeLast),
					linesFor([]reached{{lines: "sudo shiso-agent job remove restoretest --name " + u.Name}})}
			}
		}
	}
	fmt.Fprintf(out, "%s: SHISO can no longer test backups of environment %s here. These go: its unit, the folder %s, and the right to read\n  %s\nThe user %s stays, without a login: the next user of this server could get its number, and read a file that was moved out of these folders. No backup is deleted.\n",
		unit, u.Environment, u.Folder(), strings.Join(u.folders(), "\n  "), u.User())
	ticks.say(out)
	lock, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := s.unlist(ctx, unit); err != nil {
		return err
	}
	if err := s.idle(ctx, u.unit()); err != nil { // the question may have waited for hours; from here on nothing starts it
		return fmt.Errorf("%w, and run this command again. SHISO cannot start it any more", err)
	}
	if err := s.removedByHandOf(u.Environment); err != nil {
		return err
	}
	// The ticks go before the unit, which goes last: as long as it is there, the removal can be run again.
	if err := s.writeTicks(ctx, ticks); err != nil {
		return err
	}
	if who, err := s.account(ctx, u.User()); err == nil {
		for _, folder := range u.folders() {
			if err := s.unshareFrom(folder, who, stored); err != nil {
				return fmt.Errorf("the right to read stays, and with it the unit: %w", s.inFolder(folder, err))
			}
		}
	}
	if err := errors.Join(os.RemoveAll(s.at(u.Folder())), os.RemoveAll(s.at(RequestFolder(unit)))); err != nil {
		return err
	}
	os.Remove(s.at(restoreDir))                                           // fails while another environment has its folder there
	if err := os.Remove(s.at(filepath.Join(unitDir, unit))); err != nil { // the last: until here the command can be run again
		return err
	}
	_, err = s.systemctl(ctx, "daemon-reload")
	return err
}

func (u restoreUnit) render() string {
	var b strings.Builder
	if err := restoreTemplate.Execute(&b, map[string]any{"U": u, "Request": RequestFolder(u.unit()), "Libraries": libraryFolders}); err != nil {
		panic(err) // the template and the fields are both compiled in
	}
	return b.String()
}

// What is not named here does not exist for the test: its root is an empty folder, and only the programs of the system,
// what they need of /etc, the folders of code and its own two are put there. InaccessiblePaths is a second wall, and
// the only one for an odoo.conf beside the code: with a root of its own, a path counts from there only with a plus.
//
// Socket files are no part of the network, so a network of its own does not close them. RestrictAddressFamilies is about
// socket() alone: io_uring can make one before Linux 7.0, and one of a socketpair() can be connected again, to
// any socket that takes datagrams. All three are closed. Whoever needs a pair takes a pipe, or 127.0.0.1.
// The kernel's keys are closed too: they outlive the job, and to find one the kernel can start a program of the server.
//
// PostgreSQL's own compiler does not work with MemoryDenyWriteExecute: the test switches it off. A crash leaves no core
// file, which would hold data of the client, outside. ExecStopPost empties the folder however the job ended, so nothing
// may keep it from starting: a folder of code that went away during the test does not (the job itself refuses then), and
// /tmp is memory that goes with the last process. With PrivateTmp a full one would stay, and count for the clean-up too.
// The names of the server's services, below /sys/fs/cgroup, can be names of clients.
var restoreTemplate = template.Must(template.New("restoretest").Parse(`# Made by the setup of this environment in SHISO. Set it up there again to change it.
[Unit]
Description=SHISO restore test of {{.U.Service}}: environment {{.U.Environment}}

[Service]
Type=exec
User={{.U.User}}
ExecStart=/usr/local/bin/shiso-agent job run restoretest --environment {{.U.Environment}} --port {{.U.Port}}{{range .U.Closed}} --closed {{.}}{{end}}{{range .U.Code}} --code {{index . 0}}:{{index . 1}}{{end}}
ExecStopPost=/usr/local/bin/shiso-agent job run restoretest --clean
RuntimeMaxSec=4h5min
TimeoutStopSec=10min
MemoryMax=1G
MemorySwapMax=0
OOMPolicy=stop
OOMScoreAdjust=500
CPUQuota=100%
TasksMax=128
LimitCORE=0
KillMode=control-group
UMask=0007
Nice=19
IOSchedulingClass=idle

RootDirectory={{.U.Root}}
MountAPIVFS=yes
ProtectSystem=strict
TemporaryFileSystem=/run:ro /dev/shm:mode=1777 /tmp:mode=1777 /var/tmp:mode=1777
BindReadOnlyPaths=/usr{{range .Libraries}} -{{.}}{{end}}
BindReadOnlyPaths=/etc/passwd /etc/group -/etc/hosts -/etc/nsswitch.conf -/etc/ld.so.cache -/etc/localtime -/etc/alternatives
{{range .U.Code}}BindReadOnlyPaths=-{{index . 0}}
{{end}}BindPaths={{.Request}}:/run/shiso-job/request
BindPaths={{.U.Files}}:/run/shiso-job/folder
InaccessiblePaths=-+/sys/fs/cgroup{{range .U.Closed}} -+{{.}}{{end}}
PrivateDevices=yes
PrivateNetwork=yes
PrivateIPC=yes
RestrictAddressFamilies=AF_INET AF_INET6
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectProc=invisible
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
RestrictRealtime=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@keyring io_uring_setup io_uring_enter io_uring_register socketpair
SystemCallErrorNumber=EPERM
`))
