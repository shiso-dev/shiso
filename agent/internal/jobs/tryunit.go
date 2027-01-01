package jobs

// The unit of the private check of an environment, which setting up deploys makes beside the deploy job. It runs as
// Odoo's user with what the service's own files say of its start, its environment and its folders. The helper does
// not have it on its list: only root's job starts it.

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"text/template"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/discover"
)

// copied are the settings of the service that the check's unit has as well, line for line.
var copied = []string{"Environment", "Group", "UMask", "WorkingDirectory"}

// removeTry takes the units of the private check and of the database copy away. They may be gone already.
func (s server) removeTry(environment int64) error {
	return errors.Join(gone(os.Remove(s.at(filepath.Join(unitDir, tryName(environment)+".service")))),
		gone(os.Remove(s.at(filepath.Join(unitDir, copyUnitName(environment)+".service")))))
}

// planTry writes the unit from what planFacts found of the service.
func (s server) planTry(l List, who accountOf, facts factsJob) (string, error) {
	conf, err := s.readConf(l.Conf)
	if err != nil {
		return "", err
	}
	options := discover.ParseOptions(conf)
	if err := hidesLog(l, options); err != nil {
		return "", err
	}
	settings, err := s.serviceLines(l, facts.service, options)
	if err != nil {
		return "", err
	}
	set, err := readSettings(facts.argv, conf, who.name, s.dataDefault(who))
	if err != nil {
		return "", err
	}
	data := filepath.Clean(set.DataDir)
	if err := checkPath("data_dir of "+l.systemd(), data); err != nil {
		return "", err
	}
	writable := []string{data}
	// A filestore on another disk is often behind a link: what Odoo writes there has to be writable too.
	if store, err := filepath.EvalSymlinks(s.at(data + "/filestore")); err == nil {
		store = strings.TrimPrefix(store, s.root)
		if !inside(store, data) && checkPath("the filestore of "+l.systemd(), store) == nil {
			writable = append(writable, store)
		}
	}
	socket := ""
	if filepath.IsAbs(l.Socket) {
		socket = l.Socket // PrivateTmp would hide one in /tmp
	}
	var b strings.Builder
	if err := tryTemplate.Execute(&b, map[string]any{"L": l, "Groups": facts.groups, "Files": facts.files, "Settings": settings, "PythonPath": l.pythonPath(),
		"Command":  strings.Join(append([]string{"--python", facts.python, "--odoo", facts.script}, facts.folders...), " "),
		"Writable": writable, "Socket": socket, "Minutes": int((time.Duration(len(l.Databases))*tryLimit + time.Minute).Minutes())}); err != nil {
		panic(err) // the template and the fields are both compiled in
	}
	return b.String(), nil
}

// loadedLogger writes what the check of a release looks for when a registry is whole (try.loaded).
const loadedLogger = "odoo.modules.loading"

// aboveInfo are the levels of Odoo's log that keep that line out. One that Odoo does not know counts as INFO.
var aboveInfo = []string{"RUNBOT", "WARNING", "WARN", "ERROR", "CRITICAL", "FATAL"}

// hidesLog is an error when odoo.conf keeps from the check of a release what it reads in Odoo's log.
func hidesLog(l List, options map[string]string) error {
	end := fmt.Sprintf("Take the line out of %s, restart %s, and set the environment up again.", l.Conf, l.systemd())
	// syslog: Odoo 17 and 18 read every value but these as true. log_config: Odoo takes the log's place from a file.
	for _, name := range []string{"syslog", "log_config"} {
		if v := options[name]; v != "" && v != "False" && v != "false" {
			// Only its first line: what is indented below the option is part of the value, and can be anything of the file.
			first, _, _ := strings.Cut(v, "\n")
			return fmt.Errorf("odoo.conf has %s = %s, so SHISO cannot read Odoo's log when it checks a release. %s", name, first, end)
		}
	}
	// Of two entries for one logger the later one counts. The nearest logger with a level of its own decides: NOTSET
	// takes the one above. The root logger is left out: the check's own --log-handler=:INFO comes after the file's.
	entries := map[string]string{}
	for _, item := range strings.Split(options["log_handler"], ",") {
		item = strings.TrimSpace(item)
		if name, _, found := strings.Cut(item, ":"); found {
			entries[name] = item
		}
	}
	for name := loadedLogger; name != ""; name = name[:max(strings.LastIndex(name, "."), 0)] {
		_, level, found := strings.Cut(entries[name], ":")
		if !found || level == "NOTSET" {
			continue
		}
		if slices.Contains(aboveInfo, level) {
			return fmt.Errorf("odoo.conf quiets odoo.modules in log_handler (%s), so SHISO cannot read Odoo's log when it checks a release. %s", entries[name], end)
		}
		break
	}
	return nil
}

// serviceLines are the lines of the service's unit and drop-ins that the check's unit repeats. The unit is readable
// by everybody, so one with a password of odoo.conf is refused, as is one that would mean something else there.
func (s server) serviceLines(l List, p properties, conf map[string]string) (all []string, err error) {
	lines, err := s.unitLines(p, dropInPath(l.systemd())) // our own PYTHONPATH comes after them
	if err != nil {
		return nil, err
	}
	// systemd's order, in which the last line counts: the unit's own file, then the drop-ins as it lists them.
	roots := append([]string{p.one("FragmentPath")}, strings.Fields(p.one("DropInPaths"))...)
	slices.SortStableFunc(lines, func(a, b unitLine) int { return slices.Index(roots, a.file) - slices.Index(roots, b.file) })
	var secrets []string
	for _, key := range []string{"db_password", "admin_passwd", "smtp_password"} {
		if v := conf[key]; v != "" && v != "False" && v != "None" {
			secrets = append(secrets, v)
		}
	}
	for i, line := range lines {
		key, value, _ := strings.Cut(line.text, "=")
		key = strings.TrimSpace(key)
		if !slices.Contains(roots, line.file) || !slices.Contains(copied, key) {
			continue
		}
		where := fmt.Sprintf("the %s line of %s in %s", key, l.systemd(), shownFile(line.file))
		switch {
		case strings.HasSuffix(line.text, `\`) || i > 0 && lines[i-1].file == line.file && strings.HasSuffix(lines[i-1].text, `\`):
			return nil, errors.New(where + " goes over several lines: write it in one line, and set the environment up again")
		case strings.Contains(strings.NewReplacer("%%", "", "%h", "").Replace(value), "%"):
			return nil, errors.New(where + " has a % that means something else in another unit: write the value itself, and set the environment up again")
		case key == "Environment" && strings.Contains(value, `\`):
			return nil, errors.New(where + " has a backslash, which can stand for another character: write the value without it, or move it to an EnvironmentFile that only root reads, and set the environment up again")
		case key == "Environment" && slices.ContainsFunc(secrets, func(secret string) bool { return says(strings.ReplaceAll(value, "%%", "%"), secret) }):
			return nil, errors.New(where + " has a password of odoo.conf, which SHISO's unit would show to every user: move it to an EnvironmentFile that only root reads, and set the environment up again")
		}
		all = append(all, key+"="+strings.TrimSpace(value))
	}
	return all, nil
}

// says: the value of an Environment line has this password in it. A short one, such as "odoo", stands in many paths:
// it counts only as a whole value or as that of an address with a login.
func says(value, secret string) bool {
	// systemd takes quotes away also inside a word.
	unquoted := strings.NewReplacer(`"`, "", "'", "")
	if value, secret = unquoted.Replace(value), unquoted.Replace(secret); secret == "" {
		return false
	}
	if len(secret) >= 8 && strings.Contains(value, secret) || strings.Contains(value, ":"+secret+"@") {
		return true
	}
	return slices.ContainsFunc(strings.Fields(value), func(word string) bool {
		_, v, ok := strings.Cut(word, "=")
		return ok && v == secret
	})
}

// It runs beside the service as the same user, with the same network: Odoo may need a service of this server over TCP.
// It writes only the data folder and a /tmp of its own.
var tryTemplate = template.Must(template.New("try").Parse(`# Made by SHISO. To change it, set up the environment again in SHISO.
[Unit]
Description=SHISO try for environment {{.L.Environment}}

[Service]
Type=exec
User={{.L.User}}
SupplementaryGroups={{.Groups}}
{{range .Files}}EnvironmentFile={{.}}
{{end}}{{range .Settings}}{{.}}
{{end}}Environment=PYTHONPATH={{.PythonPath}}
ExecStart=/usr/local/bin/shiso-agent job run try --environment {{.L.Environment}} --name {{.L.Name}} {{.Command}}
RuntimeMaxSec={{.Minutes}}min
TimeoutStopSec=10
MemoryMax=4G
MemorySwapMax=0
TasksMax=512
OOMScoreAdjust=500
KillMode=control-group
LimitCORE=0

ProtectSystem=strict
ProtectHome=read-only
{{range .Writable}}ReadWritePaths=-{{.}}
{{end}}{{if .Socket}}BindReadOnlyPaths=-{{.Socket}}
{{end}}InaccessiblePaths=-/run/docker.sock
PrivateTmp=yes
PrivateDevices=yes
TemporaryFileSystem=/dev/shm:mode=1777
PrivateIPC=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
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
SystemCallArchitectures=native
SystemCallFilter=@system-service
`))
