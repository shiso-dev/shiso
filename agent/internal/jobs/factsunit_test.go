package jobs

// The facts job of an environment: what setting up deploys makes for it.

import (
	"strings"
	"testing"
)

const (
	factsUnit41  = "shiso-job-facts-e41.service"
	factsFile41  = "/etc/systemd/system/" + factsUnit41
	factsAsked41 = "/var/lib/shiso-jobs/shiso-job-facts-e41"
)

// lines checks that each line is there, or none of them.
func lines(t *testing.T, unit string, want bool, all ...string) {
	t.Helper()
	for _, line := range all {
		if strings.Contains(unit, line) != want {
			t.Errorf("%q there: %v, in\n%s", line, !want, unit)
		}
	}
}

func TestAllowDeployMakesTheFactsJob(t *testing.T) {
	w := allowedWorld(t)
	unit := w.read(factsFile41)
	lines(t, unit, true, "\nUser=odoo\n", "\nSupplementaryGroups=4041\n",
		"\nExecStart=/usr/local/bin/shiso-agent job run facts --environment 41 --name acme-prod --python /usr/bin/python3 --odoo /opt/odoo/odoo-bin\n",
		"\nEnvironment=PYTHONPATH="+ourPath+"\n", "RuntimeMaxSec=1min", "KillMode=control-group", "LimitCORE=0", "NoNewPrivileges=yes", "CapabilityBoundingSet=\n",
		// Nothing can be written: also not data_dir/addons, which Odoo may try to make. No network: the database has a socket.
		"ProtectSystem=strict", "PrivateTmp=yes", "PrivateDevices=yes", "InaccessiblePaths=-/dev/shm", "TemporaryFileSystem=/run:ro", "BindReadOnlyPaths=-/run/postgresql\n",
		"PrivateNetwork=yes", "RestrictAddressFamilies=AF_UNIX\n")
	lines(t, unit, false, "ReadWritePaths", "BindPaths", "[Install]", "planted-secret", "EnvironmentFile", "IPAddressAllow")
	if mode := w.mode(factsAsked41); mode != 0o750 {
		t.Errorf("mode %o", mode)
	}
	if o := w.owned[factsAsked41]; o[1] != "4041" {
		t.Errorf("the request folder is for %v", o)
	}
	if n := strings.Count(w.read("/etc/shiso-agent/helper.toml"), `"`+factsUnit41+`"`); n != 2 { // to start, and to read its journal
		t.Errorf("helper.toml has it %d times", n)
	}
	out, err := w.allow("", argsOf())
	if err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("%v\n%s", err, out)
	}
}

// Only the folders of the start command go into the unit, never the rest of it: it can hold a password.
func TestTheFactsUnitTakesTheFoldersOfTheStartCommand(t *testing.T) {
	w := readyWorld(t)
	w.write("/etc/default/odoo", "LANG=C\n")
	// The job reads odoo.conf, so the password stands there too.
	w.write("/etc/odoo/odoo.conf", strings.Replace(w.read("/etc/odoo/odoo.conf"), "db_password = planted-secret", "db_password = planted-start-secret", 1))
	w.service(odoo, "odoo", "/opt/odoo/venv/bin/python3 -u /opt/odoo/odoo-bin -c /etc/odoo/odoo.conf --db_password=planted-start-secret --addons-path=/opt/a,/opt/b -D /var/lib/odoo/data")
	w.units[odoo]["EnvironmentFiles"] = "/etc/default/odoo (ignore_errors=yes)"
	w.mustAllow(argsOf())
	unit := w.read(factsFile41)
	lines(t, unit, true, "--python /opt/odoo/venv/bin/python3 --odoo /opt/odoo/odoo-bin --addons-path /opt/a,/opt/b --data-dir /var/lib/odoo/data\n",
		"\nEnvironmentFile=-/etc/default/odoo\n")
	lines(t, unit, false, "planted-start-secret", "db_password")
}

// A start script that is run by itself says its Python in its first line.
func TestTheFactsUnitReadsTheStartScript(t *testing.T) {
	for first, python := range map[string]string{"#!/usr/bin/python3\n": "/usr/bin/python3", "#!/usr/bin/env python3\n": "python3"} {
		w := readyWorld(t)
		w.write("/usr/bin/odoo", first+"import odoo\n")
		w.service(odoo, "odoo", "/usr/bin/odoo -c /etc/odoo/odoo.conf")
		w.mustAllow(argsOf())
		lines(t, w.read(factsFile41), true, "--python "+python+" --odoo /usr/bin/odoo\n")
	}
}

// A database that odoo.conf names by a loopback address needs TCP, and nothing beyond this server.
func TestTheFactsUnitReachesALoopbackDatabaseOnly(t *testing.T) {
	w := readyWorld(t)
	w.write("/etc/odoo/odoo.conf", w.read("/etc/odoo/odoo.conf")+"db_host = 127.0.0.1\n")
	w.mustAllow(argsOf())
	unit := w.read(factsFile41)
	lines(t, unit, true, "IPAddressDeny=any", "IPAddressAllow=localhost", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6\n")
	lines(t, unit, false, "PrivateNetwork")
}

func TestAStartCommandThatDoesNotSayHowOdooStartsIsRefused(t *testing.T) {
	const conf = " -c /etc/odoo/odoo.conf"
	for name, c := range map[string]struct{ command, want string }{
		"a module":            {"/usr/bin/python3 -m odoo" + conf, "python -m"},
		"a module, joined":    {"/usr/bin/python3 -u -modoo" + conf, "python -m"},
		"a shell before it":   {"/bin/sh /opt/odoo/start.sh" + conf, "ExecStart=/full/path/python3"},
		"nice before Python":  {"/usr/bin/nice /usr/bin/python3 /opt/odoo/odoo-bin" + conf, "ExecStart=/full/path/python3"},
		"env before Python":   {"/usr/bin/env python3 /opt/odoo/odoo-bin" + conf, "ExecStart=/full/path/python3"},
		"a relative script":   {"/usr/bin/python3 odoo-bin" + conf, "ExecStart=/full/path/python3"},
		"a shell script":      {"/opt/odoo/odoo.sh" + conf, "ExecStart=/full/path/python3"},
		"a script not there":  {"/opt/odoo/odoo-gone" + conf, "ExecStart=/full/path/python3"},
		"a folder with a $":   {"/usr/bin/python3 /opt/odoo/odoo-bin" + conf + " --addons-path=/opt/$a", "--addons-path"},
		"a folder of nothing": {"/usr/bin/python3 /opt/odoo/odoo-bin" + conf + " --addons-path=/opt/a,", "--addons-path"},
		"a relative data_dir": {"/usr/bin/python3 /opt/odoo/odoo-bin" + conf + " --data-dir=data", "--data-dir"},
	} {
		w := readyWorld(t)
		w.write("/opt/odoo/odoo.sh", "#!/bin/sh\nexec python3 -m odoo\n")
		w.write("/bin/sh", "a program")
		w.write("/usr/bin/nice", "a program")
		w.write("/usr/bin/env", "a program")
		w.service(odoo, "odoo", c.command)
		w.refuses(name, c.want, argsOf())
	}
}

// "env python3" is found on the PATH. One that the unit sets is not carried into the facts unit.
func TestAPathOfTheUnitsOwnNeedsThePythonInTheStartLine(t *testing.T) {
	for line, refused := range map[string]bool{
		"Environment=PATH=/opt/odoo/venv/bin:/usr/bin":   true,
		`Environment="LANG=C" "PATH=/opt/odoo/venv/bin"`: true,
		"Environment=PYTHONPATH=/opt/odoo":               false,
		"Environment=LANG=C.UTF-8":                       false,
	} {
		w := readyWorld(t)
		w.service(odoo, "odoo", "/opt/odoo/odoo-bin -c /etc/odoo/odoo.conf")
		w.write("/etc/systemd/system/"+odoo, "[Service]\nUser=odoo\n"+line+"\nExecStart=/opt/odoo/odoo-bin -c /etc/odoo/odoo.conf\n")
		if strings.Contains(line, "PYTHONPATH") {
			w.write("/proc/"+w.units[odoo]["MainPID"]+"/environ", "PYTHONPATH=/opt/odoo\x00")
		}
		if refused {
			w.refuses(line, "ExecStart=/full/path/python3", argsOf())
		} else {
			w.mustAllow(argsOf())
		}
	}
}

// The job never gets the start command, which can hold a password: what Odoo needs of it has to stand in odoo.conf.
func TestWhatOnlyTheStartCommandSaysOfTheDatabaseIsRefused(t *testing.T) {
	const start = "/usr/bin/python3 /opt/odoo/odoo-bin -c /etc/odoo/odoo.conf "
	for option, want := range map[string]string{
		"--db_password=planted-start-secret": "write the database password as db_password in odoo.conf",
		"-w planted-start-secret":            "write the database password as db_password in odoo.conf",
		"-wplanted-start-secret":             "write the database password as db_password in odoo.conf",
		"--db_pass=planted-start-secret":     "write the database password as db_password in odoo.conf",
		"--db_host=/run/postgresql":          "write db_host in odoo.conf",
		"--db_sslmode verify-full":           "write db_sslmode in odoo.conf",
	} {
		w := readyWorld(t)
		w.service(odoo, "odoo", start+option)
		w.refuses(option, want, argsOf())
		if out, err := w.allow("yes", argsOf()); err == nil || strings.Contains(out+err.Error(), "planted-start-secret") {
			t.Errorf("%s: the password is said: %v %s", option, err, out)
		}
	}
	w := readyWorld(t)
	w.service(odoo, "odoo", start+"-w planted-secret") // as odoo.conf has it
	w.mustAllow(argsOf())
}
