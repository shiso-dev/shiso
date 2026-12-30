package jobs

// An Odoo that finds its own program through PYTHONPATH. SHISO puts the packages of a release in front, and what the
// administrator set is there again exactly, whatever happens in between.

import (
	"bytes"
	"context"
	"os"
	"slices"
	"strconv"
	"strings"
	"testing"
)

const ownPath = "/opt/odoo-20:/opt/more"

// sets lets the service set PYTHONPATH in its unit, as an administrator writes it, and run with it.
func (w *world) sets(line, value string) {
	for _, f := range []string{"/opt/odoo-20", "/opt/more"} {
		os.MkdirAll(w.s.at(f), 0o755)
	}
	w.write("/etc/systemd/system/"+odoo, "[Service]\nUser=odoo\n"+line+"\n")
	w.write("/proc/100/environ", "LANG=C\x00PYTHONPATH="+value+"\x00")
}

func withOwnPath(t *testing.T) *world {
	w := newWorld(t)
	w.sets("Environment=PYTHONPATH="+ownPath, ownPath)
	return w
}

func (w *world) pythonPathInDropIn() string {
	_, value, _ := strings.Cut(w.read(dropIn17), "\nEnvironment=PYTHONPATH=")
	value, _, _ = strings.Cut(value, "\n")
	return value
}

func TestDeployBesideAnOwnPythonPath(t *testing.T) {
	for _, line := range []string{"Environment=PYTHONPATH=" + ownPath, `Environment="PYTHONPATH=` + ownPath + `"`, "Environment = 'PYTHONPATH=" + ownPath + "'"} {
		w := newWorld(t)
		w.sets(line, ownPath)
		unit := w.read("/etc/systemd/system/" + odoo)
		out := w.mustAllow(argsOf())
		if w.pythonPathInDropIn() != ourPath+":"+ownPath || w.list().PythonPath != ownPath || w.read("/etc/systemd/system/"+odoo) != unit {
			t.Errorf("%s: %q, %+v", line, w.read(dropIn17), w.list())
		}
		if asked, _, _ := strings.Cut(out, "Type yes"); !strings.Contains(asked, ourPath+":"+ownPath) || !strings.Contains(asked, "\n  PYTHONPATH       "+ownPath) {
			t.Errorf("not said before the yes:\n%s", out)
		}
	}
	// In a drop-in that is read before ours, and with the folders of the service's own user.
	w := withOwnPath(t)
	w.write("/etc/systemd/system/"+odoo, "[Service]\nUser=odoo\n")
	w.write("/etc/systemd/system/odoo-17.service.d/override.conf", "[Service]\nEnvironment=PYTHONPATH="+ownPath+"\n")
	w.units[odoo]["DropInPaths"] = "/etc/systemd/system/odoo-17.service.d/override.conf"
	w.mustAllow(argsOf())
	// systemd has read ours, and Odoo runs with it: nothing changes.
	w.units[odoo]["DropInPaths"] += " " + dropIn17
	for _, runs := range []string{ownPath, ourPath + ":" + ownPath} {
		w.write("/proc/100/environ", "PYTHONPATH="+runs+"\x00")
		if out := w.mustAllow(argsOf()); !strings.Contains(out, "nothing changes") {
			t.Errorf("running with %s:\n%s", runs, out)
		}
	}
	if got := w.checked(); got["result"][0] != "checked" || len(got["changed"]) > 0 {
		t.Errorf("%v", got)
	}
}

// What somebody else could change, what systemd or Python could read in another way, and what would win over our line.
func TestDeployRefusesAPythonPath(t *testing.T) {
	unit := func(line, value string) func(*world) { return func(w *world) { w.sets(line, value) } }
	set := func(value string) func(*world) { return unit("Environment=PYTHONPATH="+value, value) }
	folder := func(script func(at string)) func(*world) {
		return func(w *world) { set(ownPath)(w); script(w.s.at("/opt/odoo-20")) }
	}
	dropin := func(path string) func(*world) {
		return func(w *world) {
			set(ownPath)(w)
			w.write("/etc/systemd/system/"+odoo, "[Service]\n")
			w.write(path, "[Service]\nEnvironment=PYTHONPATH="+ownPath+"\n")
			w.units[odoo]["DropInPaths"] = path
		}
	}
	for name, change := range map[string]func(*world){
		"nothing":                  set(""),
		"an empty entry":           set("/opt/odoo-20::/opt/more"),
		"an empty one at the end":  set("/opt/odoo-20:"),
		"an empty one in front":    set(":/opt/odoo-20"),
		"a relative one":           set("odoo:/opt/more"),
		"the folder it starts in":  set("."),
		"two dots":                 set("/opt/odoo-20/../more"),
		"a home":                   set("~/odoo"),
		"a variable of systemd's":  set("%h/odoo"),
		"a letter that is special": set("/opt/odoo-20$x"),
		"not there":                set("/opt/gone"),
		"of another environment":   set("/opt/shiso/envs/42/current/python"),
		"of this one":              set(ourPath),
		"SHISO's own folder":       set("/opt/shiso"),
		"others can write":         folder(func(at string) { os.Chmod(at, 0o757) }),
		"a group can write":        folder(func(at string) { os.Chmod(at, 0o775) }),
		"others can write above":   folder(func(at string) { os.Chmod(at+"/..", 0o777) }),
		"a link":                   folder(func(at string) { os.Remove(at); os.Symlink("more", at) }),
		"a file":                   folder(func(at string) { os.Remove(at); os.WriteFile(at, nil, 0o644) }),
		"twice":                    unit("Environment=PYTHONPATH=/opt/more\nEnvironment=PYTHONPATH="+ownPath, ownPath),
		"beside another variable":  unit(`Environment="A=b" "PYTHONPATH=`+ownPath+`"`, ownPath),
		"half in quotes":           unit(`Environment="PYTHONPATH=`+ownPath, ownPath),
		"taken away":               unit("Environment=PYTHONPATH="+ownPath+"\nUnsetEnvironment=PYTHONPATH", ownPath),
		"taken back":               unit("Environment=PYTHONPATH="+ownPath+"\nEnvironment=", ownPath),
		"taken back, unseen":       unit("Environment=PYTHONPATH="+ownPath+"\nEnvironment=A=b\rEnvironment=", ownPath),
		"passed on":                unit("PassEnvironment=PYTHONPATH", ownPath),
		"it goes on":               unit("Environment=PYTHONPATH="+ownPath+`\`+"\n/x", ownPath),
		"it is part of a line":     unit(`ExecStartPre=/bin/echo \`+"\nEnvironment=PYTHONPATH="+ownPath, ownPath),
		"in the start line":        unit("ExecStart=/usr/bin/env PYTHONPATH="+ownPath+" /usr/bin/odoo", ownPath),
		"only in the process":      unit("", ownPath),
		"only in the unit":         unit("Environment=PYTHONPATH="+ownPath, ""),
		"another in the process":   unit("Environment=PYTHONPATH="+ownPath, "/opt/more"),
		"in a file of variables": func(w *world) {
			set(ownPath)(w)
			w.write("/etc/systemd/system/"+odoo, "[Service]\n")
			w.units[odoo]["EnvironmentFiles"] = "/etc/default/odoo (ignore_errors=no)"
			w.write("/etc/default/odoo", "PYTHONPATH="+ownPath+"\n")
		},
		"in a file that looks like a unit": func(w *world) {
			set(ownPath)(w)
			w.write("/etc/systemd/system/"+odoo, "[Service]\n")
			w.units[odoo]["EnvironmentFiles"] = "/etc/default/odoo (ignore_errors=no)"
			w.write("/etc/default/odoo", "Environment=PYTHONPATH="+ownPath+"\n")
		},
		"in a drop-in after ours":     dropin("/etc/systemd/system/odoo-17.service.d/zz.conf"),
		"in one that ours takes away": dropin("/run/systemd/system/odoo-17.service.d/shiso.conf"),
		"a start line with full rights": func(w *world) {
			set(ownPath)(w)
			w.units[odoo]["ExecStartEx"] = execLine("/usr/bin/odoo", "privileged")
		},
		"another command with such ones": func(w *world) { set(ownPath)(w); w.units[odoo]["ExecStartPreEx"] = execLine("/bin/x", "no-setuid") },
	} {
		w := newWorld(t)
		change(w)
		want := "PYTHONPATH"
		if strings.Contains(name, "with") && strings.Contains(name, "command") || strings.Contains(name, "full rights") {
			want = "full rights"
		}
		if strings.Contains(name, "takes away") {
			want = "which would hide it"
		}
		w.refuses(name, want, argsOf())
	}
	w := newWorld(t) // of somebody else
	w.sets("Environment=PYTHONPATH="+ownPath, ownPath)
	if err := w.s.ownFolders(ownPath, accountOf{uid: "4041"}); err != nil {
		t.Error(err)
	}
	w.s.uid++
	if err := w.s.ownFolders(ownPath, accountOf{uid: "4041"}); err == nil {
		t.Error("folders of somebody else than root and the service's user")
	}
}

// The administrator changes his value: the server says so, and the command takes the new one.
func TestDeployThePythonPathChanged(t *testing.T) {
	w := withOwnPath(t)
	w.mustAllow(argsOf())
	w.units[odoo]["DropInPaths"] = dropIn17
	w.sets("Environment=PYTHONPATH=/opt/more", ourPath+":"+ownPath) // ours still wins, so a restart changes nothing
	if got := w.checked(); got["result"][0] != "checked" || !slices.Equal(got["changed"], []string{"python_path"}) {
		t.Errorf("%v", got)
	}
	if out := w.mustAllow(argsOf()); w.pythonPathInDropIn() != ourPath+":/opt/more" || !strings.Contains(out, "- PYTHONPATH       "+ownPath) || !strings.Contains(out, "+ PYTHONPATH       /opt/more") {
		t.Errorf("%q\n%s", w.read(dropIn17), out)
	}
	w.sets("", ourPath+":/opt/more")
	if w.mustAllow(argsOf()); w.pythonPathInDropIn() != ourPath || w.list().PythonPath != "" {
		t.Errorf("taken away: %q", w.read(dropIn17))
	}
}

// A deploy that was cut off is put back, and the value is as it was.
func TestAnOwnPythonPathAfterARepair(t *testing.T) {
	w := withOwnPath(t)
	w.mustAllow(argsOf())
	was := w.read(dropIn17) + w.read("/etc/systemd/system/"+odoo)
	os.WriteFile(w.s.at(state41), []byte(`{"change":{"new":`+recordOf("r2")+`,"phase":"link"},"current":null,"last_number":7,"version":1}`+"\n"), 0o600)
	os.Symlink("releases/r2", w.s.at("/opt/shiso/envs/41/current"))
	if code, lines := w.start(); code != 0 {
		t.Fatal(lines)
	}
	if _, err := os.Lstat(w.s.at("/opt/shiso/envs/41/current")); err == nil || w.read(dropIn17)+w.read("/etc/systemd/system/"+odoo) != was {
		t.Errorf("link %v, %q", err, w.read(dropIn17))
	}
}

func TestDeployRemoveGivesThePythonPathBack(t *testing.T) {
	w := withOwnPath(t)
	unit := w.read("/etc/systemd/system/" + odoo)
	w.mustAllow(argsOf())
	out, err := w.remove("yes")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Lstat(w.s.at(dropIn17)); err == nil || w.read("/etc/systemd/system/"+odoo) != unit || strings.Contains(out, "the PYTHONPATH line") {
		t.Errorf("nothing was deployed, and our line stays: %q\n%s", w.read(dropIn17), out)
	}
	// Another job keeps the service closed: only that line stays.
	w = withOwnPath(t)
	w.mustAllow(argsOf())
	w.write("/etc/shiso-agent/jobs/restore-acme.json", `{"service":"systemd:odoo-17.service","x":1}`)
	if _, err := w.remove("yes"); err != nil || strings.Contains(w.read(dropIn17), "PYTHONPATH") || !strings.Contains(w.read(dropIn17), "ConditionPathExists") {
		t.Errorf("%v %q", err, w.read(dropIn17))
	}
	// The release that runs needs its packages, and Odoo the administrator's value behind them.
	w = withOwnPath(t)
	w.mustAllow(argsOf())
	w.deployed()
	out, err = w.remove("yes")
	if err != nil || w.pythonPathInDropIn() != ourPath+":"+ownPath || !strings.Contains(out, ownPath) || !strings.Contains(out, "has no effect") {
		t.Errorf("%v %q\n%s", err, w.read(dropIn17), out)
	}
	// The first release is finished while the question waits: what was said is not so any more.
	w = withOwnPath(t)
	w.mustAllow(argsOf())
	was := w.read(dropIn17)
	err = w.s.removeDeploy(context.Background(), []string{"--name", "acme-prod"}, &during{w.deployed, strings.NewReader("yes\n")}, &bytes.Buffer{})
	if err == nil || w.read(dropIn17) != was || w.read(list41) == "" {
		t.Errorf("%v %q", err, w.read(dropIn17))
	}
}

// The command ran for an Odoo without a value, and the administrator sets one later. Our line hides it.
func TestDeployRemoveAfterAPythonPathCame(t *testing.T) {
	for _, deployed := range []bool{false, true} {
		w := newWorld(t)
		w.mustAllow(argsOf())
		if deployed {
			w.deployed()
		}
		w.units[odoo]["DropInPaths"] = dropIn17
		w.sets("Environment=PYTHONPATH="+ownPath, ourPath)
		out, err := w.remove("yes")
		if err != nil || deployed != (w.pythonPathInDropIn() == ourPath) || !deployed && w.read(dropIn17) != "" {
			t.Errorf("a release runs: %v: %v %q", deployed, err, w.read(dropIn17))
		}
		if asked, _, _ := strings.Cut(out, "Type yes"); deployed != strings.Contains(asked, "has no effect") || deployed == strings.Contains(asked, "counts again.\nThese stay") {
			t.Errorf("a release runs: %v:\n%s", deployed, out)
		}
	}
}

// Code that is deployed here runs as this service's user. No other Odoo may load what that user can write.
func TestAnotherOdooLoadsCodeOfThisUser(t *testing.T) {
	const says = "b.service loads Python code from /opt/odoo-20"
	unit := func(line string) func(*world) {
		return func(w *world) {
			w.write("/etc/systemd/system/b.service", "[Service]\nUser=other\n"+line+"\n")
			w.stop("b.service")
		}
	}
	running := func(value, line string) func(*world) {
		return func(w *world) {
			w.write("/etc/systemd/system/b.service", "[Service]\nUser=other\n"+line+"\n")
			w.write("/proc/"+w.units["b.service"]["MainPID"]+"/environ", "A=b\x00PYTHONPATH="+value+"\x00")
		}
	}
	set := func(change func(*world)) *world {
		w := newWorld(t)
		w.sets("Environment=PYTHONPATH="+ownPath, ownPath)
		w.write("/etc/odoo/b.conf", "[options]\ndb_user = b\ndb_name = b\n")
		w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
		change(w)
		return w
	}
	for name, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		"it runs with it":             {running("/opt/odoo-20", ""), says},
		"behind another folder":       {running("/opt/more:/opt/odoo-20/", ""), "b.service loads Python code from /opt/more"},
		"below it":                    {running("/opt/odoo-20/lib", ""), says},
		"stopped":                     {unit("Environment=PYTHONPATH=/opt/odoo-20"), says},
		"stopped, beside another one": {unit(`Environment="A=b c" "PYTHONPATH=/opt/odoo-20" X=y`), says},
		"stopped, in a start line":    {unit("ExecStart=/usr/bin/env PYTHONPATH='/opt/odoo-20' /usr/bin/odoo"), says},
		"stopped, in a file": {func(w *world) {
			unit("EnvironmentFile=/etc/default/b")(w)
			w.units["b.service"]["EnvironmentFiles"] = "/etc/default/b (ignore_errors=no)"
			w.write("/etc/default/b", `PYTHONPATH="/opt/odoo-20"`+"\n")
		}, says},
		"changed in its unit since":      {running("", "Environment=PYTHONPATH=/opt/odoo-20"), says},
		"where it is started":            {running("lib", ""), "nobody can say"},
		"stopped, a variable of systemd": {unit("Environment=PYTHONPATH=%h/odoo"), "nobody can say"},
	} {
		w := set(c.change)
		if os.Getuid() == 0 {
			t.Skip("every folder here would be root's")
		}
		// Now all folders of this server are those of the service's user, and nobody looks for units in them.
		w.unitPath = " "
		w.users["odoo"] = strconv.Itoa(os.Getuid()) + " odoo"
		w.runsAs("100", strconv.Itoa(os.Getuid()))
		w.excuse() // the socket of this world is that user's too
		if out := w.mustAllow(argsOf()); !strings.Contains(out, "SHARED") || !strings.Contains(out, c.want) {
			t.Errorf("%s:\n%s", name, out)
		}
		if _, err := w.allow("yes", staging()); err == nil || !strings.Contains(err.Error(), "--accept-rules") {
			t.Errorf("%s: %v", name, err)
		}
	}
	for name, change := range map[string]func(*world){
		"root's folder":              running(ownPath, "Environment=PYTHONPATH="+ownPath),
		"stopped, root's folder":     unit("Environment=PYTHONPATH=" + ownPath),
		"empty":                      running("", "Environment=PYTHONPATH="),
		"another variable":           unit("Environment=MY_PYTHONPATH=lib"),
		"known, with a variable too": running(ownPath, "Environment=PYTHONPATH=%h/odoo"),
	} {
		if out, err := set(change).allow("yes", staging()); err != nil || strings.Contains(out, "SHARED") {
			t.Errorf("%s: %v\n%s", name, err, out)
		}
	}
}

// After an update of the agent the list can be one that it no longer reads. Nobody changed it then.
func TestAListOfAnOlderAgent(t *testing.T) {
	w := newWorld(t)
	w.mustAllow(argsOf())
	w.write(list41, strings.Replace(w.read(list41), `"python_path":"",`, "", 1))
	if _, err := w.s.readList("acme-prod"); err == nil {
		t.Fatal("it was read")
	}
	_, removing := w.remove("yes")
	_, allowing := w.allow("yes", argsOf())
	for _, err := range []error{removing, allowing} {
		if err == nil || !strings.Contains(err.Error(), "an older version") || !strings.Contains(err.Error(), list41) {
			t.Errorf("%v", err)
		}
	}
	if !strings.Contains(allowing.Error(), "take it away") {
		t.Error(allowing)
	}
	os.Remove(w.s.at(list41)) // the way out
	w.mustAllow(argsOf())
}

// A list that somebody damaged is no list.
func TestTheListHoldsAPlainPythonPath(t *testing.T) {
	w := withOwnPath(t)
	w.mustAllow(argsOf())
	was := w.read(list41)
	for _, bad := range []string{"relative", "/a::/b", "/a b", `/a\nExecStart=+/bin/x`, "/a%h", "/opt/shiso/envs/42/x", "/a/../b"} {
		w.write(list41, strings.Replace(was, `"python_path":"`+ownPath+`"`, `"python_path":"`+bad+`"`, 1))
		if _, err := w.s.readList("acme-prod"); err == nil {
			t.Errorf("%q", bad)
		}
	}
}
