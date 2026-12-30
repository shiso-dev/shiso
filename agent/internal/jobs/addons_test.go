package jobs

// What a check says of the add-ons folders in odoo.conf, and when it says that SHISO cannot change them.

import (
	"fmt"
	"os"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	conf17  = "/etc/odoo/odoo.conf"
	conf17x = "[options]\nadmin_passwd = planted-secret\ndb_password = planted-secret\ndb_name = prod\naddons_path = /opt/odoo/addons,\n  /opt/custom\n  # planted-secret\nx_secret = planted-secret\n"
)

func withFolders(t *testing.T) *world {
	t.Helper()
	w := newWorld(t)
	w.write(conf17, conf17x)
	w.write("/opt/odoo/addons/sale/__init__.py", "")
	w.write("/opt/odoo/addons/sale/__manifest__.py", "{}")
	w.mustAllow(argsOf())
	return w
}

func TestCheckSaysTheFolders(t *testing.T) {
	w := withFolders(t)
	before := w.whole()
	one := w.checked()
	if one["result"][0] != "checked" || strings.Join(one["addons_path"], "|") != "/opt/odoo/addons|/opt/custom" || strings.Join(one["addons_path_ignored"], "|") != "/opt/custom" || len(one["addons_path_reason"]) > 0 {
		t.Fatalf("%v", one)
	}
	mark := one["odoo_conf_fingerprint"]
	if len(mark) != 1 || !statement.ValidNumber(mark[0]) {
		t.Fatalf("%v", one)
	}
	if w.whole() != before {
		t.Error("the check changed something")
	}
	if two := w.checked(); two["odoo_conf_fingerprint"][0] != mark[0] {
		t.Error("the same file has another mark")
	}
	w.write(conf17, conf17x+"\n")
	if two := w.checked(); two["odoo_conf_fingerprint"][0] == mark[0] {
		t.Error("another file has the same mark")
	}
	w.mustAllow(argsOf("--kind", "staging")) // the command keeps the key, so a plan stays good
	w.write(conf17, conf17x)
	if two := w.checked(); two["odoo_conf_fingerprint"][0] != mark[0] {
		t.Error("another key after the command")
	}
}

// Rule 10, and every other reason. The rest of the check stays: a deploy that leaves the folders alone is possible.
func TestCheckSaysWhyTheFoldersCannotChange(t *testing.T) {
	const start = "/usr/bin/python3 /opt/odoo/odoo-bin -c /etc/odoo/odoo.conf"
	line := func(command string) func(*world) {
		return func(w *world) {
			w.units[odoo]["ExecStartEx"] = execLine(command, "")
			w.write("/proc/"+w.units[odoo]["MainPID"]+"/cmdline", strings.ReplaceAll(command, " ", "\x00")+"\x00")
		}
	}
	other := func(command, lines string) func(*world) {
		return func(w *world) {
			w.service("b.service", "other", command)
			w.write("/etc/systemd/system/b.service", "[Service]\nUser=other\nExecStart="+command+"\n"+lines)
		}
	}
	for what, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"the start line":            {line(start + " --addons-path=/x"), "start command of odoo-17.service"},
		"the start line, two words": {line(start + " --addons-path /x"), "start command of odoo-17.service"},
		"the start line, shorter":   {line(start + " --addons=/x"), "start command of odoo-17.service"},
		"only the running process": {func(w *world) {
			w.write("/proc/"+w.units[odoo]["MainPID"]+"/cmdline", strings.ReplaceAll(start+" --add /x", " ", "\x00")+"\x00")
		}, "start command of odoo-17.service"},
		"only the start line": {func(w *world) { w.units[odoo]["ExecStartEx"] = execLine(start+" --addons-path=/x", "") }, "start command of odoo-17.service"},
		"a variable of the unit": {func(w *world) {
			w.write("/etc/systemd/system/"+odoo, "[Service]\nEnvironment=\"ODOO_ADDONS_PATH=/x\"\n")
		}, "ODOO_ADDONS_PATH"},
		"a variable in a file": {func(w *world) {
			w.units[odoo]["EnvironmentFiles"] = "/etc/default/odoo (ignore_errors=no)"
			w.write("/etc/default/odoo", "ODOO_ADDONS_PATH=/x\n")
		}, "ODOO_ADDONS_PATH"},
		"a variable of the process": {func(w *world) {
			w.write("/proc/"+w.units[odoo]["MainPID"]+"/environ", "A=b\x00ODOO_ADDONS_PATH=/x\x00")
		}, "ODOO_ADDONS_PATH"},
		"no such line": {func(w *world) { w.write(conf17, "[options]\ndb_name = prod\n") }, "no addons_path"},
		"a line that is not a folder": {func(w *world) {
			w.write(conf17, "[options]\ndb_name = prod\naddons_path = /a,\n  db_password = planted-secret\n")
		}, "entry 2"},
		"more rights than a file has": {func(w *world) { os.Chmod(w.s.at(conf17), 0o644|os.ModeSetuid) }, "the mode"},
		"another service":             {other("/usr/bin/odoo -c /etc/odoo/odoo.conf", ""), "b.service"},
		"another service, one word":   {other("/usr/bin/odoo --config=/etc/odoo/odoo.conf", ""), "b.service"},
		"another service, shorter":    {other("/usr/bin/odoo --conf /etc/odoo/odoo.conf", ""), "b.service"},
		"another service by a link": {func(w *world) {
			os.Symlink("odoo", w.s.at("/etc/link"))
			other("/usr/bin/odoo -c /etc/link/odoo.conf", "")(w)
		}, "b.service"},
		"another service by its variable":        {other("/usr/bin/odoo", "Environment=ODOO_RC=/etc/odoo/odoo.conf\n"), "b.service"},
		"another service without a full path":    {other("/usr/bin/odoo -c odoo.conf", "WorkingDirectory=/etc/odoo\n"), "b.service"},
		"another service, its variable likewise": {other("/usr/bin/odoo", "Environment=ODOO_RC=odoo.conf\n"), "b.service"},
		"a second process that cannot be read": {func(w *world) {
			w.child(odoo, "/system.slice/"+odoo, "990", "4041", "/usr/bin/odoo")
			os.Remove(w.s.at("/proc/990/environ"))
			os.Mkdir(w.s.at("/proc/990/environ"), 0o755)
		}, "990"},
		"another service, renamed": {other("/usr/bin/erp --config /etc/odoo/odoo.conf", ""), "b.service"},
		"another service, not its first": {func(w *world) {
			other("/usr/bin/true --config x.conf", "")(w)
			w.units["b.service"]["ExecStartEx"] += "\n" + execLine("/usr/bin/odoo --config odoo.conf", "")
		}, "b.service"},
		"another service that is stopped": {func(w *world) { other("/usr/bin/odoo -c /etc/odoo/odoo.conf", "")(w); w.stop("b.service") }, "b.service"},
		"no key":                          {func(w *world) { os.Remove(w.s.at("/var/lib/shiso-deploy/41/fingerprint.key")) }, "set up this environment again"},
	} {
		w := withFolders(t)
		c.change(w)
		got := w.checked()
		if got["result"][0] != "checked" || len(got["addons_path_reason"]) != 1 || !strings.Contains(got["addons_path_reason"][0], c.want) || len(got["addons_path"])+len(got["addons_path_ignored"])+len(got["odoo_conf_fingerprint"]) > 0 {
			t.Errorf("%s: %v", what, got)
		}
	}
	for _, change := range []func(*world){
		func(w *world) { w.write(conf17, "[options]\ndb_name = prod\n") },
		func(w *world) { os.Chmod(w.s.at(conf17), 0o644|os.ModeSetuid) },
	} {
		w := withFolders(t)
		change(w)
		if got := w.checked(); !strings.HasPrefix(got["addons_path_reason"][0], "SHISO cannot change") {
			t.Errorf("not a text for an administrator: %v", got)
		}
	}
	w := withFolders(t) // the look before it took all the time: nobody knows whether a disk is the cause
	l, r := w.list(), deploy.Result{}
	w.s.addons(t.Context(), l, l, &deploy.Environment{}, 0, r)
	if got := strings.Join(r["addons_path_reason"], ""); !strings.Contains(got, "not enough time") || !strings.Contains(got, "slow") {
		t.Errorf("%q", got)
	}
	for what, change := range map[string]func(*world){
		"another file":       other("/usr/bin/odoo -c /etc/odoo/b.conf", ""),
		"a longer name":      other("/usr/bin/odoo -c /etc/odoo/odoo.conf.old", ""),
		"another variable":   other("/usr/bin/odoo -c /etc/odoo/b.conf", "Environment=ODOO_RC=/etc/odoo/b.conf\n"),
		"--address is other": line(start + " --address=x"),
		"another program":    other("/usr/sbin/openvpn --cd /etc/openvpn/client --config shiso.conf", "Environment=X=1\n"),
	} {
		w := withFolders(t)
		w.write("/etc/odoo/b.conf", "[options]\ndb_user = other\n")
		change(w)
		if got := w.checked(); len(got["addons_path"]) != 2 {
			t.Errorf("%s: %v", what, got)
		}
	}
}

// Nothing in this start line says Odoo, and only its folder says whether the file is ours. A file of another name is not.
func TestAnotherServiceNamesTheFileByARelativePath(t *testing.T) {
	const conf = "/etc/acme/acme.conf"
	for options, same := range map[string]bool{"--config acme.conf": true, "--config=./acme.conf": true, "--config=acme/acme.conf": true, "-c acme.conf": true, "--conf acme.conf": true,
		"--config b.conf": false, "-c b.conf": false, "--config acme.conf.old": false} {
		w := newWorld(t)
		w.write(conf, conf17x)
		w.service("b.service", "other", "/usr/bin/erp "+options)
		w.service(odoo, "odoo", "/usr/bin/odoo -c "+conf)
		w.mustAllow(argsOf())
		if got := w.checked(); same != strings.Contains(strings.Join(got["addons_path_reason"], ""), "b.service") || same == (len(got["addons_path"]) == 2) {
			t.Errorf("%s: %v", options, got)
		}
	}
}

// The file moved: what the administrator said yes to is another one, and neither is read for a change.
func TestCheckOfAnotherFileThanTheListSays(t *testing.T) {
	w := withFolders(t)
	w.write("/etc/odoo/new.conf", conf17x)
	command := "/usr/bin/python3 /opt/odoo/odoo-bin -c /etc/odoo/new.conf"
	w.units[odoo]["ExecStartEx"] = execLine(command, "")
	w.write("/proc/"+w.units[odoo]["MainPID"]+"/cmdline", strings.ReplaceAll(command, " ", "\x00")+"\x00")
	if got := w.checked(); len(got["addons_path"]) > 0 || !strings.Contains(strings.Join(got["addons_path_reason"], ""), "set up this environment again") {
		t.Errorf("%v", got)
	}
}

// The unit may write where the file lies, and nowhere that is shared with the rest of the server.
func TestTheUnitCanChangeTheFile(t *testing.T) {
	w := withFolders(t)
	for _, want := range []string{"\nReadWritePaths=-/etc/odoo\n", " CAP_CHOWN "} {
		if !strings.Contains(w.read(unit41), want) {
			t.Errorf("the unit does not say %q", want)
		}
	}
	for path, wide := range map[string]bool{"/etc/odoo.conf": true, "/opt/odoo.conf": true, "/srv/odoo.conf": true, "/home/deploy.conf": true, "/odoo.conf": true, "/var/lib/odoo.conf": true, "/home/deploy/odoo.conf": false, "/opt/odoo/odoo.conf": false} {
		w := newWorld(t)
		w.write(path, conf17x)
		w.service(odoo, "odoo", "/usr/bin/odoo -c "+path)
		w.mustAllow(argsOf())
		got := w.checked()
		if wide && (strings.Count(w.read(unit41), "ReadWritePaths=") != 1 || !strings.Contains(strings.Join(got["addons_path_reason"], ""), "folder of its own")) || !wide && len(got["addons_path"]) != 2 {
			t.Errorf("%s: %v", path, got)
		}
	}
}

// A folder below /etc that holds the settings of other programs too is not given to the job.
func TestTheFolderHoldsOnlySettingsOfOdoo(t *testing.T) {
	for what, c := range map[string]struct {
		path, beside, text, want string
	}{
		"alone":                  {"/etc/odoo/odoo.conf", "", "", ""},
		"another client's":       {"/etc/odoo/odoo.conf", "/etc/odoo/b.conf", "# x\n[options]\ndb_user = b\n", ""},
		"what a cut left":        {"/etc/odoo/odoo.conf", "/etc/odoo/.odoo.conf.shiso-new", "", ""},
		"not below /etc":         {"/opt/odoo/odoo.conf", "/opt/odoo/odoo-bin", "x", ""},
		"of another program":     {"/etc/default/odoo.conf", "/etc/default/grub", "GRUB_DEFAULT=0\n", "/etc/default/grub"},
		"a rule of the system":   {"/etc/udev/rules.d/odoo.conf", "/etc/udev/rules.d/99-x.rules", "x", "99-x.rules"},
		"a folder beside it":     {"/etc/postgresql/odoo.conf", "/etc/postgresql/16/main/pg_hba.conf", "x", "/etc/postgresql/16"},
		"open to everybody":      {"/tmp/odoo.conf", "", "", "many programs share"},
		"open, and after a boot": {"/var/tmp/odoo.conf", "", "", "many programs share"},
	} {
		w := newWorld(t)
		w.write(c.path, conf17x)
		if c.beside != "" {
			w.write(c.beside, c.text)
		}
		w.service(odoo, "odoo", "/usr/bin/odoo -c "+c.path)
		w.mustAllow(argsOf())
		got, given := w.checked(), strings.Contains(w.read(unit41), "ReadWritePaths=-")
		if reason := strings.Join(got["addons_path_reason"], ""); given != (c.want == "") || !strings.Contains(reason, c.want) || (len(got["addons_path"]) == 2) != given {
			t.Errorf("%s: given %v, %v", what, given, got)
		}
	}
	w := withFolders(t)
	for i := range maxBeside + 1 {
		w.write(fmt.Sprintf("/etc/odoo/%d.conf", i), "[options]\n")
	}
	if got := w.checked(); !strings.Contains(strings.Join(got["addons_path_reason"], ""), "more than") {
		t.Errorf("too many: %v", got)
	}
	// Odoo's user can fill the folder: no more of it is read than the limit needs.
	w = withFolders(t)
	for i := range 5000 {
		w.write(fmt.Sprintf("/etc/odoo/%d.conf", i), "")
	}
	if n := testing.AllocsPerRun(1, func() { w.s.besideConf("/etc/odoo") }); n > 2000 {
		t.Errorf("%v objects for a folder of 5000 files", n)
	}
	w = withFolders(t)
	os.Symlink("/etc/shadow", w.s.at("/etc/odoo/x.conf"))
	if got := w.checked(); !strings.Contains(strings.Join(got["addons_path_reason"], ""), "x.conf") {
		t.Errorf("a link: %v", got)
	}
}

// systemd follows a link in ReadWritePaths. So the job gets the folder of the file only when nobody but root can put
// a link on the way to it.
func TestTheUnitFollowsNobodysLink(t *testing.T) {
	const path = "/srv/acme/conf/odoo.conf"
	at := func(t *testing.T, change func(*world)) *world {
		w := newWorld(t)
		w.write(path, conf17x)
		w.service(odoo, "odoo", "/usr/bin/odoo -c "+path)
		change(w)
		w.mustAllow(argsOf())
		return w
	}
	open := func(w *world) { os.Chmod(w.s.at("/srv/acme"), 0o775) }
	w := at(t, open)
	if got := w.checked(); strings.Contains(w.read(unit41), "/srv/acme") || !strings.Contains(strings.Join(got["addons_path_reason"], ""), "/srv/acme is a link") {
		t.Errorf("%v\n%s", got, w.read(unit41))
	}
	// Closed later: the unit still has no right to write there, so a deploy would fail in the middle.
	os.Chmod(w.s.at("/srv/acme"), 0o755)
	if got := w.checked(); !strings.Contains(strings.Join(got["addons_path_reason"], ""), "set up this environment again") {
		t.Errorf("%v", got)
	}
	w.mustAllow(argsOf())
	if got := w.checked(); len(got["addons_path"]) != 2 {
		t.Errorf("%v", got)
	}
	open(w)
	if got := w.checked(); len(got["addons_path"]) > 0 {
		t.Errorf("opened later: %v", got)
	}
	// The folder itself may be the service's own.
	if got := at(t, func(w *world) { os.Chmod(w.s.at("/srv/acme/conf"), 0o775) }).checked(); len(got["addons_path"]) != 2 {
		t.Errorf("%v", got)
	}
}

// A start puts the file back too, before anything is asked, and needs no running Odoo for it.
func TestAStartPutsTheFoldersBack(t *testing.T) {
	w := withFolders(t)
	env := w.s.at("/opt/shiso/envs/41")
	os.MkdirAll(env+"/releases/r2/code", 0o755)
	os.Symlink("releases/r2", env+"/current")
	w.write(conf17, strings.Replace(conf17x, "/opt/odoo/addons,\n  /opt/custom", "/opt/shiso/envs/41/current/code,/opt/odoo/addons", 1))
	w.write("/var/lib/shiso-deploy/41/odoo.conf.was", `{"path":"/etc/odoo/odoo.conf","before":["/opt/odoo/addons","/opt/custom"],"after":["/opt/shiso/envs/41/current/code","/opt/odoo/addons"],"was":"/opt/odoo/addons,\n  /opt/custom","now":"/opt/shiso/envs/41/current/code,/opt/odoo/addons","version":1}`+"\n")
	os.WriteFile(w.s.at(state41), []byte(`{"change":{"new":`+recordOf("r2")+`,"phase":"link_and_conf"},"current":null,"last_number":7,"version":1}`+"\n"), 0o600)
	w.stop(odoo)
	if code, lines := w.start(); code != 0 || w.read(conf17) != conf17x {
		t.Fatalf("%d %q %q", code, lines, w.read(conf17))
	}
	if _, err := os.Lstat(w.s.at("/var/lib/shiso-deploy/41/odoo.conf.was")); err == nil {
		t.Error("what was kept is still there")
	}
}

// Odoo's user can stand in the way of the repair. The journal says what is wrong, and nothing of the file.
func TestARepairThatFailsSaysWhy(t *testing.T) {
	for what, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"a third list": {func(w *world) {
			w.write(conf17, strings.Replace(conf17x, "/opt/odoo/addons", "/tmp/third", 1))
		}, "somebody else changed its addons_path"},
		"a second name": {func(w *world) { os.Link(w.s.at(conf17), w.s.at("/etc/odoo/x")) }, "no second name"},
		"in the place of the new file": {func(w *world) {
			w.write(conf17, strings.Replace(conf17x, "/opt/odoo/addons,\n  /opt/custom", "/opt/shiso/envs/41/current/code", 1))
			os.MkdirAll(w.s.at("/etc/odoo/.odoo.conf.shiso-new/x"), 0o755)
		}, ".odoo.conf.shiso-new"},
	} {
		w := withFolders(t)
		w.write("/var/lib/shiso-deploy/41/odoo.conf.was", `{"path":"/etc/odoo/odoo.conf","before":["/opt/odoo/addons","/opt/custom"],"after":["/opt/shiso/envs/41/current/code"],"was":"/opt/odoo/addons,\n  /opt/custom","now":"/opt/shiso/envs/41/current/code","version":1}`+"\n")
		os.WriteFile(w.s.at(state41), []byte(`{"change":{"new":`+recordOf("r2")+`,"phase":"link_and_conf"},"current":null,"last_number":7,"version":1}`+"\n"), 0o600)
		c.change(w)
		w.ask(checkText)
		code, lines := w.start()
		last := lines[len(lines)-1]
		if code == 0 || !strings.Contains(last, `"error":"not_repaired","why":"`) || !strings.Contains(last, c.want) || strings.Contains(last, "planted-secret") || strings.Contains(last, "bad_odoo_conf") {
			t.Errorf("%s: %d %q", what, code, lines)
		}
		g := deploy.Gather{ID: requestID}
		var err error
		for _, l := range lines {
			_, err = g.Add(l)
		}
		if err != deploy.Failed("not_repaired") {
			t.Errorf("%s: the agent reads %v", what, err)
		}
	}
}
