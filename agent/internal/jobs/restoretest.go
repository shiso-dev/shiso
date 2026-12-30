package jobs

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/user"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"text/template"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/restoretest"
	"github.com/shiso-dev/shiso/agent/internal/parts"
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
}

func (u restoreUnit) unit() string   { return "shiso-job-restoretest-" + u.Name }
func (u restoreUnit) User() string   { return "shiso-test-" + u.Environment }
func (u restoreUnit) Folder() string { return restoreDir + "/" + u.Environment }
func (u restoreUnit) Files() string  { return u.Folder() + "/files" }

// Root is an empty folder in which the unit builds what the test sees.
func (u restoreUnit) Root() string { return u.Folder() + "/root" }

// restoreCommand is `job allow restoretest` and `job remove restoretest`.
func restoreCommand(ctx context.Context, verb string, args []string, in io.Reader, out io.Writer) error {
	var u restoreUnit
	var code several
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.StringVar(&u.Name, "name", "", "")
	if verb == "allow" {
		f.StringVar(&u.Environment, "environment", "", "")
		f.StringVar(&u.Service, "unit", "", "")
		f.Var(&code, "code", "")
	}
	if err := f.Parse(args); err != nil || f.NArg() > 0 {
		return errors.New(usage)
	}
	if !jobName.MatchString(u.Name) {
		return fmt.Errorf("--name %q: up to 40 small letters, digits and hyphens", u.Name)
	}
	conf, err := ready(ctx, u.unit())
	if err != nil {
		return err
	}
	if verb == "remove" {
		err = here.removeRestoreTest(ctx, u, in, out)
	} else {
		err = allowRestoreTest(ctx, u, code, conf.AgentUser, in, out)
	}
	if err != nil {
		return errors.New(plain(err.Error()))
	}
	return nil
}

func allowRestoreTest(ctx context.Context, u restoreUnit, code []string, agent string, in io.Reader, out io.Writer) error {
	if !environmentID.MatchString(u.Environment) {
		return fmt.Errorf("--environment %q is not the number of an environment in SHISO", u.Environment)
	}
	before := here.see(filepath.Join(unitDir, u.unit()+".service"))
	old, err := u.beside()
	if err != nil {
		return err
	}
	if _, err := here.lone(ctx, u.User()); err != nil {
		return err
	}
	if err := u.inspect(ctx, code); err != nil {
		return err
	}
	agentUser, err := user.Lookup(agent)
	if err != nil {
		return err
	}
	unit := u.unit() + ".service"
	for _, dir := range []string{u.Files(), u.Root(), RequestFolder(unit)} { // before anything is made
		if err := here.parents(dir); err != nil {
			return err
		}
		if info, err := os.Lstat(dir); err == nil && !info.IsDir() {
			return fmt.Errorf("%s is a link or a file", dir)
		}
	}
	text := u.render()
	fmt.Fprintf(out, `SHISO may restore backups of this environment here and test them in a closed place, and nothing else about it:

  environment  %s, service %s
  reads        %s
  never reads  %s
  works in     %s, which every test empties

Look at the folders that it reads. This command knows the live files of this Odoo and the usual folder of PostgreSQL, but
not the data of another Odoo or of another program.

The test has no network and sees no other file of this server. This command makes the user and group %s, which gets the
right to read the folders of code, and the folders %s and %s,
allows %s in %s, and restarts the helper. The unit, %s/%s:

%s`, u.Environment, u.Service, strings.Join(u.folders(), "\n               "), strings.Join(u.Closed, "\n               "), u.Files(),
		u.User(), u.Folder(), RequestFolder(unit), unit, helper.DefaultConfig, unitDir, unit, text)
	lock, err := here.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := here.idle(ctx, u.unit()); err != nil { // the question may have waited for hours
		return err
	}
	if err := u.make(ctx, text, old, agentUser); err != nil {
		return err
	}
	fmt.Fprintf(out, "\nSHISO can now start %s.\n", unit)
	return nil
}

// make writes everything. The unit comes first: it says that the user, the folders and the rights are ours, for the next
// run of the command and for its removal, also when this one is cut off.
func (u restoreUnit) make(ctx context.Context, text string, old restoreUnit, agent *user.User) error {
	unit := u.unit() + ".service"
	if who, err := user.Lookup(u.User()); err == nil {
		for _, folder := range old.folders() {
			if err := unshareFrom(folder, who); !slices.Contains(u.folders(), folder) && err != nil {
				return err
			}
		}
	}
	if err := replaceFile(filepath.Join(unitDir, unit), text); err != nil {
		return err
	}
	if err := here.systemUser(ctx, u.User(), "--comment", testComment); err != nil {
		return err
	}
	who, err := user.Lookup(u.User())
	if err != nil {
		return err
	}
	for _, f := range []folder{{restoreDir, "0", "0", 0o755}, {u.Folder(), "0", "0", 0o755}, {u.Root(), "0", "0", 0o755}, {u.Files(), "0", who.Gid, 0o2770},
		{requestDir, "0", "0", 0o755}, {RequestFolder(unit), agent.Uid, who.Gid, 0o2770}} { // the test takes its request away
		if err := here.ownFolder(f.path, f.uid, f.gid, f.mode); err != nil {
			return err
		}
	}
	uid, err := strconv.ParseUint(who.Uid, 10, 32)
	if err != nil {
		return err
	}
	for _, folder := range u.folders() {
		if err := share(folder, uint32(uid), u.Closed); err != nil {
			return err
		}
	}
	return here.startable(ctx, unit)
}

func unshareFrom(folder string, who *user.User) error {
	uid, err := strconv.ParseUint(who.Uid, 10, 32)
	if err != nil {
		return err
	}
	return unshare(folder, uint32(uid))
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

// beside finds the unit of an earlier run. Without one, a user that is there must be the one that the removal left:
// somebody else made any other, for something that a test may not get.
func (u restoreUnit) beside() (old restoreUnit, err error) {
	for _, j := range here.installed() {
		name, ok := strings.CutPrefix(j.unit, "shiso-job-restoretest-")
		if !ok {
			continue
		}
		other, _ := here.installedRestoreTest(name)
		switch {
		case name == u.Name && other.Environment != u.Environment:
			return old, fmt.Errorf("--name %s belongs to environment %s here: take another name, or remove that one first", u.Name, other.Environment)
		case name != u.Name && other.Environment == u.Environment:
			return old, fmt.Errorf("--environment %s is allowed here already, as %s", u.Environment, j.unit)
		case name == u.Name:
			return other, nil
		}
	}
	who, err1 := user.Lookup(u.User())
	group, err2 := user.LookupGroup(u.User())
	left := err1 == nil && err2 == nil && who.Name == testComment && who.Gid == group.Gid
	if (err1 == nil || err2 == nil) && !left {
		return old, fmt.Errorf("the user or group %s is there already, and this command did not make it", u.User())
	}
	return old, nil
}

// inspect asks the running Odoo what has to stay closed, and looks at the folders of code.
func (u *restoreUnit) inspect(ctx context.Context, code []string) error {
	_, _, conf, s, err := here.odooService(ctx, u.Service)
	if err != nil {
		return err
	}
	if u.homes, err = homes(); err != nil {
		return err
	}
	u.Port = s.Port
	var confs []string // may lie beside the code, where the unit hides it
	for i, p := range []string{conf, s.DataDir, s.DataDir + "/filestore"} {
		real, err := filepath.EvalSymlinks(p)
		if err != nil {
			return err
		}
		for _, name := range []string{filepath.Clean(p), real} {
			if err := checkPath("a path that stays closed", name); err != nil {
				return err
			}
			u.Closed = append(u.Closed, name)
			if i == 0 {
				confs = append(confs, name)
			}
		}
	}
	slices.Sort(u.Closed)
	u.Closed = slices.Compact(u.Closed)
	for _, folder := range code {
		if err := checkPath("--code", folder); err != nil {
			return err
		}
		real, err := filepath.EvalSymlinks(folder)
		if err != nil {
			return fmt.Errorf("--code: %w", err)
		}
		if err := u.checkCode(real, confs); err != nil {
			return fmt.Errorf("--code %s: %w", folder, err)
		}
		source, err := restoretest.Source(real)
		if err != nil {
			return err
		}
		if err := errors.Join(checkPath("--code", real), checkPath("the place of --code on its disk", source)); err != nil {
			return err
		}
		if !slices.Contains(u.folders(), real) {
			u.Code = append(u.Code, [2]string{real, source})
		}
	}
	if len(u.Code) == 0 {
		return errors.New("--code FOLDER is missing: once for each folder with code of this Odoo, its Python included")
	}
	return nil
}

// systemFolders hold more than code, or what a unit makes itself.
var systemFolders = []string{"/etc", "/run", "/proc", "/sys", "/dev", "/boot", "/root", "/tmp", "/var/tmp"}

func (u restoreUnit) checkCode(path string, confs []string) error {
	if info, err := os.Stat(path); err != nil || !info.IsDir() {
		return errors.New("not a folder")
	}
	if strings.Count(path, "/") < 2 {
		return errors.New("a folder of the first level holds more than code: name the folders in it")
	}
	mounts, err := restoretest.Mounts()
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
		if in, holds := g.overlap(path, resolved(own)); in || holds {
			return fmt.Errorf("%s is not for the code of an Odoo", own)
		}
	}
	if in, holds := g.overlap(path, resolved("/opt/shiso")); in || holds {
		own := envDir + "/" + u.Environment
		if in, _ := g.overlap(path, resolved(own)); !in {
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
	for _, j := range here.installed() {
		if j.folder == "" {
			continue
		}
		if in, holds := g.overlap(path, resolved(j.folder)); in || holds {
			return fmt.Errorf("%s uses %s", j.unit, j.folder)
		}
	}
	return nil
}

// homes are the home folders in /etc/passwd. Many a user of a service has "/", which says nothing.
func homes() (all [][2]string, err error) {
	text, err := os.ReadFile("/etc/passwd")
	for line := range strings.Lines(string(text)) {
		if f := strings.Split(line, ":"); len(f) == 7 && filepath.IsAbs(f[5]) && resolved(f[5]) != "/" {
			all = append(all, [2]string{f[0], resolved(f[5])})
		}
	}
	return all, err
}

// resolved is path without links, or path when it is not there.
func resolved(path string) string {
	if real, err := filepath.EvalSymlinks(path); err == nil {
		return real
	}
	return path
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
	before := s.see(filepath.Join(unitDir, unit))
	u, found := s.installedRestoreTest(u.Name)
	if !found {
		return fmt.Errorf("there is no %s", unit)
	}
	fmt.Fprintf(out, "%s: SHISO can no longer test backups of environment %s here. These go: its unit, the folder %s, and the right to read\n  %s\nThe user %s stays, without a login: the next user of this server could get its number, and read a file that was moved out of these folders. No backup is deleted.\n",
		unit, u.Environment, u.Folder(), strings.Join(u.folders(), "\n  "), u.User())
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
	if who, err := user.Lookup(u.User()); err == nil {
		for _, folder := range u.folders() {
			if err := unshareFrom(folder, who); err != nil {
				return fmt.Errorf("the right to read stays, and with it the unit: %w", err)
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
	if err := restoreTemplate.Execute(&b, map[string]any{"U": u, "Request": RequestFolder(u.unit())}); err != nil {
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
var restoreTemplate = template.Must(template.New("restoretest").Parse(`# Made by "shiso-agent job allow restoretest". Run that command again to change it.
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
BindReadOnlyPaths=/usr -/bin -/sbin -/lib -/lib64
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
