package discover

import (
	"fmt"
	"strings"
	"testing"
)

// What follows -c is a file for Odoo and a command for a shell. Only a plain path leaves the server;
// for anything else the platform learns that nobody can tell which configuration is used.
func TestACommandForAShellNeverLeavesTheServer(t *testing.T) {
	for _, argv := range [][]string{
		{"sh", "-c", "odoo --db_password=" + secret},
		{"/bin/sh", "-c", "odoo -w " + secret},
		{"/bin/sh", "-c", "/usr/bin/odoo --db_password=" + secret},
		{"/bin/sh", "-c", "/usr/bin/odoo\t-w\t" + secret},
		{"sh", "-c", "/start.sh;PGPASSWORD=" + secret},
		{"sh", "-c", "PGPASSWORD=" + secret},
		{"bash", "-lc", "odoo --db_password=" + secret},
		{"bash", "-ec", "odoo -w " + secret},
		{"bash", "-ic", "odoo -w " + secret},
		{"sh", "-uc", "odoo -w " + secret},
		{"/entrypoint.sh", "su", "odoo", "-c", "odoo -d b --db_password=" + secret},
		{"odoo", "--config", "x " + secret},
		{"odoo", "--config=/x " + secret},
		{"odoo", "-c/x " + secret},
		{"odoo", "-cx" + secret},
	} {
		got := describeArgv(argv)
		if strings.Contains(fmt.Sprint(got), secret) || got["config_path"] != nil {
			t.Errorf("%q: %v", argv[:len(argv)-1], got)
		}
		same(t, fmt.Sprint(argv[0], " ", argv[1]), fmt.Sprint(got["option_names"]), "[config]")
	}
}

func TestAPlainConfigurationPathIsReported(t *testing.T) {
	for _, argv := range [][]string{
		{"/bin/sh", "/usr/local/bin/odoo-stub", "-c", "/opt/acme-19/odoo_1.conf"},
		{"odoo", "--config", "/opt/acme-19/odoo_1.conf"},
		{"odoo", "--config=/opt/acme-19/odoo_1.conf"},
		{"odoo", "-c/opt/acme-19/odoo_1.conf"},
	} {
		got := describeArgv(argv)
		same(t, "path", fmt.Sprint(got["config_path"]), "/opt/acme-19/odoo_1.conf")
		same(t, "options", fmt.Sprint(got["option_names"]), "[]")
	}
	same(t, "modules", fmt.Sprint(describeArgv([]string{"odoo", "-ustock", "-icrm,sync"})["option_names"]), "[]")
}

// A variable that says which database or server Odoo uses counts like the option that says it.
func TestTheVariablesThatNameADatabaseCountAsTheirOptions(t *testing.T) {
	h := newHost()
	h.setContainers([]fakeContainer{
		{"a1b2c3d4e5f6", "b", "odoo", "odoo:19", []string{"PGHOST=odoo:" + secret + "@db", "PGPORT=5433", "PGDATABASE=b", "PGPASSWORD=" + secret}, nil, bind("/b.conf"), []string{"odoo"}},
		{"c1b2c3d4e5f6", "c", "odoo", "odoo:19", nil, nil, bind("/c.conf"), []string{"env", "PGHOST=odoo:" + secret + "@db", "odoo"}},
		{"b1b2c3d4e5f6", "a", "odoo", "odoo:19", []string{"HOST=db", "PGUSER=odoo", "NOTPGHOST=x"}, nil, bind("/a.conf"), []string{"odoo"}},
	})
	containers := items(t, run(t, Compose, h.env()), "containers")
	names := func(project string) string {
		return fmt.Sprint(find(t, containers, "project", project)["command"].(M)["option_names"])
	}
	same(t, "named", names("b"), "[db_host db_port database]")
	same(t, "in the command", names("c"), "[db_host]")
	same(t, "others", names("a"), "[]")
	if s := fmt.Sprint(containers); strings.Contains(s, secret) {
		t.Errorf("a value leaked: %s", s)
	}
}

func TestTheVariablesOfAUnitAreReadFromItsFile(t *testing.T) {
	for name, c := range map[string]struct{ file, want string }{
		"plain":        {"Environment=PGHOST=odoo:" + secret + "@db", "[db_host]"},
		"quoted":       {`Environment="LANG=C" "PGPORT=5433"`, "[db_port]"},
		"next line":    {"Environment=LANG=C \\\n  PGDATABASE=b", "[database]"},
		"env":          {"ExecStart=/usr/bin/env PGSERVICE=b /opt/odoo-bin -c /etc/odoo.conf", "[db_host]"},
		"comment":      {"# Environment=PGHOST=b\n ; Environment=PGHOST=b", "[]"},
		"another name": {"Environment=MYPGHOST=b PGUSER=odoo PGPASSWORD=" + secret, "[]"},
	} {
		h := newHost()
		h.addUnit("odoo.service", "odoo", 7, "/usr/bin/python3\x00/opt/odoo-bin\x00-c\x00/etc/odoo.conf\x00")
		h.files["/etc/systemd/system/odoo.service"] = "[Service]\n" + c.file + "\n"
		out := run(t, Systemd, h.env())
		unit := find(t, items(t, out, "units"), "unit", "odoo.service")
		same(t, name, fmt.Sprint(unit["process"].(M)["option_names"]), c.want)
		if s := fmt.Sprint(out); strings.Contains(s, secret) {
			t.Errorf("%s: a value leaked: %s", name, s)
		}
	}
}

// A unit file the helper may not read is no failed probe: every scan of an ordinary server would
// then count as partial.
func TestAUnitFileThatCannotBeReadChangesNothing(t *testing.T) {
	h := newHost()
	h.addUnit("odoo.service", "odoo", 7, "/opt/odoo-bin\x00-c\x00/etc/odoo.conf\x00")
	h.shows["odoo.service"] = strings.ReplaceAll(h.shows["odoo.service"], "/etc/systemd/system/", "/opt/units/")
	out := run(t, Systemd, h.env())
	same(t, "probes", fmt.Sprint(out["probes"]), "map[cmdline:map[status:ok] units:map[status:ok]]")
	unit := find(t, items(t, out, "units"), "unit", "odoo.service")
	same(t, "options", fmt.Sprint(unit["process"].(M)["option_names"]), "[]")
}
