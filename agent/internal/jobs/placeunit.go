package jobs

// The place job of an environment: its request folder, the releases folder and its unit, which setting up deploys
// makes beside the deploy job and the fetch job.

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"text/template"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/place"
)

func placeName(environment int64) string {
	return strings.TrimSuffix(place.Unit(environment), ".service")
}

// RunPlace is `job run place`: the body of the unit, which root wrote.
func RunPlace(args []string, out io.Writer) int {
	var environment, group int64
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.Int64Var(&environment, "environment", 0, "")
	f.Int64Var(&group, "group", -1, "") // only close the environment's folder, and give it to this group
	if f.Parse(args) != nil || f.NArg() > 0 || environment < 1 {
		return 2
	}
	if group >= 0 {
		if err := serversView(); err != nil {
			fmt.Fprintln(os.Stderr, "place:", err)
			return 1
		}
		return here.closeFolder(List{Environment: environment}, group)
	}
	// An end from outside, as after the time limit, is noticed: what is half copied goes.
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM)
	defer stop()
	return here.runPlace(ctx, environment, out)
}

// serversView has this goroutine see the folders as the server does, not as the unit does. systemd gives the step
// before the job the unit's own folders too, its empty /opt/shiso/envs among them, so the way to the environment's
// folder could not be looked at there. No program is started for it, as the unit lets only this one start.
func serversView() error {
	runtime.LockOSThread() // for good: the program ends on this thread
	ns, err := os.Open("/proc/1/ns/mnt")
	if err != nil {
		return err
	}
	defer ns.Close()
	// A thread can change its view only when it shares its working folder with no other.
	if err := unix.Unshare(unix.CLONE_FS); err != nil {
		return err
	}
	return unix.Setns(int(ns.Fd()), unix.CLONE_NEWNS)
}

// closeFolder runs before the job and outside its sandbox, which can write in releases/ alone: it closes a folder of
// the environment that was left open.
func (s server) closeFolder(l List, group int64) int {
	// Nothing is made where somebody other than root chooses a way of the job. The job cannot tell: the parents that it
	// sees are those that systemd made for it.
	var err error
	for _, path := range []string{RequestFolder(place.Unit(l.Environment)), l.stateFolder(), l.folder(), fetchStore(l.Environment)} {
		err = errors.Join(err, s.parents(path))
	}
	if err == nil {
		err = s.ownFolder(l.folder(), strconv.Itoa(s.uid), strconv.FormatInt(group, 10), codeMode)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "place:", err)
		return 1
	}
	return 0
}

// runPlace opens the four folders of the job. On the way to each only root can write.
func (s server) runPlace(ctx context.Context, environment int64, out io.Writer) int {
	l := List{Environment: environment}
	job := place.Job{Environment: environment, UID: s.uid, Out: out}
	for _, f := range []struct {
		root  **os.Root
		path  string
		whole bool // nobody but root writes in it either
	}{
		{&job.Request, RequestFolder(place.Unit(environment)), false},
		{&job.Records, l.stateFolder(), true},
		{&job.Folder, l.folder(), true},
		{&job.Store, fetchStore(environment), false},
	} {
		folder, err := s.openOwn(f.path, f.whole)
		if err != nil {
			fmt.Fprintln(os.Stderr, "place:", err)
			return 1
		}
		defer folder.Close()
		*f.root = folder
	}
	return job.Run(ctx)
}

// placeOutOfSight are the folders that the place unit hides whole, or puts something of its own in. Not /opt: the job
// looks at the way to its folder there.
var placeOutOfSight = []string{"/srv", "/mnt", "/media", "/etc", "/var", "/run", "/home", "/root", "/tmp", "/opt/shiso/envs"}

// placeConfs are the odoo.conf that the place job could still read, that of its own Odoo among them. unseen is as for
// otherConfs.
func (s server) placeConfs(ctx context.Context, l List) (all, unseen []string, err error) {
	own, err := s.inSight(l.systemd(), l.Conf, placeOutOfSight)
	if err != nil {
		return nil, nil, err
	}
	others, unseen, err := s.otherConfs(ctx, l, placeOutOfSight)
	all = append(own, others...)
	slices.Sort(all)
	return slices.Compact(all), unseen, err
}

func placeText(environment int64, group string, hidden ...string) string {
	l := List{Environment: environment}
	var b strings.Builder
	if err := placeTemplate.Execute(&b, map[string]any{"Environment": environment, "Group": group, "Store": fetchStore(environment), "State": l.stateFolder(),
		"Folder": l.folder(), "Releases": l.releases(), "Hidden": hidden, "Request": RequestFolder(place.Unit(environment))}); err != nil {
		panic(err) // the template and the fields are both compiled in
	}
	return b.String()
}

func (l List) releases() string { return l.folder() + "/releases" }

// removePlace takes the place job of an environment away. The releases stay: Odoo runs from them. All of it may be gone
// already.
func (s server) removePlace(ctx context.Context, environment int64) error {
	unit := place.Unit(environment)
	if err := errors.Join(os.RemoveAll(s.at(RequestFolder(unit))), gone(os.Remove(s.at(filepath.Join(unitDir, unit))))); err != nil {
		return err
	}
	return s.unlist(ctx, unit)
}

var placeListed = fetchListed

// placeCommand is `job remove place --name eN`, as for the fetch job: a move to another SHISO removes each job by its
// own command.
func placeCommand(ctx context.Context, verb string, args []string, in io.Reader, out io.Writer) error {
	if verb != "remove" || len(args) != 2 || args[0] != "--name" || !placeListed.MatchString(args[1]) {
		return errors.New(usage)
	}
	if err := asRoot(); err != nil {
		return err
	}
	environment, _ := strconv.ParseInt(placeListed.FindStringSubmatch(args[1])[1], 10, 64) // at most 16 digits
	return here.removePlaceAlone(ctx, environment, in, out)
}

func (s server) removePlaceAlone(ctx context.Context, environment int64, in io.Reader, out io.Writer) error {
	name := placeName(environment)
	before := s.see(filepath.Join(unitDir, name+".service"))
	fmt.Fprintf(out, "%s.service: the place job of environment %d goes. Releases stay.\n", name, environment)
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
	return s.removePlace(ctx, environment)
}

// The job runs as root and reads a folder that another user writes. So it has one right of root's, to read what others
// own, and may write in the releases of its environment alone. It has no network and no socket of Docker, reads nothing
// of /etc, no other environment and no odoo.conf that the setup found, and may start no program but itself, which is one static file.
// NoExecPaths names every folder that is mounted here, as "/" does not reach them, and none that is emptied: systemd
// would mount the server's own one over the empty one. BindPaths, not BindReadOnlyPaths, so that the step before the job
// can close the folder.
var placeTemplate = template.Must(template.New("place").Parse(`# Made by SHISO. To change it, set up the environment again in SHISO.
[Unit]
Description=SHISO place for environment {{.Environment}}

[Service]
Type=exec
ExecStartPre=+/usr/local/bin/shiso-agent job run place --environment {{.Environment}} --group {{.Group}}
ExecStart=/usr/local/bin/shiso-agent job run place --environment {{.Environment}}
RuntimeMaxSec=20min
TimeoutStopSec=60
MemoryMax=1G
MemorySwapMax=0
OOMPolicy=stop
OOMScoreAdjust=500
TasksMax=64
KillMode=control-group
UMask=0077
LimitCORE=0
Nice=10
IOSchedulingClass=idle

ProtectSystem=strict
TemporaryFileSystem=/run:ro /var:ro /opt/shiso/envs:ro
BindReadOnlyPaths={{.Store}} {{.State}} {{.Request}}
BindPaths={{.Folder}}
ReadOnlyPaths={{.Folder}}
ReadWritePaths={{.Releases}}
InaccessiblePaths=-/srv -/mnt -/media -/etc{{range .Hidden}} -{{.}}{{end}}
NoExecPaths=/ /var/tmp {{.Folder}} {{.Releases}} {{.Store}} {{.State}} {{.Request}}
ExecPaths=/usr/local/bin/shiso-agent
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
PrivateNetwork=yes
PrivateIPC=yes
RestrictAddressFamilies=AF_UNIX
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_DAC_READ_SEARCH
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
`))
