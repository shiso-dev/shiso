// Package jobs installs the units of SHISO's jobs. A job (`shiso-job-<kind>-<name>.service`) does one
// thing with its own user, sandbox and time limit. Which database, files and folders it may use is
// written only in its unit, which belongs to root and which the server's administrator makes with
// `shiso-agent job allow`. SHISO can start it, and has no way to change it or to pass it anything else.
package jobs

import (
	"fmt"
	"path/filepath"
	"regexp"
	"strings"
	"text/template"

	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
)

// kinds of jobs. A kind has no hyphen, or two jobs could get the same unit name.
var kinds = []string{"backup", "deploy", "fetch", "place", "restoretest", "transfer"}

const (
	unitDir    = "/etc/systemd/system"
	requestDir = "/var/lib/shiso-jobs" // one folder per job, where the agent leaves its requests
)

// RequestFolder is where the agent leaves requests for a job's running unit, such as a cancel.
func RequestFolder(unit string) string {
	return filepath.Join(requestDir, strings.TrimSuffix(unit, ".service"))
}

// backupUnit is everything the unit of a backup job says.
type backupUnit struct {
	Name, Service, Database, Role string
	Socket                        string
	Port                          int
	User                          string // the Odoo service's own
	Conf                          string // closed to the job, which has no use for its passwords; not a secret from its user
	// FilesRoot is the deepest folder above the filestore whose place only root can change: systemd
	// follows links as root, and Odoo's user can put one anywhere below. Filestore is the rest of the
	// way, which the job goes itself, without following links.
	FilesRoot, Filestore string
	Folder               string
	noLogin              bool   // the lines for pg_ident.conf and pg_hba.conf are worth printing; not in the unit
	shared               string // the Odoos of other users with the same role, one in a line; not in the unit
}

func (u backupUnit) unit() string { return "shiso-job-backup-" + u.Name }

// Owner is how a job's unit names the service it belongs to, in its description: the agent compares
// it with the service whose lease SHISO holds.
func Owner(service string) string { return "SHISO backup of " + service + ":" }

var (
	jobName   = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,39}$`)
	service   = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]*\.service$`)
	database  = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,62}$`) // Odoo's own rule
	account   = regexp.MustCompile(`^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}$`)
	plainPath = regexp.MustCompile(`^(/[A-Za-z0-9_.+@=][A-Za-z0-9_.+@=-]*)+$`)
)

// checkPath: nothing that systemd, a command line or a PostgreSQL client (a comma is a list of servers) could
// read as more than a name.
func checkPath(what, p string) error {
	if !plainPath.MatchString(p) || filepath.Clean(p) != p {
		// Without the value: a client wrote many of these, and the reason goes to SHISO.
		return fmt.Errorf("%s must be a full path of letters, digits and _ . + @ = - only", what)
	}
	return nil
}

// shownFile is a path in a reason. Whoever owns a folder chooses the names in it: an odd one is not repeated.
func shownFile(path string) string {
	if checkPath("a file", path) != nil {
		return "a file with an odd name"
	}
	return path
}

// check looks at every value once more before it gets into the unit, wherever it came from.
func (u backupUnit) check() error {
	for _, c := range []struct {
		what, value string
		rule        *regexp.Regexp
	}{{"--name", u.Name, jobName}, {"--unit", u.Service, service}, {"--database", u.Database, database}, {"the database role", u.Role, account}, {"the service's user", u.User, account}} {
		if !c.rule.MatchString(c.value) || strings.Contains(c.value, "..") {
			return fmt.Errorf("%s %q is not a name that can be used here", c.what, c.value)
		}
	}
	if u.Filestore != "." {
		if err := checkPath("the filestore", "/"+u.Filestore); err != nil {
			return err
		}
	}
	for what, p := range map[string]string{"the socket folder": u.Socket, "the configuration": u.Conf, "the data folder": u.FilesRoot, theFolder: u.Folder} {
		if err := checkPath(what, p); err != nil {
			return err
		}
	}
	if u.Port < 1 || u.Port > 65535 {
		return fmt.Errorf("port %d", u.Port)
	}
	return nil
}

func (u backupUnit) render() string {
	var b strings.Builder
	err := backupTemplate.Execute(&b, map[string]any{"U": u, "Owner": Owner(u.Service), "Version": backup.Template, "Request": RequestFolder(u.unit())})
	if err != nil {
		panic(err) // the template and the fields are both compiled in
	}
	return b.String()
}

// The job has its own time limit of six hours and says so; systemd's comes a little later.
// A value in the client's database can be up to 1 GB, so the job's memory has a limit, and on a server
// that is short of memory the job ends before anybody's Odoo or PostgreSQL. /run and /var
// are empty but for what is listed, so there is no socket of Docker, D-Bus or the helper.
var backupTemplate = template.Must(template.New("backup").Parse(`# Made by the setup of this environment in SHISO. Set it up there again to change it.
[Unit]
Description={{.Owner}} database {{.U.Database}}

[Service]
Type=exec
User={{.U.User}}
Environment=SHISO_JOB_TEMPLATE={{.Version}}
ExecStart=/usr/local/bin/shiso-agent job run backup --database {{.U.Database}} --filestore {{.U.Filestore}} --socket {{.U.Socket}} --port {{.U.Port}} --role {{.U.Role}}
RuntimeMaxSec=6h5min
TimeoutStopSec=60
MemoryMax=2G
MemorySwapMax=0
OOMPolicy=stop
OOMScoreAdjust=500
TasksMax=64
KillMode=control-group
UMask=0007
Nice=10
IOSchedulingClass=idle

ProtectSystem=strict
TemporaryFileSystem=/run:ro /var:ro
BindReadOnlyPaths={{.U.Socket}}
BindReadOnlyPaths={{.U.FilesRoot}}:/run/shiso-job/data
BindReadOnlyPaths={{.Request}}:/run/shiso-job/request
BindPaths={{.U.Folder}}:/run/shiso-job/folder
InaccessiblePaths=-/srv -/mnt -/media -{{.U.Conf}}
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
PrivateNetwork=yes
PrivateIPC=yes
RestrictAddressFamilies=AF_UNIX
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectProc=invisible
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
LimitCORE=0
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

// IsBackupUnit: the exact name of a backup job's unit.
func IsBackupUnit(unit string) bool { return isUnitOf("backup", unit) }

// IsDeployUnit: the exact name of a deploy job's unit.
func IsDeployUnit(unit string) bool { return isUnitOf("deploy", unit) }

func isUnitOf(kind, unit string) bool {
	name, ok := strings.CutPrefix(unit, "shiso-job-"+kind+"-")
	name, ends := strings.CutSuffix(name, ".service")
	return ok && ends && jobName.MatchString(name)
}
