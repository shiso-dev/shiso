package jobs

// The private check of an environment: what setting up deploys makes for it, and how root's job hears of it.

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"
)

const (
	tryUnit41 = "shiso-job-try-e41.service"
	tryFile41 = "/etc/systemd/system/" + tryUnit41
)

// Rule 4: it runs as Odoo's user, and the helper cannot start it.
func TestAllowDeployMakesTheCheckJob(t *testing.T) {
	w := allowedWorld(t)
	unit := w.read(tryFile41)
	lines(t, unit, true, "\nUser=odoo\n", "\nSupplementaryGroups=4041\n",
		"\nExecStart=/usr/local/bin/shiso-agent job run try --environment 41 --name acme-prod --python /usr/bin/python3 --odoo /opt/odoo/odoo-bin\n",
		"\nEnvironment=PYTHONPATH="+ourPath+"\n", "\nRuntimeMaxSec=11min\n", "\nMemoryMax=4G\n", "KillMode=control-group", "NoNewPrivileges=yes",
		"CapabilityBoundingSet=\n", "ProtectSystem=strict", "PrivateTmp=yes", "\nReadWritePaths=-/var/lib/odoo")
	lines(t, unit, false, "PrivateNetwork", "IPAddressDeny", "User=root", "[Install]", "planted-secret", "DynamicUser", "ExecStart=+")
	if n := strings.Count(w.read("/etc/shiso-agent/helper.toml"), tryUnit41); n != 0 {
		t.Errorf("the helper has it %d times", n)
	}
	out, err := w.allow("", argsOf())
	if err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("%v\n%s", err, out)
	}
}

// What the service says of its environment, group and folder, the unit says too, in the service's order.
func TestTheCheckUnitCopiesTheServicesSettings(t *testing.T) {
	w := readyWorld(t)
	fragment := w.units[odoo]["FragmentPath"]
	w.write(fragment, w.read(fragment)+"Environment=LANG=C \"TZ=Europe/Paris\"\nWorkingDirectory=/opt/odoo\nUMask=0027\nGroup=odoo\n")
	w.mustAllow(argsOf())
	unit := w.read(tryFile41)
	lines(t, unit, true, "\nEnvironment=LANG=C \"TZ=Europe/Paris\"\nWorkingDirectory=/opt/odoo\nUMask=0027\nGroup=odoo\nEnvironment=PYTHONPATH="+ourPath+"\n")
}

// systemd reads the unit's own file first and then the drop-ins, whatever their paths sort like: the last line counts.
func TestTheAdministratorsOverrideStaysLast(t *testing.T) {
	w := readyWorld(t)
	const packaged, override = "/usr/lib/systemd/system/" + odoo, "/etc/systemd/system/" + odoo + ".d/override.conf"
	w.write(packaged, w.read(w.units[odoo]["FragmentPath"])+"Environment=MODE=live\nUMask=0022\n")
	w.write(override, "[Service]\nEnvironment=\nEnvironment=MODE=test\nUMask=0077\n")
	if err := os.Remove(w.s.at(w.units[odoo]["FragmentPath"])); err != nil {
		t.Fatal(err)
	}
	w.units[odoo]["FragmentPath"], w.units[odoo]["DropInPaths"] = packaged, override
	w.mustAllow(argsOf())
	lines(t, w.read(tryFile41), true, "\nEnvironment=MODE=live\nUMask=0022\nEnvironment=\nEnvironment=MODE=test\nUMask=0077\n")
}

// systemd reads %% as one %, and a backslash as the start of another character: a password written so is found too.
func TestAnEscapedPasswordIsFound(t *testing.T) {
	for line, want := range map[string]string{
		"Environment=PGPASSWORD=plan%%ted-secret\n":   "password of odoo.conf",
		"Environment=\"A=plan\\\"ted\"\n":             "backslash",
		"Environment=A=plan\\\\ted\n":                 "backslash",
		"Environment=A=pl\\x61n%%ted-secret\n":        "backslash",
		"Environment=MAILPASS=\"odoo123\"\n":          "password of odoo.conf",
		"Environment=MAILPASS=pl\"an%%ted\"-secret\n": "password of odoo.conf",
	} {
		w := readyWorld(t)
		w.write("/etc/odoo/odoo.conf", strings.Replace(w.read("/etc/odoo/odoo.conf"), "admin_passwd = planted-secret", "admin_passwd = odoo123", 1)+"smtp_password = plan%ted-secret\n")
		fragment := w.units[odoo]["FragmentPath"]
		w.write(fragment, w.read(fragment)+line)
		out, err := w.allow("yes", argsOf())
		if err == nil || !strings.Contains(err.Error(), want) || strings.Contains(err.Error()+out, "ted-secret") {
			t.Errorf("%q: %v", line, err)
		}
	}
}

// The trial is what the kernel ends first, and what it leaves in shared memory goes with it.
func TestTheCheckUnitKeepsItsMemoryToItself(t *testing.T) {
	unit := allowedWorld(t).read(tryFile41)
	lines(t, unit, true, "\nOOMScoreAdjust=500\n", "\nTemporaryFileSystem=/dev/shm:mode=1777\n", "\nPrivateIPC=yes\n")
}

// Rule 5: a password of odoo.conf never gets into the unit, and a line that cannot be copied is named.
func TestASettingThatCannotBeCopiedRefusesTheSetup(t *testing.T) {
	for line, want := range map[string]string{
		"Environment=LANG=C SMTP=planted-secret\n":       "password of odoo.conf",
		"Environment=URL=smtp://u:planted-secret@host\n": "password of odoo.conf",
		"Environment=\"WHO=planted-secret\"\n":           "password of odoo.conf",
		"Environment=NAME=%n\n":                          "%",
		"Environment=A=1 \\\nB=2\n":                      "one line",
		"Environment=A=%%h\nWorkingDirectory=/o/%i\n":    "%",
	} {
		w := readyWorld(t)
		fragment := w.units[odoo]["FragmentPath"]
		w.write(fragment, w.read(fragment)+line)
		out, err := w.allow("yes", argsOf())
		if err == nil || !strings.Contains(err.Error(), want) || strings.Contains(err.Error()+out, "planted-secret") {
			t.Errorf("%q: %v", line, err)
		}
		if _, err := os.Lstat(w.s.at(tryFile41)); err == nil {
			t.Errorf("%q: the unit is there", line)
		}
	}
}

// A data folder that the command line or odoo.conf names is the one that can be written.
func TestTheCheckUnitWritesTheDataFolder(t *testing.T) {
	w := readyWorld(t)
	w.service(odoo, "odoo", "/usr/bin/python3 /opt/odoo/odoo-bin -c /etc/odoo/odoo.conf -D /srv/odoo-data")
	w.mustAllow(argsOf())
	unit := w.read(tryFile41)
	lines(t, unit, true, "\nReadWritePaths=-/srv/odoo-data\n", " --data-dir /srv/odoo-data\n")
}

// Rule 8: the start line says with which Python and script, else the setup is refused with what to write.
func TestTheCheckUnitNeedsAStartLineThatSaysHow(t *testing.T) {
	w := readyWorld(t)
	w.write("/usr/bin/odoo", "#!/usr/bin/env python3\nimport odoo\n")
	w.service(odoo, "odoo", "/usr/bin/odoo -c /etc/odoo/odoo.conf")
	w.mustAllow(argsOf())
	lines(t, w.read(tryFile41), true, "--python python3 --odoo /usr/bin/odoo\n")
	w = readyWorld(t)
	w.service(odoo, "odoo", "/usr/bin/python3 -m odoo -c /etc/odoo/odoo.conf")
	w.refuses("python -m", "write the start script in ExecStart", argsOf())
}

// Rule 7: the check job does not make the service shared, and goes wherever its deploys go.
func TestTheCheckJobGoesWithItsDeploys(t *testing.T) {
	w := allowedWorld(t)
	w.service(tryUnit41, "odoo", "/usr/local/bin/shiso-agent job run try --environment 41")
	w.units[tryUnit41]["FragmentPath"] = tryFile41
	w.units[tryUnit41]["MainPID"], w.units[tryUnit41]["ActiveState"], w.units[tryUnit41]["ControlGroup"] = "0", "inactive", ""
	l := w.list()
	shared, err := w.s.judge(context.Background(), &l)
	if err != nil {
		t.Fatal(err)
	}
	for _, r := range shared {
		if strings.Contains(r.text, tryUnit41) {
			t.Error(r.text)
		}
	}
	if _, err := w.remove("yes"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Lstat(w.s.at(tryFile41)); err == nil {
		t.Error("the unit stays after job remove deploy")
	}
	// Alone, as `job remove server` takes what is left.
	w.write(tryFile41, "[Unit]\nDescription=SHISO try for environment 41\n")
	if err := w.s.endJob(context.Background(), installedJob{unit: strings.TrimSuffix(tryUnit41, ".service")}, os.Stderr); err != nil {
		t.Error(err)
	}
	if _, err := os.Lstat(w.s.at(tryFile41)); err == nil {
		t.Error("the unit stays after job remove server")
	}
}

// Rule 6, root's half: passed only when the unit ended well and gave its whole answer; else one reason word and
// nothing else of the journal.
func TestTheTrialAnswersOneWord(t *testing.T) {
	w := allowedWorld(t)
	plain := w.s.run
	const (
		started = `{"v":1,"event":"started"}` + "\n"
		passed  = started + `{"v":1,"event":"part","n":1,"key":"result","value":"passed"}` + "\n" + `{"v":1,"event":"done","parts":1}`
	)
	exit := errors.New("exit status 1")
	for _, c := range []struct {
		journal string
		ends    error
		want    string
	}{
		{passed, nil, "passed"},
		{passed, exit, "failed"},
		{"", nil, "failed"}, // ended by a signal: clean for systemd, and no answer
		{started, nil, "failed"},
		{started + `{"v":1,"event":"done","parts":0}`, nil, "failed"},
		{"Traceback planted-secret\n" + started + `{"v":1,"event":"failed","error":"critical"}`, exit, "critical"},
		{`{"v":1,"event":"failed","error":"planted secret"}`, exit, "failed"},
		{`{"v":1,"event":"failed","error":"a_word_of_the_code"}`, exit, "failed"},
		{`{"v":1,"event":"failed","error":"passed"}`, exit, "failed"},
	} {
		var asked []string
		w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
			asked = append(asked, name+" "+strings.Join(args, " "))
			switch {
			case name == "journalctl" && strings.HasPrefix(args[0], "--lines"):
				return "a message\n-- cursor: s=1;i=2\n", nil
			case name == "journalctl":
				return c.journal + "\n", nil
			case name == "systemctl" && args[0] == "start":
				return "", c.ends
			}
			return plain(ctx, uid, name, args...)
		}
		if got := w.s.trial(context.Background(), w.list()); got != c.want {
			t.Errorf("%q: %q, want %q", c.journal, got, c.want)
		}
		all := strings.Join(asked, "\n")
		for _, call := range []string{"systemctl stop -- " + tryUnit41, "systemctl start --wait -- " + tryUnit41, "--after-cursor=s=1;i=2"} {
			if !strings.Contains(all, call) {
				t.Errorf("no %q in\n%s", call, all)
			}
		}
	}
}

// A start that breaks off can leave the unit running: it is ended, so that no check goes on beside the live Odoo.
func TestAStartThatBreaksOffEndsTheUnit(t *testing.T) {
	w := allowedWorld(t)
	plain := w.s.run
	var calls []string
	w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		switch {
		case name == "journalctl" && strings.HasPrefix(args[0], "--lines"):
			return "a message\n-- cursor: s=1;i=2\n", nil
		case name == "journalctl":
			return "", nil
		case name == "systemctl":
			calls = append(calls, strings.Join(args, " "))
			if args[0] == "start" {
				return "", errors.New("Connection reset by peer")
			}
			return "", nil
		}
		return plain(ctx, uid, name, args...)
	}
	if got := w.s.trial(context.Background(), w.list()); got != "failed" {
		t.Errorf("%q", got)
	}
	if want := "stop -- " + tryUnit41; len(calls) == 0 || calls[len(calls)-1] != want {
		t.Errorf("the last call is not %q: %q", want, calls)
	}
}
