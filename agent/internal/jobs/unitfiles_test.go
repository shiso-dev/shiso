package jobs

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const theirs = "/var/lib/odoo" // a folder in which Odoo's user can write

func (w *world) folder(path string, mode os.FileMode) {
	w.t.Helper()
	if err := os.MkdirAll(w.s.at(path), 0o755); err != nil {
		w.t.Fatal(err)
	}
	os.Chmod(w.s.at(path), mode)
}

func (w *world) link(target, path string) {
	w.t.Helper()
	os.Remove(w.s.at(path))
	os.MkdirAll(filepath.Dir(w.s.at(path)), 0o755)
	if err := os.Symlink(target, w.s.at(path)); err != nil {
		w.t.Fatal(err)
	}
}

// Whoever can write what systemd reads about a service decides as whom it runs, and a setup makes systemd read it again.
func TestWhoCanWriteTheUnit(t *testing.T) {
	const unitFile, dir = "/etc/systemd/system/" + odoo, "/etc/systemd/system/" + odoo + ".d"
	for name, c := range map[string]struct {
		change func(*world)
		want   string // "" passes
	}{
		"nothing": {func(*world) {}, ""},
		"a link into the folder of another user": {func(w *world) {
			w.folder(theirs, 0o777)
			w.write(theirs+"/x.service", w.read(unitFile))
			w.link("../../.."+theirs+"/x.service", unitFile)
		}, theirs},
		"a link over a link": {func(w *world) {
			w.folder(theirs, 0o777)
			w.write("/opt/units/x.service", w.read(unitFile))
			w.link("../../../opt/units", theirs+"/units")
			w.link("../../.."+theirs+"/units/x.service", unitFile)
		}, theirs},
		"a link of root's to a folder of root's": {func(w *world) {
			w.write("/usr/lib/systemd/system/x.service", w.read(unitFile))
			w.link("usr/lib", "/lib")
			w.link("../../../lib/systemd/system/x.service", unitFile)
		}, ""},
		"a folder above systemd's": {func(w *world) { os.Chmod(w.s.at("/run"), 0o777) }, "/run/systemd/system"},
		"links that never end":     {func(w *world) { w.link(odoo, unitFile) }, "links"},
		"the group can write it":   {func(w *world) { os.Chmod(w.s.at(unitFile), 0o664) }, unitFile},
		"a drop-in of root's": {func(w *world) {
			w.write(dir+"/own.conf", "[Service]\nNice=1\n")
			w.units[odoo]["DropInPaths"] = dir + "/own.conf"
		}, ""},
		"a drop-in in a folder that others can write": {func(w *world) {
			w.write(dir+"/own.conf", "[Service]\nNice=1\n")
			w.units[odoo]["DropInPaths"] = dir + "/own.conf"
			os.Chmod(w.s.at(dir), 0o777)
		}, dir},
		"a drop-in below /run": {func(w *world) {
			w.write("/run/systemd/system/"+odoo+".d/run.conf", "[Service]\nNice=1\n")
			w.units[odoo]["DropInPaths"] = "/run/systemd/system/" + odoo + ".d/run.conf"
		}, ""},
		"a file with variables in the folder of another user": {func(w *world) {
			w.folder(theirs, 0o777)
			w.write(theirs+"/odoo.env", "A=1\n")
			w.units[odoo]["EnvironmentFiles"] = theirs + "/odoo.env (ignore_errors=no)"
		}, theirs},
		"one that is not there yet": {func(w *world) {
			w.folder(theirs, 0o777)
			w.units[odoo]["EnvironmentFiles"] = theirs + "/odoo.env (ignore_errors=yes)"
		}, theirs},
		"one of root's that is not there": {func(w *world) { w.units[odoo]["EnvironmentFiles"] = "/etc/default/odoo (ignore_errors=yes)" }, ""},
		// systemd does not say that it has not read these: NeedDaemonReload is "no" for a new folder.
		"a new drop-in that systemd has not read": {func(w *world) { w.write(dir+"/new.conf", "[Service]\nUser=root\n") }, "has not read"},
		"one for all services":                    {func(w *world) { w.write("/run/systemd/system/service.d/new.conf", "[Service]\nUser=root\n") }, "has not read"},
		"one for a family of services":            {func(w *world) { w.write("/etc/systemd/system/odoo-.service.d/new.conf", "[Service]\nUser=root\n") }, "has not read"},
		"one that another one of its name hides": {func(w *world) {
			w.write("/usr/lib/systemd/system/"+odoo+".d/own.conf", "[Service]\nNice=2\n")
			w.write(dir+"/own.conf", "[Service]\nNice=1\n")
			w.units[odoo]["DropInPaths"] = dir + "/own.conf"
		}, ""},
		"one that ours would hide": {func(w *world) {
			w.write("/etc/systemd/system/service.d/shiso.conf", "[Service]\nUser=odoo\n")
			w.units[odoo]["DropInPaths"] = "/etc/systemd/system/service.d/shiso.conf"
		}, "/etc/systemd/system/service.d/shiso.conf"},
		"one that would hide a read one of its name": {func(w *world) {
			w.write("/usr/lib/systemd/system/"+odoo+".d/own.conf", "[Service]\nNice=2\n")
			w.units[odoo]["DropInPaths"] = "/usr/lib/systemd/system/" + odoo + ".d/own.conf"
			w.write(dir+"/own.conf", "[Service]\nUser=root\n")
		}, "has not read"},
		"one for a family that would hide one for all services": {func(w *world) {
			w.write("/etc/systemd/system/service.d/own.conf", "[Service]\nNice=2\n")
			w.units[odoo]["DropInPaths"] = "/etc/systemd/system/service.d/own.conf"
			w.write("/usr/lib/systemd/system/odoo-.service.d/own.conf", "[Service]\nUser=root\n")
		}, "has not read"},
		"a read one that would be switched off": {func(w *world) {
			w.write("/dev/null", "")
			w.write("/usr/lib/systemd/system/"+odoo+".d/user.conf", "[Service]\nUser=odoo\n")
			w.units[odoo]["DropInPaths"] = "/usr/lib/systemd/system/" + odoo + ".d/user.conf"
			w.link("/dev/null", dir+"/user.conf")
		}, "has not read"},
		"a new unit file that would hide the read one": {func(w *world) {
			w.write("/usr/lib/systemd/system/"+odoo, w.read(unitFile))
			w.units[odoo]["FragmentPath"] = "/usr/lib/systemd/system/" + odoo
			w.write(unitFile, "[Service]\nUser=root\n")
		}, "has not read"},
		"one that the read unit file hides": {func(w *world) {
			w.write("/usr/lib/systemd/system/"+odoo, "[Service]\nUser=root\n")
			w.units[odoo]["FragmentPath"] = unitFile
		}, ""},
		"a folder with two names": {func(w *world) {
			w.write("/usr/lib/systemd/system/"+odoo, w.read(unitFile))
			w.write("/usr/lib/systemd/system/"+odoo+".d/own.conf", "[Service]\nNice=1\n")
			os.Remove(w.s.at(unitFile))
			w.link("usr/lib", "/lib")
			w.unitPath = "/etc/systemd/system /lib/systemd/system /usr/lib/systemd/system"
			w.units[odoo]["FragmentPath"], w.units[odoo]["DropInPaths"] = "/usr/lib/systemd/system/"+odoo, "/usr/lib/systemd/system/"+odoo+".d/own.conf"
		}, ""},
		"one that is switched off": {func(w *world) { w.link("/dev/null", dir+"/off.conf"); w.write("/dev/null", "") }, ""},
		"our own, which a setup wrote before it was cut off": {func(w *world) {
			w.write(dropIn17, dropIn(odoo, ourPath, true))
		}, ""},
		"one with our name and another content": {func(w *world) {
			w.write(dropIn17, dropIn(odoo, ourPath, true)+"[Service]\nUser=root\n")
		}, "has not read"},
		"a change that systemd has not read": {func(w *world) { w.units[odoo]["NeedDaemonReload"] = "yes" }, "has not read"},
		"only our own is newer": {func(w *world) {
			w.units[odoo]["NeedDaemonReload"], w.units[odoo]["DropInPaths"] = "yes", dropIn17
			w.loaded = time.Now().Add(1500 * time.Millisecond)
			time.Sleep(2 * time.Second)
			w.write(dropIn17, dropIn(odoo, ourPath, true))
		}, ""},
		"another one is newer too": {func(w *world) {
			w.units[odoo]["NeedDaemonReload"], w.units[odoo]["DropInPaths"] = "yes", dropIn17
			w.loaded = time.Now().Add(-time.Hour)
			w.write(dropIn17, dropIn(odoo, ourPath, true))
		}, "has not read"},
		"a unit of another service that this user can write": {func(w *world) {
			w.write("/etc/systemd/system/other.service", "[Service]\n")
			os.Chmod(w.s.at("/etc/systemd/system/other.service"), 0o666)
		}, "other.service"},
		"a socket": {func(w *world) {
			w.write("/usr/lib/systemd/system/other.socket", "[Socket]\n")
			os.Chmod(w.s.at("/usr/lib/systemd/system/other.socket"), 0o666)
		}, "other.socket"},
		"a drop-in of another unit": {func(w *world) {
			w.write("/etc/systemd/system/cron.service.d/x.conf", "[Service]\n")
			os.Chmod(w.s.at("/etc/systemd/system/cron.service.d"), 0o777)
		}, "cron.service.d"},
		"as a member of a group": {func(w *world) {
			w.write("/etc/systemd/system/other.service", "[Service]\n")
			os.Chmod(w.s.at("/etc/systemd/system/other.service"), 0o664)
			w.users["odoo"] = "4041 odoo staff"
		}, "other.service"},
		"that only another group can write": {func(w *world) {
			w.write("/etc/systemd/system/other.service", "[Service]\n")
			os.Chmod(w.s.at("/etc/systemd/system/other.service"), 0o664)
		}, ""},
	} {
		w := newWorld(t)
		c.change(w)
		if c.want != "" {
			w.refuses(name, c.want, argsOf())
		} else if out, err := w.allow("no", argsOf()); err == nil || !strings.Contains(err.Error(), "nothing was changed") {
			t.Errorf("%s: %v\n%s", name, err, out)
		}
	}
}

// 22: a service that runs as Odoo's user and has root's rights is a way to them, whoever says that it belongs to us.
func TestAServiceOfTheSameUserWithMoreRights(t *testing.T) {
	for name, c := range map[string]struct {
		change func(*world, map[string]string)
		want   string
	}{
		"nothing more":              {func(*world, map[string]string) {}, ""},
		"a command with all rights": {func(_ *world, p map[string]string) { p["ExecStartPreEx"] = execLine("/usr/bin/x", "privileged") }, "full rights"},
		"an added right":            {func(_ *world, p map[string]string) { p["AmbientCapabilities"] = "cap_sys_admin" }, "cap_sys_admin"},
		"a group like root":         {func(_ *world, p map[string]string) { p["SupplementaryGroups"] = "docker" }, "docker"},
	} {
		for _, args := range [][]string{argsOf(), argsOf("--also", "helper.service")} {
			w := newWorld(t)
			w.service("helper.service", "odoo", "/usr/bin/x")
			c.change(w, w.units["helper.service"])
			if c.want != "" {
				w.refuses(name, c.want, args)
			} else if _, err := w.allow("no", args); err == nil || !strings.Contains(err.Error(), "nothing was changed") {
				t.Errorf("%s: %v", name, err)
			}
		}
	}
	w := newWorld(t) // one job of cron's runs as Odoo's user, and cron itself is root's
	w.service("cron.service", "root", "/usr/sbin/cron -f")
	w.child("cron.service", "/system.slice/cron.service", "900", "4041", "/bin/sh /opt/job")
	if out, err := w.allow("no", argsOf()); err == nil || !strings.Contains(err.Error(), "nothing was changed") || !strings.Contains(out, "cron.service runs as the same user") {
		t.Errorf("%v\n%s", err, out)
	}
}
