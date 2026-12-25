package discover

import (
	"context"
	"fmt"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// An older helper refuses the property, and a drop-in is not on its list of paths.
type olderHelper struct{ *fakeHost }

func (h olderHelper) SystemdShow(ctx context.Context, unit string, properties ...string) (string, error) {
	if slices.Contains(properties, "DropInPaths") {
		return "", &helper.Error{Code: helper.CodeRefused, Message: "unit or property not allowed"}
	}
	return h.fakeHost.SystemdShow(ctx, unit, properties...)
}

func (h olderHelper) ReadDropIn(context.Context, string, string) ([]byte, error) {
	return nil, refused()
}

const (
	unitFile = "/etc/systemd/system/odoo.service"
	firstIn  = unitFile + ".d/10-first.conf"
	lastIn   = "/etc/systemd/system/service.d/20-last.conf" // for every service
	direct   = "ExecStart=/opt/odoo/venv/bin/python3 /opt/odoo/odoo-bin"
)

// unitSays is what a scan says about an Odoo unit with this file and these drop-ins, in systemd's order.
// An empty text is a drop-in that cannot be read.
func unitSays(t *testing.T, older bool, file string, dropIns ...string) (string, string) {
	t.Helper()
	h := newHost()
	h.addUnit("odoo.service", "odoo", 4001, "/usr/bin/python3\x00/opt/odoo/odoo-bin\x00")
	h.files[unitFile] = "[Service]\n" + direct + "\n" + file + "\n"
	paths := []string{firstIn, lastIn}[:len(dropIns)]
	for i, text := range dropIns {
		if text != "" {
			h.files[paths[i]] = text
		}
	}
	h.shows["odoo.service"] += "DropInPaths=" + strings.Join(paths, " ") + "\n"
	env := h.env()
	if older {
		env.H = olderHelper{h}
	}
	out := run(t, Systemd, env)
	if s := fmt.Sprint(out); strings.Contains(s, secret) {
		t.Errorf("a value left the server: %s", s)
	}
	process := find(t, items(t, out, "units"), "unit", "odoo.service")["process"].(M)
	d := databaseOf(M{"process": process})
	return fmt.Sprint(d["variables"], " ", d["unclear"]), fmt.Sprint(process["option_names"])
}

func TestAUnitIsJudgedWithItsDropIns(t *testing.T) {
	service := func(lines string) string { return "[Service]\n" + lines + "\n" }
	pgA := "Environment=PGHOST=a"
	for name, c := range map[string]struct {
		file    string
		dropIns []string
		want    string
		options string
	}{
		"a memory limit":             {pgA, []string{service("MemoryMax=2G\nRestart=always")}, "map[PGHOST:a] false", "[db_host]"},
		"nothing about a database":   {"", []string{service("Environment=LANG=C TOKEN=" + secret)}, "map[] false", "[]"},
		"a drop-in sets it":          {"", []string{service("Environment=PGHOST=b")}, "map[PGHOST:b] false", "[db_host]"},
		"a drop-in overrides it":     {pgA, []string{service("Environment=PGHOST=b")}, "map[PGHOST:b] false", "[db_host]"},
		"the later one wins":         {"", []string{service("Environment=PGHOST=b"), service("Environment=PGHOST=c")}, "map[PGHOST:c] false", "[db_host]"},
		"cleared":                    {pgA, []string{service("Environment=")}, "map[] false", "[]"},
		"cleared and set again":      {pgA, []string{service("Environment=\nEnvironment=PGPORT=5433")}, "map[PGPORT:5433] false", "[db_port]"},
		"the start line cleared":     {"ExecStart=/usr/bin/env PGHOST=a /opt/odoo-bin", []string{service("ExecStart=\nExecStart=/opt/odoo/odoo-bin")}, "map[] false", "[]"},
		"the start line names it":    {"", []string{service("ExecStart=/usr/bin/env PGHOST=a /opt/odoo-bin")}, "map[] true", "[db_host]"},
		"a file of variables":        {"", []string{service("EnvironmentFile=-/etc/default/odoo")}, "map[] true", "[]"},
		"the file of variables gone": {"EnvironmentFile=/etc/default/odoo", []string{service("EnvironmentFile=")}, "map[] false", "[]"},
		"taken away":                 {pgA, []string{service("UnsetEnvironment=PGHOST")}, "map[PGHOST:a] true", "[db_host]"},
		"another section clears not": {pgA, []string{"[Unit]\nEnvironment=\n"}, "map[PGHOST:a] false", "[db_host]"},
		"another section sets not":   {pgA, []string{"[X-Mine]\nEnvironment=PGHOST=b\n"}, "map[PGHOST:a] true", "[db_host]"},
		"a section ends with a file": {"", []string{service("Restart=always"), "Environment=PGHOST=b\n"}, "map[] true", "[db_host]"},
		"a continued line":           {pgA, []string{service("Environment=LANG=C \\\n# a comment\nPGPORT=5433")}, "map[PGHOST:a PGPORT:5433] false", "[db_host db_port]"},
		"no clearing inside a line":  {pgA, []string{service("Description=x \\\nEnvironment=")}, "map[PGHOST:a] false", "[db_host]"},
		"quotes inside a value":      {pgA, []string{service(`Environment=FOO="x PGHOST=b y"`)}, "map[PGHOST:b] true", "[db_host]"},
		"a value nobody can judge":   {"", []string{service("Environment=PGHOST=%H:" + secret)}, "map[] true", "[db_host]"},
		"the address as a secret":    {"", []string{service("Environment=PGHOSTADDR=" + secret)}, "map[] true", "[db_host]"},
		"cannot be read":             {pgA, []string{""}, "map[PGHOST:a] true", "[db_host]"},
		// as `job allow` writes shiso.conf
		"SHISO's own drop-in":      {pgA, []string{"# Made by \"shiso-agent job allow\".\n[Unit]\nConditionPathExists=!/var/lib/shiso/closed/x\n[Service]\nEnvironment=PYTHONPATH=/opt/x\n"}, "map[PGHOST:a] false", "[db_host]"},
		"a byte order mark":        {"", []string{"\ufeff" + service("EnvironmentFile=/etc/default/odoo")}, "map[] true", "[]"},
		"blanks after a backslash": {"", []string{service("Environment=LANG=C \\ \nEnvironment=PGHOST=b")}, "map[] true", "[db_host]"},
		"a file line swallowed":    {"", []string{service("Environment=LANG=C \\\t\nEnvironmentFile=/etc/default/odoo")}, "map[] true", "[]"},
	} {
		got, options := unitSays(t, false, c.file, c.dropIns...)
		same(t, name, got, c.want)
		same(t, name+", options", options, c.options)
	}
}

// The unit's own file is one of them: unread, nothing is certain.
func TestAUnitWhoseOwnFileCannotBeReadIsNotCertain(t *testing.T) {
	h := newHost()
	h.addUnit("odoo.service", "odoo", 4001, "/usr/bin/python3\x00/opt/odoo/odoo-bin\x00")
	h.shows["odoo.service"] += "DropInPaths=\n"
	unit := find(t, items(t, run(t, Systemd, h.env()), "units"), "unit", "odoo.service")
	same(t, "unread", databaseOf(unit)["unclear"], true)
}

// Without an answer about the drop-ins, nothing is certain.
func TestAnOlderHelperMakesNoUnitCertain(t *testing.T) {
	got, _ := unitSays(t, true, "")
	same(t, "older helper", got, "map[] true")
}

// The last start line must start Odoo itself: a script or a shell can set anything, and after `exec`
// the process does not show it. The same rule as for containers.
func TestAUnitThatDoesNotStartOdooItselfIsNotCertain(t *testing.T) {
	for name, c := range map[string]struct {
		line    string
		unclear bool
	}{
		"arguments":                   {"ExecStart=/opt/odoo/odoo-bin --config /etc/odoo/odoo.conf", false},
		"python and odoo-bin":         {`ExecStart=-"/opt/venv/bin/python3.12" /opt/odoo/odoo-bin`, false},
		"a start script":              {"ExecStart=/opt/odoo/start.sh", true},
		"a shell":                     {"ExecStart=/bin/bash -c '. /srv/env; exec /opt/odoo-bin'", true},
		"env":                         {"ExecStart=/usr/bin/env /opt/odoo/odoo-bin", true},
		"no start line":               {"ExecStart=", true},
		"a network namespace":         {"NetworkNamespacePath=/run/netns/b", true},
		"a network of its own":        {"PrivateNetwork=yes", true},
		"no network of its own":       {"PrivateNetwork=no", false},
		"a folder over the socket":    {"BindPaths=/srv/b:/var/run/postgresql", true},
		"the same, read only":         {"BindReadOnlyPaths=/srv/b:/var/run/postgresql", true},
		"another root folder":         {"RootDirectory=/srv/b", true},
		"an image as root":            {"RootImage=/srv/b.img", true},
		"variables from a login":      {"PAMName=login", true},
		"a folder over it, taken off": {"BindPaths=/srv/b:/var/run/postgresql\nBindPaths=", false},
	} {
		got, _ := unitSays(t, false, "", "[Service]\n"+c.line+"\n")
		same(t, name, got, fmt.Sprint("map[] ", c.unclear))
	}
}

// The way out for an administrator: a drop-in that starts Odoo directly.
func TestADropInThatStartsOdooDirectlyMakesAUnitCertain(t *testing.T) {
	got, _ := unitSays(t, false, "ExecStart=\nExecStart=/opt/odoo/start.sh", "[Service]\nExecStart=\n"+direct+"\n")
	same(t, "replaced", got, "map[] false")
}

// Where systemd may split or drop a line in another way than it is read here, nothing is certain.
func TestALineThatSystemdMayReadInAnotherWayIsNotCertain(t *testing.T) {
	pg := "Environment=PGHOST=b\n"
	for name, text := range map[string]string{
		"text after a quoted part": `Environment="PGHOST=db"2`,
		"two quoted parts":         `Environment="PGHOST=db"'2'`,
		"a name in quotes":         `Environment="PG"HOST=b`,
		"a quote inside a name":    `Environment=P"GHOST"=b`,
		"an escape in a name":      `Environment=PG\x48OST=b`,
		"an escape inside quotes":  `Environment="PG\x48OST=b"`,
		"an octal escape":          `Environment=PG\110OST=b`,
		"a no-break space":         "\u00a0" + pg,
		"a vertical tab":           "\v" + pg,
		"a form feed":              "Environment=A=1\fPGHOST=b",
		"a header without its end": "[Unit\n" + pg,
		"not UTF-8":                "Description=\xff\n" + pg,
		"a CR alone as line end":   "Description=x\rEnvironment=PGHOST=b",
		"a NUL as line end":        "Description=x\x00Environment=PGHOST=b",
	} {
		got, _ := unitSays(t, false, "", "[Service]\n"+text+"\n")
		if !strings.HasSuffix(got, " true") {
			t.Errorf("%s: %s", name, got)
		}
	}
	for name, c := range map[string]struct{ text, want string }{
		"CRLF":                  {"[Service]\r\nEnvironment=PGHOST=b\r\n", "map[PGHOST:b] false"},
		"tabs":                  {"[Service]\n\tEnvironment=PGHOST=b\t\n", "map[PGHOST:b] false"},
		"quotes around a value": {"[Service]\nEnvironment=LANG=\"C\"\n", "map[] false"},
		"a quoted assignment":   {"[Service]\nEnvironment=\"PGHOST=b\" \"A=x y\"\n", "map[PGHOST:b] false"},
		"a letter beyond ASCII": {"[Unit]\nDescription=Büro\n", "map[] false"},
	} {
		got, _ := unitSays(t, false, "", c.text)
		same(t, name, got, c.want)
	}
}
