package jobs

// The unit of the facts job of an environment, which setting up deploys makes beside the deploy job. It runs as
// Odoo's user, with what the start command of the service says of Python and folders.

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"net/netip"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"text/template"

	"github.com/shiso-dev/shiso/agent/internal/discover"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// factsJob is what setting up deploys makes for the facts.
type factsJob struct {
	unit, text string
	pending    string // the text of the unit that asks whether modules wait
	copying    string // the text of the unit of the database copy
	gid        string // the group of Odoo's user, which may enter the request folder

	// What was found of the service on the way, for the unit of the private check.
	service                properties
	argv, files, folders   []string
	python, script, groups string
}

// planFacts writes the unit from what root wrote of the service: never from the running process, whose command
// line Odoo's user can rewrite.
func (s server) planFacts(ctx context.Context, l List) (f factsJob, err error) {
	units, err := s.units(ctx, l.systemd())
	if err != nil {
		return f, err
	}
	p := units[0]
	who, err := s.account(ctx, l.User)
	if err != nil {
		return f, err
	}
	lines := startLines(p)
	at := slices.IndexFunc(lines, func(argv []string) bool { return configPath(argv) == l.Conf })
	if at < 0 {
		return f, fmt.Errorf("the start line of %s does not name %s: write -c %s in ExecStart, restart it, and set it up again", l.systemd(), l.Conf, l.Conf)
	}
	argv := lines[at]
	python, script, err := s.startOf(l, p, argv)
	if err != nil {
		return f, err
	}
	command := []string{"--python", python, "--odoo", script}
	// Only the folders: the start command can hold a password.
	for _, o := range []struct {
		name  string
		given []string
	}{{"--addons-path", longOption(argv, "--addons-path")}, {"--data-dir", []string{option(argv, "-D", "--data-dir")}}} {
		if len(o.given) == 0 || o.name == "--data-dir" && o.given[0] == "" {
			continue
		}
		value := o.given[len(o.given)-1] // Odoo takes the last
		parts := []string{value}
		if o.name == "--addons-path" {
			parts = strings.Split(value, ",")
		}
		for _, part := range parts {
			if err := checkPath(o.name+" in the start command of "+l.systemd(), part); err != nil {
				return f, err
			}
		}
		command = append(command, o.name, value)
	}
	folders := command[4:]
	var files []string
	for _, line := range p["EnvironmentFiles"] {
		path, rest, _ := strings.Cut(line, " (ignore_errors=")
		if path == "" {
			continue
		}
		if err := checkPath("the EnvironmentFile of "+l.systemd(), strings.ReplaceAll(path, "*", "x")); err != nil {
			return f, err
		}
		if strings.HasPrefix(rest, "yes") {
			path = "-" + path
		}
		files = append(files, path)
	}
	groups := []string{who.gid} // also when the service names another group as its own
	for _, g := range append(strings.Fields(p.one("Group")), strings.Fields(p.one("SupplementaryGroups"))...) {
		if !account.MatchString(g) {
			return f, fmt.Errorf("the group %q of %s is not a name that can be used here", g, l.systemd())
		}
		groups = append(groups, g)
	}
	conf, err := s.readConf(l.Conf)
	if err != nil {
		return f, err
	}
	settings := discover.ParseOptions(conf)
	if err := onlyInTheStartLine(l, argv, settings); err != nil {
		return f, err
	}
	// What the unit may reach: nothing for a socket, this server for a loopback db_host (facts.py asks the host that
	// odoo.conf names, as Odoo does), and for a database server elsewhere its addresses and no other.
	var allow []string
	if slices.Contains([]string{"localhost", "127.0.0.1", "::1"}, settings["db_host"]) {
		allow = []string{"localhost"}
	}
	socket := l.Socket
	if !filepath.IsAbs(l.Socket) {
		if allow, err = s.databaseAddresses(ctx, l); err != nil {
			return f, err
		}
		socket, command = "", append(command, "--database-addresses", strings.Join(allow, ","))
	}
	f = factsJob{unit: factsName(l.Environment) + ".service", gid: who.gid,
		service: p, argv: argv, files: files, folders: folders, python: python, script: script, groups: strings.Join(slices.Compact(groups), " ")}
	render := func(what, verb, runtime, credential string) string {
		var b strings.Builder
		if err := factsTemplate.Execute(&b, map[string]any{"L": l, "What": what, "Verb": verb, "Runtime": runtime, "Credential": credential, "Groups": f.groups, "Files": files,
			"Command": strings.Join(command, " "), "PythonPath": l.pythonPath(), "Socket": socket, "Allow": strings.Join(allow, " ")}); err != nil {
			panic(err) // the template and the fields are both compiled in
		}
		return b.String()
	}
	f.text, f.pending = render("facts", "facts", "1min", ""), render("waiting modules", "pending", "1min", "")
	// The copy gets the order as a credential, which systemd reads as root. Its job ends it by the order's own
	// minutes; this end is only the last net.
	f.copying = render("database copy", "try-copy", "24h", filepath.Join(l.stateFolder(), deploy.CopyOrderFile))
	return f, nil
}

// onlyInTheStartLine refuses what the job would need of the start command and never gets: it reads odoo.conf only.
func onlyInTheStartLine(l List, argv []string, conf map[string]string) error {
	for _, o := range []struct{ short, long, key, what string }{
		{"-w", "--db_password", "db_password", "the database password as db_password"},
		{"", "--db_host", "db_host", "db_host"},
		{"", "--db_sslmode", "db_sslmode", "db_sslmode"},
	} {
		given := longOption(argv, o.long) // shortened ones too
		if o.short != "" {
			given = append(given, option(argv, o.short, o.long))
		}
		if slices.ContainsFunc(given, func(v string) bool { return v != "" && v != conf[o.key] }) {
			return fmt.Errorf("the start line of %s says more of the database than odoo.conf: write %s in odoo.conf, take %s out of ExecStart, restart it, and set it up again", l.systemd(), o.what, o.long)
		}
	}
	return nil
}

// databaseAddresses are those of a database server elsewhere: db_host itself, or what the administrator's yes has.
func (s server) databaseAddresses(ctx context.Context, l List) ([]string, error) {
	if _, err := netip.ParseAddr(l.Socket); err == nil {
		return s.addressesOf(ctx, l)
	}
	e, err := s.readReach(l.Environment)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return nil, err
	}
	if len(e.Addresses) == 0 {
		return nil, fmt.Errorf("SHISO has no address of the database server %s: say yes to it on the server again, with sudo shiso-agent job allow databases --environment %d, and then set it up again", l.Socket, l.Environment)
	}
	return e.Addresses, nil
}

// removeFacts takes the facts job of an environment away. All of it may be gone already.
func (s server) removeFacts(ctx context.Context, environment int64) error {
	unit := factsName(environment) + ".service"
	if err := gone(os.Remove(s.at(filepath.Join(unitDir, pendingName(environment)+".service")))); err != nil {
		return err
	}
	if err := errors.Join(os.RemoveAll(s.at(RequestFolder(unit))), gone(os.Remove(s.at(filepath.Join(unitDir, unit))))); err != nil {
		return err
	}
	return s.unlist(ctx, unit)
}

var (
	interpreter = regexp.MustCompile(`^python[0-9.]*$`)
	pathLine    = regexp.MustCompile(`^Environment\s*=(?:.*[\s"'])?PATH=`)
)

// startOf is the interpreter and the start script of a start line: "python3 odoo-bin …", or a script that is
// run by itself and names its Python in its first line.
func (s server) startOf(l List, p properties, argv []string) (python, script string, err error) {
	unknown := fmt.Errorf("SHISO cannot say with which Python and start script %s starts: write both in full in ExecStart, as ExecStart=/full/path/python3 /full/path/odoo-bin -c %s, restart it, and set it up again", l.systemd(), l.Conf)
	python, rest := argv[0], argv[1:]
	isPython := interpreter.MatchString(filepath.Base(python))
	for isPython && len(rest) > 0 && strings.HasPrefix(rest[0], "-") {
		if strings.HasPrefix(rest[0], "-m") {
			return "", "", fmt.Errorf("%s starts Odoo with python -m: write the start script in ExecStart instead, as ExecStart=%s /full/path/odoo-bin -c %s, restart it, and set it up again", l.systemd(), python, l.Conf)
		}
		rest = rest[1:]
	}
	switch {
	case isPython && len(rest) > 0 && filepath.IsAbs(rest[0]):
		script = rest[0]
	case isPython:
		return "", "", unknown
	default:
		script = python
		text, _, err := s.readSmall(script, 0)
		if err != nil {
			return "", "", errors.Join(unknown, err)
		}
		first, _, _ := strings.Cut(string(text), "\n")
		words, isScript := strings.CutPrefix(first, "#!")
		switch f := strings.Fields(words); {
		case !isScript || len(f) == 0:
			return "", "", unknown
		case filepath.Base(f[0]) == "env" && len(f) == 2 && interpreter.MatchString(f[1]):
			// Found on the PATH, as the service finds it. The facts unit carries its files of variables, not its lines.
			lines, err := s.unitLines(p, "")
			if err != nil || slices.ContainsFunc(lines, func(l unitLine) bool { return pathLine.MatchString(l.text) }) {
				return "", "", errors.Join(unknown, err)
			}
			python = f[1]
		case filepath.IsAbs(f[0]) && interpreter.MatchString(filepath.Base(f[0])):
			python = f[0]
		default:
			return "", "", unknown
		}
	}
	for _, path := range []string{python, script} {
		if path == python && interpreter.MatchString(path) {
			continue // a bare name of env's
		}
		if checkPath("the start line of "+l.systemd(), path) != nil {
			return "", "", unknown
		}
	}
	return python, script, nil
}

// It runs as Odoo's user and reads what that Odoo reads. Nothing can be written but a /tmp of its own, which goes with
// it: Odoo may try to make folders in its data_dir, and goes on when it cannot. With a database behind a socket there
// is no network; else it reaches the addresses of the database server only, and needs no name server. A socket folder
// that is not there (a PostgreSQL on TCP only) does not stop the unit. PYTHONPATH is what the service gets.
// shortcut: no MemoryDenyWriteExecute, which Python's ffi can need; add it once a real Odoo ran under it.
var factsTemplate = template.Must(template.New("facts").Parse(`# Made by SHISO. To change it, set up the environment again in SHISO.
[Unit]
Description=SHISO {{.What}} for environment {{.L.Environment}}

[Service]
Type=exec
User={{.L.User}}
SupplementaryGroups={{.Groups}}
{{range .Files}}EnvironmentFile={{.}}
{{end}}Environment=PYTHONPATH={{.PythonPath}}
ExecStart=/usr/local/bin/shiso-agent job run {{.Verb}} --environment {{.L.Environment}} --name {{.L.Name}} {{.Command}}
{{with .Credential}}LoadCredential=job:{{.}}
{{end}}RuntimeMaxSec={{.Runtime}}
TimeoutStopSec=10
MemoryMax=1G
MemorySwapMax=0
TasksMax=64
KillMode=control-group
UMask=0077
LimitCORE=0

ProtectSystem=strict
ProtectHome=read-only
TemporaryFileSystem=/run:ro
{{if .Socket}}BindReadOnlyPaths=-{{.Socket}}
{{end}}InaccessiblePaths=-/dev/shm
PrivateTmp=yes
PrivateDevices=yes
PrivateIPC=yes
{{if .Allow}}IPAddressDeny=any
IPAddressAllow={{.Allow}}
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
{{else}}PrivateNetwork=yes
RestrictAddressFamilies=AF_UNIX
{{end}}NoNewPrivileges=yes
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
SystemCallArchitectures=native
SystemCallFilter=@system-service
`))
