package jobs

// The transfer job of an environment: it sends finished backups to storage. The setup of a backup makes it and the
// removal of the environment's last backup takes it away. It has its own user, whose only group is that of the
// environment's backups, which may read finished ones and write nothing in their folders.

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"text/template"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/jobs/secrets"
	"github.com/shiso-dev/shiso/agent/internal/jobs/transfer"
)

// transferRequests is where the unit shows the job its request folder.
const transferRequests = "/run/shiso-job/request"

// backupFolders is where the unit, which only root writes, names the folders of the environment's backups.
const backupFolders = "SHISO_BACKUP_FOLDERS"

// RunTransfer is `job run transfer`, the body of a transfer unit. The environment and the agent's user stand in the
// unit's command line, which only root writes: a request cannot name them.
func RunTransfer(ctx context.Context, args []string, out io.Writer) int {
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	environment := f.Int64("environment", 0, "")
	agent := f.String("agent", "", "")
	if err := f.Parse(args); err != nil || f.NArg() > 0 || *environment <= 0 || *agent == "" {
		return 2
	}
	take := func(names ...string) (map[string]string, error) {
		return secrets.Take(transferRequests, *agent, names...)
	}
	job := transfer.New(*environment, transferRequests, here, take, out)
	job.Backups = filepath.SplitList(os.Getenv(backupFolders))
	job.Invocation = os.Getenv("INVOCATION_ID")
	job.Run(ctx)
	return 0
}

// Folders are those that the server's administrator agreed for copies. They are the server's, so every environment
// has the same; without the yes there is none.
func (s server) Folders(int64) ([]string, error) {
	y, err := s.readYes()
	return y.Copies, err
}

// checkCopies looks at a folder of the server that copies may go to. The job writes there, so it must be nobody else's
// to swap and no part of what the job may only read or not see.
func (s server) checkCopies(folder, backups string) error {
	if err := errors.Join(checkPath("--copies-to", folder), outsideOurs("--copies-to", folder)); err != nil {
		return err
	}
	for _, closed := range []string{"/home", "/root", "/usr", "/boot"} {
		if inside(folder, closed) {
			return fmt.Errorf("--copies-to %s: the setup job keeps %s read-only and cannot let the job write there, choose a folder elsewhere", folder, closed)
		}
	}
	if inside(folder, backups) || inside(backups, folder) {
		return fmt.Errorf("--copies-to %s: the backup folder %s and the folder for copies cannot hold each other", folder, backups)
	}
	if err := s.parents(folder); err != nil {
		return fmt.Errorf("--copies-to: %w", err)
	}
	info, uid, _, err := s.ownerOf(folder)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return fmt.Errorf("--copies-to %s: there is no folder, make it first", folder)
	case err != nil:
		return err
	case !info.IsDir():
		return fmt.Errorf("--copies-to %s is a link or a file", folder)
	case uid != strconv.Itoa(s.uid) || info.Mode().Perm()&0o022 != 0:
		return fmt.Errorf("--copies-to %s must belong to root and not be writable by its group or open to everybody", folder)
	}
	return nil
}

// transferJob is the transfer job of one environment as it should be now. backups are the folders of the environment's
// backup jobs and confs the odoo.conf of each; with none there is no job.
type transferJob struct {
	environment                    string
	agent                          accountOf
	agentName, gid                 string
	backups, confs, copies, absent []string
}

func (t transferJob) name() string { return "shiso-job-transfer-e" + t.environment }
func (t transferJob) unit() string { return t.name() + ".service" }
func (t transferJob) user() string { return "shiso-transfer-" + t.environment }

var confLine = regexp.MustCompile(`(?m)^InaccessiblePaths=-/srv -/mnt -/media -(\S+)$`)

// transferOf reads what the transfer job of the environment is made of. without is a backup job that goes, and adds one
// that is about to be written. The backup jobs of an environment are those whose folder has the group gid.
func (s server) transferOf(ctx context.Context, environment, gid, without string, adds *backupUnit) (transferJob, error) {
	t := transferJob{environment: environment, gid: gid}
	conf, err := s.helperConfig()
	if err != nil {
		return t, err
	}
	t.agentName = conf.AgentUser
	if t.agent, err = s.account(ctx, conf.AgentUser); err != nil {
		return t, err
	}
	for _, j := range s.installed() {
		if !strings.HasPrefix(j.unit, "shiso-job-backup-") || j.unit == without || adds != nil && j.unit == adds.unit() || gid == "" {
			continue
		}
		if _, _, group, err := s.ownerOf(j.folder); err != nil || group != gid {
			continue
		}
		t.backups = append(t.backups, j.folder)
		text, _ := s.readOwn(filepath.Join(unitDir, j.unit+".service"))
		if m := confLine.FindSubmatch(text); m != nil {
			t.confs = append(t.confs, string(m[1]))
		}
	}
	if adds != nil {
		t.backups, t.confs = append(t.backups, adds.Folder), append(t.confs, adds.Conf)
	}
	slices.Sort(t.backups)
	slices.Sort(t.confs)
	t.confs = slices.Compact(t.confs)
	y, err := s.readYes()
	if errors.Is(err, fs.ErrNotExist) {
		return t, nil // a backup that was allowed by hand, before the yes: copies go to S3 storage only
	}
	if err != nil {
		return t, err
	}
	for _, c := range y.Copies {
		if _, err := os.Lstat(s.at(c)); errors.Is(err, fs.ErrNotExist) {
			t.absent = append(t.absent, c) // a disk that is not there does not stop the backups
			continue
		}
		if err := s.checkCopies(c, y.Backups); err != nil {
			return t, err
		}
		if i := slices.IndexFunc(t.backups, func(b string) bool { return inside(c, b) || inside(b, c) }); i >= 0 {
			return t, fmt.Errorf("--copies-to %s and the backup folder %s cannot hold each other", c, t.backups[i])
		}
		t.copies = append(t.copies, c)
	}
	return t, nil
}

// The job has a network and nothing else: no socket of PostgreSQL, Docker or the helper, no file of Odoo's, and of the
// server's folders only its environment's backups, read-only, and the folders agreed for copies. The resolver's
// folders are bound so that names are found although /run is hidden.
var transferTemplate = template.Must(template.New("transfer").Parse(`# Made by the setup of this environment in SHISO. Set it up there again to change it.
[Unit]
Description=SHISO transfer of backups: environment {{.Environment}}

[Service]
Type=exec
User={{.User}}
ExecStart=/usr/local/bin/shiso-agent job run transfer --environment {{.Environment}} --agent {{.Agent}}
Environment=SHISO_BACKUP_FOLDERS={{.Folders}}
RuntimeMaxSec=12h5min
TimeoutStopSec=10
MemoryMax=2G
MemorySwapMax=0
OOMScoreAdjust=500
TasksMax=64
KillMode=control-group
UMask=0077
Nice=10
IOSchedulingClass=idle
LimitCORE=0

ProtectSystem=strict
ProtectHome=tmpfs
TemporaryFileSystem=/run:ro /var:ro /srv:ro /mnt:ro /media:ro /etc/shiso-agent:ro
BindReadOnlyPaths=-/run/systemd/resolve -/run/resolvconf -/run/NetworkManager
BindReadOnlyPaths=-/etc/shiso-agent/server.json
BindReadOnlyPaths={{.Request}}:/run/shiso-job/request
{{range .Backups}}BindReadOnlyPaths=-{{.}}
{{end}}{{range .Copies}}BindPaths=-{{.}}/e{{$.Environment}}
{{end}}{{range .Confs}}InaccessiblePaths=-{{.}}
{{end}}PrivateTmp=yes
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
`))

func (t transferJob) render() string {
	var b strings.Builder
	err := transferTemplate.Execute(&b, map[string]any{"Environment": t.environment, "User": t.user(), "Agent": t.agentName,
		"Folders": strings.Join(t.backups, ":"), "Request": RequestFolder(t.unit()), "Backups": t.backups, "Copies": t.copies, "Confs": t.confs})
	if err != nil {
		panic(err) // the template and the fields are both compiled in
	}
	return b.String()
}

// say is what an administrator reads about the job before he says yes, after the text of its part.
func (t transferJob) say(out io.Writer) {
	fmt.Fprintf(out, "\nSHISO may also start the job that sends finished backups to storage, as the user %s. It reads the finished\nbackups and changes nothing there, and has the network.\n", t.user())
	for _, c := range t.copies {
		fmt.Fprintf(out, "It may write in %s/e%s, a folder of its own below the one agreed for this server.\n", c, t.environment)
	}
	for _, c := range t.absent {
		fmt.Fprintf(out, "%s was agreed for copies and is not there: it is left out until the next setup.\n", c)
	}
	fmt.Fprintf(out, "The unit, %s/%s:\n\n%s", unitDir, t.unit(), t.render())
}

// uidOf is the number of a user.
func (s server) uidOf(ctx context.Context, name string) (uint32, error) {
	who, err := s.account(ctx, name)
	if err != nil {
		return 0, err
	}
	uid, err := strconv.ParseUint(who.uid, 10, 32)
	return uint32(uid), err
}

// onFolder gives edit the access list of a folder for copies and stores what it answers. A folder that is gone has
// nothing to change.
func (s server) onFolder(folder string, edit func(f *os.File, list []aclEntry) ([]aclEntry, error)) error {
	f, err := os.OpenFile(s.at(folder), os.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW, 0)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	defer f.Close()
	was, err := getACL(f)
	var list []aclEntry
	if err == nil {
		list, err = edit(f, was)
	}
	if err == nil && !slices.Equal(was, list) {
		err = setACL(f, list)
	}
	if err != nil {
		return fmt.Errorf("%s: the transfer job cannot be let in or out: %w", folder, err)
	}
	return nil
}

// ownCopies makes the environment's folder below a folder for copies, which only its user can open, and lets that
// user pass through the folder above by its access list: a shared group would be one more group.
func (s server) ownCopies(folder, environment, uid, gid string) error {
	n, err := strconv.ParseUint(uid, 10, 32)
	if err != nil {
		return err
	}
	if err := s.ownFolder(copiesOf(folder, environment), uid, gid, 0o700); err != nil {
		return err
	}
	return s.onFolder(folder, func(_ *os.File, list []aclEntry) ([]aclEntry, error) {
		return withReader(list, uint32(n), 1)
	})
}

func copiesOf(folder, environment string) string { return filepath.Join(folder, "e"+environment) }

func (s server) letsNot(folders []string, uid uint32) error {
	var all []error
	for _, folder := range folders {
		all = append(all, s.onFolder(folder, func(_ *os.File, list []aclEntry) ([]aclEntry, error) {
			left, _ := withoutReader(list, uid)
			return left, nil
		}))
	}
	return errors.Join(all...)
}

func (s server) mayPass(folder string, uid uint32) bool {
	may := false
	s.onFolder(folder, func(_ *os.File, list []aclEntry) ([]aclEntry, error) {
		may = slices.ContainsFunc(list, func(e aclEntry) bool { return e.Tag == aclUser && e.ID == uid && e.Perm == 1 })
		return list, nil
	})
	return may
}

// transferIsThere: all of it is as makeTransfer would make it.
func (s server) transferIsThere(ctx context.Context, t transferJob) bool {
	who, err := s.account(ctx, t.user())
	if err != nil {
		return false
	}
	uid, err := strconv.ParseUint(who.uid, 10, 32)
	return err == nil && s.jobIsThere(ctx, t.unit(), t.render()) &&
		s.foldersAre(folder{RequestFolder(t.unit()), t.agent.uid, t.gid, 0o750}) &&
		!slices.ContainsFunc(t.copies, func(c string) bool {
			return !s.mayPass(c, uint32(uid)) || !s.foldersAre(folder{copiesOf(c, t.environment), who.uid, t.gid, 0o700})
		})
}

var copyLine = regexp.MustCompile(`(?m)^BindPaths=-(\S+)/e[0-9]+$`)

// boundCopies are the folders for copies that the installed job of this unit binds: those its user was let into. The
// unit says it also when the yes is gone.
func (s server) boundCopies(unit string) (folders []string) {
	text, _ := s.readOwn(filepath.Join(unitDir, unit))
	for _, m := range copyLine.FindAllSubmatch(text, -1) {
		folders = append(folders, string(m[1]))
	}
	return folders
}

// makeTransfer writes the job. Its user and the group are there. The caller has the lock of the server.
func (s server) makeTransfer(ctx context.Context, t transferJob) error {
	who, err := s.account(ctx, t.user())
	if err != nil {
		return err
	}
	uid, err := s.uidOf(ctx, t.user())
	if err != nil {
		return err
	}
	if err := s.ownFolder(RequestFolder(t.unit()), t.agent.uid, t.gid, 0o750); err != nil {
		return err
	}
	if err := s.letsNot(without(s.boundCopies(t.unit()), t.copies), uid); err != nil {
		return err
	}
	// The unit first: whatever is cut off after it, the folders that the user may be in are written down.
	if err := replaceFile(s.at(filepath.Join(unitDir, t.unit())), t.render()); err != nil {
		return err
	}
	for _, c := range t.copies {
		if err := s.ownCopies(c, t.environment, who.uid, t.gid); err != nil {
			return err
		}
	}
	return s.startable(ctx, t.unit())
}

// dropTransfer takes the job of the environment away. Its user stays, as the group of the backups. One that is not
// there is taken away already.
func (s server) dropTransfer(ctx context.Context, environment string) error {
	t := transferJob{environment: environment}
	if _, err := os.Lstat(s.at(filepath.Join(unitDir, t.unit()))); errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	var let error
	if uid, err := s.uidOf(ctx, t.user()); err == nil {
		let = s.letsNot(s.boundCopies(t.unit()), uid)
	}
	return errors.Join(let, gone(os.Remove(s.at(filepath.Join(unitDir, t.unit())))), os.RemoveAll(s.at(RequestFolder(t.unit()))), s.unlist(ctx, t.unit()))
}

// removeTransfer is `job remove transfer`, which a move of the server runs.
func (s server) removeTransfer(ctx context.Context, environment string, in io.Reader, out io.Writer) error {
	t := transferJob{environment: environment}
	path := filepath.Join(unitDir, t.unit())
	before := s.see(path)
	if _, err := os.Lstat(s.at(path)); errors.Is(err, fs.ErrNotExist) {
		fmt.Fprintf(out, "There is no %s: nothing changes.\n", t.unit())
		return nil
	}
	fmt.Fprintf(out, "%s goes, and SHISO can no longer start it. The backups stay.\n", t.unit())
	lock, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := s.removedByHandOf(environment); err != nil {
		return err
	}
	return s.dropTransfer(ctx, environment)
}

// transfers are the environments that have a transfer job.
func (s server) transfers() (environments []string) {
	for _, j := range s.installed() {
		if environment, ok := strings.CutPrefix(j.unit, "shiso-job-transfer-e"); ok && environmentID.MatchString(environment) {
			environments = append(environments, environment)
		}
	}
	return environments
}

// transferWithGroup is the environment whose transfer user has this group, "" for none. A backup that was allowed by
// hand does not say its environment in its name.
func (s server) transferWithGroup(ctx context.Context, gid string) string {
	for _, environment := range s.transfers() {
		if who, err := s.account(ctx, "shiso-transfer-"+environment); err == nil && who.gid == gid {
			return environment
		}
	}
	return ""
}

// installedTransfer is the job of an environment that has one.
func (s server) installedTransfer(ctx context.Context, environment string) (transferJob, error) {
	who, err := s.account(ctx, "shiso-transfer-"+environment)
	if err != nil {
		return transferJob{}, err
	}
	return s.transferOf(ctx, environment, who.gid, "", nil)
}

// remakeTransfers makes the jobs that are there anew after the folders for copies changed.
func (s server) remakeTransfers(ctx context.Context) error {
	for _, environment := range s.transfers() {
		t, err := s.installedTransfer(ctx, environment)
		if err != nil {
			return err
		}
		if len(t.backups) > 0 {
			if err := s.makeTransfer(ctx, t); err != nil {
				return err
			}
		}
	}
	return nil
}

func (s server) transfersAreThere(ctx context.Context) bool {
	return !slices.ContainsFunc(s.transfers(), func(environment string) bool {
		t, err := s.installedTransfer(ctx, environment)
		return err != nil || len(t.backups) > 0 && !s.transferIsThere(ctx, t)
	})
}
