package jobs

// The fetch job of an environment: its user, its store, its request folder and its unit, which setting up
// deploys makes beside the deploy job. It has no list of its own: it reads that of the deploys, which only root can write.

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"text/template"

	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
)

const (
	fetchDir     = requestDir + "/fetch" // one store per environment, which only its user can enter
	fetchComment = "SHISO fetch"         // in passwd, by which the command knows a user that it made
	installLine  = "apt-get install -y git openssh-client ca-certificates"
)

// fetchName is named after the environment's number, never after the list: a list can be named by hand.
func fetchName(environment int64) string {
	return "shiso-job-fetch-e" + strconv.FormatInt(environment, 10)
}

func fetchStore(environment int64) string {
	return fetchDir + "/e" + strconv.FormatInt(environment, 10)
}

// serverList is what the fetch job may have: the list of its environment.
type serverList struct {
	s           server
	name        string
	environment int64
}

func (f serverList) Allowed() (fetch.Allowed, error) {
	l, err := f.s.readList(f.name)
	if err == nil && l.Environment != f.environment {
		err = fmt.Errorf("the list %s is not for environment %d", f.name, f.environment)
	}
	if err != nil {
		return fetch.Allowed{}, err
	}
	return fetch.Allowed{Environment: l.Environment, Repository: l.Repository, Submodules: l.Submodules, HostKeys: l.HostKeys}, nil
}

// RunFetch is `job run fetch`: the body of the unit, which root wrote.
func RunFetch(args []string, out io.Writer) int {
	var name, agent string
	var environment int64
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.Int64Var(&environment, "environment", 0, "")
	f.StringVar(&name, "name", "", "")
	f.StringVar(&agent, "agent", "", "")
	if f.Parse(args) != nil || f.NArg() > 0 || environment < 1 || !jobName.MatchString(name) || agent == "" {
		return 2
	}
	return fetch.Job{List: serverList{here, name, environment}, Request: RequestFolder(fetchName(environment)), Agent: agent,
		Store: fetchStore(environment), Out: out}.Run()
}

// fetchJob is what setting up deploys makes for the fetch.
type fetchJob struct {
	environment int64
	unit, text  string
	agentUID    string
}

// fetchAccount is the user of the environment's fetch job, when it is there. One that this program did not make is an
// error: it could be anybody's, and would get the code of the client.
func (s server) fetchAccount(ctx context.Context, environment int64) (who accountOf, there bool, err error) {
	name := fetch.User(environment)
	who, err = s.account(ctx, name)
	if err != nil {
		return accountOf{}, false, nil
	}
	if who.comment != fetchComment {
		return accountOf{}, false, fmt.Errorf("the user %s is there already, and this command did not make it", name)
	}
	return who, true, nil
}

// folders are those of the job, with their owner. The one of all stores is root's, and above the other two.
func (s server) fetchFolders(f fetchJob, who accountOf) []folder {
	root, group := strconv.Itoa(s.uid), strconv.Itoa(s.gid)
	return []folder{
		{fetchDir, root, group, 0o755},
		{fetchStore(f.environment), who.uid, who.gid, 0o700},
		{RequestFolder(f.unit), f.agentUID, who.gid, 0o750},
	}
}

// planFetch looks at what is there of the fetch job. It says what is not yet as it should be.
func (s server) planFetch(ctx context.Context, l List, agent string, agentUser accountOf) (f fetchJob, changed []string, err error) {
	if s.missing != nil {
		if names := s.missing(); len(names) > 0 {
			return f, nil, withLines{fmt.Errorf("this server lacks %s, which fetching code needs: install git, openssh-client and ca-certificates. %s",
				strings.Join(names, ", "), seeLast), linesFor([]reached{{lines: installLine}})}
		}
	}
	name := fetchName(l.Environment)
	if err := s.idle(ctx, name); err != nil {
		return f, nil, err
	}
	f = fetchJob{environment: l.Environment, unit: name + ".service", agentUID: agentUser.uid}
	confs, _, err := s.otherConfs(ctx, l, outOfSight) // the place job's look, at the same services, says what is unseen
	if err != nil {
		return f, nil, err
	}
	f.text = fetchText(l, agent, confs...)
	who, there, err := s.fetchAccount(ctx, l.Environment)
	if err != nil {
		return f, nil, err
	}
	if !there {
		changed = append(changed, "user "+fetch.User(l.Environment))
	} else if err := s.ownGroupOnly(ctx, who); err != nil {
		return f, nil, err
	}
	for _, d := range s.fetchFolders(f, who) {
		if err := s.parents(d.path); err != nil {
			return f, nil, err
		}
		info, uid, gid, err := s.ownerOf(d.path)
		if errors.Is(err, fs.ErrNotExist) {
			changed = append(changed, d.path)
			continue
		}
		if err != nil || !info.IsDir() {
			return f, nil, fmt.Errorf("%s is a link or a file", d.path)
		}
		if !there || uid != d.uid || gid != d.gid || info.Sys().(*syscall.Stat_t).Mode&0o7777 != d.mode {
			changed = append(changed, d.path)
		}
	}
	return f, changed, nil
}

// outOfSight are the folders that the fetch unit hides whole, or puts something of its own in.
var outOfSight = []string{"/srv", "/mnt", "/media", "/opt", "/var", "/run", "/home", "/root", "/tmp"}

// otherConfs are the odoo.conf of the other Odoos here that a job could read which does not see the folders in hidden.
// It is best effort: an Odoo whose files nobody can see, and one that comes later, are hidden by their permissions
// alone, until the next setup. unseen are the services of which it cannot be said what an Odoo there keeps.
func (s server) otherConfs(ctx context.Context, l List, hidden []string) (all, unseen []string, err error) {
	who, err := s.account(ctx, l.User)
	if err != nil {
		return nil, nil, nil
	}
	files, unseen, _ := s.otherOdoos(ctx, l.systemd(), who) // an Odoo that cannot be read is the restore test's to refuse
	for _, n := range files {
		if !n.conf {
			continue
		}
		names, err := s.inSight(n.unit, n.path, hidden)
		if err != nil {
			return nil, nil, err
		}
		all = append(all, names...)
	}
	all = slices.DeleteFunc(all, func(name string) bool { return name == l.Conf }) // the unit names it itself
	slices.Sort(all)
	return slices.Compact(all), unseen, nil
}

// inSight are the names of a file, its own and where it leads, that none of the folders hides: a link can lead out of
// what is hidden. A name that a unit cannot carry is refused: left out, the file would stay readable. It can be another
// client's, so it stays on the server, with the service whose it is.
func (s server) inSight(unit, path string, hidden []string) (names []string, err error) {
	real, err := s.real(path)
	if err != nil {
		return nil, nil // nobody can follow it, the job neither
	}
	for _, name := range []string{filepath.Clean(path), real} {
		gone := slices.ContainsFunc(hidden, func(folder string) bool { return inside(name, folder) })
		if gone {
			continue
		}
		if checkPath("an odoo.conf", name) != nil {
			return nil, unclosable(unit + ": " + name)
		}
		names = append(names, name)
	}
	return names, nil
}

// ownGroupOnly: the fetch job reads what its own user and group can, and nothing that a group more would add.
func (s server) ownGroupOnly(ctx context.Context, who accountOf) error {
	groups, err := s.groupsOf(ctx, who)
	if err != nil {
		return err
	}
	if slices.ContainsFunc(groups, func(group string) bool { return group != who.gid }) {
		return fmt.Errorf("the user %s of the fetch job has a group beside its own: take it out of that group, and take Group and SupplementaryGroups out of its unit", who.name)
	}
	return nil
}

// makeFetch makes the user and then its folders.
func (s server) makeFetch(ctx context.Context, f fetchJob) error {
	who, there, err := s.fetchAccount(ctx, f.environment)
	if err != nil {
		return err
	}
	if !there {
		if err := s.systemUser(ctx, fetch.User(f.environment), "--comment", fetchComment); err != nil {
			return err
		}
		if who, there, err = s.fetchAccount(ctx, f.environment); err != nil || !there {
			return errors.Join(err, fmt.Errorf("useradd made no user %s", fetch.User(f.environment)))
		}
	}
	for _, d := range s.fetchFolders(f, who) {
		if err := s.ownFolder(d.path, d.uid, d.gid, d.mode); err != nil {
			return err
		}
	}
	return nil
}

// removeFetchAlone removes the fetch job by its own command: it says what goes, asks, and holds the lock of the server.
// removeDeploy did both already when it calls removeFetch.
func (s server) removeFetchAlone(ctx context.Context, environment int64, in io.Reader, out io.Writer) error {
	name := fetchName(environment)
	before := s.see(filepath.Join(unitDir, name+".service"))
	fmt.Fprintf(out, "%s.service: the fetch job of environment %d goes, with its user and the code that it fetched. Releases stay.\n", name, environment)
	lock, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := s.idle(ctx, name); err != nil {
		return err
	}
	if err := s.removedByHand(environment); err != nil {
		return err
	}
	return s.removeFetch(ctx, environment)
}

// removeFetch takes the fetch job of an environment away, with the code that it fetched. What was placed as a release
// stays. All of it may be gone already.
func (s server) removeFetch(ctx context.Context, environment int64) error {
	unit := fetchName(environment) + ".service"
	// The files before the user: a later user could get its number, and with it the code. The unit last: while it is
	// there, the job can be removed again.
	if err := errors.Join(os.RemoveAll(s.at(RequestFolder(unit))), os.RemoveAll(s.at(fetchStore(environment)))); err != nil {
		return err
	}
	if _, there, err := s.fetchAccount(ctx, environment); err == nil && there { // one of somebody else's stays
		if _, err := s.run(ctx, 0, "userdel", fetch.User(environment)); err != nil {
			return err
		}
	}
	if err := gone(os.Remove(s.at(filepath.Join(unitDir, unit)))); err != nil {
		return err
	}
	return s.unlist(ctx, unit)
}

func fetchText(l List, agent string, hidden ...string) string {
	var b strings.Builder
	unit := fetchName(l.Environment)
	if err := fetchTemplate.Execute(&b, map[string]any{"L": l, "User": fetch.User(l.Environment), "Agent": agent, "Store": fetchStore(l.Environment),
		"Request": RequestFolder(unit), "List": listPath(l.Name), "Lists": listDir, "Hidden": hidden}); err != nil {
		panic(err) // the template and the fields are both compiled in
	}
	return b.String()
}

// The job reads what a Git host sends, which can be hostile, and Git has had flaws that run code. So it is a user of its
// own that has no other use, sees nothing of the server's data, and may start no program but the system's. It has a
// network and, in place of /run, only what finds names. PostgreSQL's socket is hidden with /run; its port on loopback is
// not, because the usual resolver listens there too.
var fetchTemplate = template.Must(template.New("fetch").Parse(`# Made by SHISO. To change it, set up the environment again in SHISO.
[Unit]
Description=SHISO fetch for environment {{.L.Environment}}

[Service]
Type=exec
User={{.User}}
ExecStart=/usr/local/bin/shiso-agent job run fetch --environment {{.L.Environment}} --name {{.L.Name}} --agent {{.Agent}}
RuntimeMaxSec=2h
TimeoutStopSec=60
MemoryMax=2G
MemorySwapMax=0
OOMPolicy=stop
OOMScoreAdjust=500
TasksMax=256
KillMode=control-group
UMask=0077
LimitCORE=0
Nice=10
IOSchedulingClass=idle

ProtectSystem=strict
TemporaryFileSystem=/run:ro /var:ro {{.Lists}}:ro
BindPaths={{.Store}}
BindReadOnlyPaths={{.Request}}
BindReadOnlyPaths={{.List}}
BindReadOnlyPaths=-/run/systemd/resolve -/run/resolvconf -/run/NetworkManager
InaccessiblePaths=-/srv -/mnt -/media -/opt -{{.L.Conf}}{{range .Hidden}} -{{.}}{{end}}
NoExecPaths=/ /usr/local /var/tmp {{.Store}}
ExecPaths=-/usr -/bin -/sbin -/lib -/lib64 -/usr/local/bin/shiso-agent
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
PrivateIPC=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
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
SystemCallFilter=~io_uring_setup io_uring_enter io_uring_register
SystemCallErrorNumber=EPERM
`))
