package jobs

import (
	"os"
	"strconv"
	"strings"
	"testing"
)

// unitOfAGroup is a unit file that the group of these tests may write.
func (w *world) unitOfAGroup() {
	w.write("/etc/systemd/system/other.service", "[Service]\n")
	os.Chmod(w.s.at("/etc/systemd/system/other.service"), 0o664)
}

// hasGroups is what the kernel says about a process of this user with these groups.
func (w *world) hasGroups(pid, uid, gid, groups string) {
	w.write("/proc/"+pid+"/status", "Name:\tx\nUid:\t"+strings.Repeat(uid+"\t", 3)+uid+"\nGid:\t"+strings.Repeat(gid+"\t", 3)+gid+"\nGroups:\t"+groups+" \n")
}

// Every way in which code of the Odoo's user can have a group counts: two names can have one number, a process of this
// number has its own groups, and a unit can get its user from its name.
func TestEveryGroupOfTheUser(t *testing.T) {
	gid := strconv.Itoa(os.Getgid())
	for what, change := range map[string]func(*world){
		"a second name of the number": func(w *world) {
			w.users["zalias"] = "4041 zalias staff"
			w.service("alias.service", "zalias", "/usr/bin/x")
		},
		"a process that a unit of root started as the user": func(w *world) {
			w.service("init.service", "root", "/usr/bin/x")
			w.hasGroups(w.units["init.service"]["MainPID"], "4041", "4041", gid)
		},
		"a process with it as main group": func(w *world) {
			w.service("init.service", "root", "/usr/bin/x")
			w.hasGroups(w.units["init.service"]["MainPID"], "4041", gid, "")
		},
		"a group that a process still has": func(w *world) { w.hasGroups(w.units[odoo]["MainPID"], "4041", "4041", "44 "+gid) },
		"a user from the name of the unit": func(w *world) {
			w.service("odoo.service", "odoo", "/usr/bin/x")
			w.units["odoo.service"]["User"], w.units["odoo.service"]["DynamicUser"] = "", "yes"
			w.units["odoo.service"]["SupplementaryGroups"] = gid
			w.stop("odoo.service")
		},
		"a number with a zero in front": func(w *world) {
			w.groups = map[string]string{gid: gid}
			w.units[odoo]["SupplementaryGroups"] = "0" + gid
		},
	} {
		w := newWorld(t)
		change(w)
		w.unitOfAGroup()
		w.refuses(what, "other.service", argsOf())
	}
}

// A second name of the number is asked about its own groups, which can be as good as root.
func TestASecondNameThatIsAsGoodAsRoot(t *testing.T) {
	w := newWorld(t)
	w.users["zalias"] = "4041 zalias docker"
	w.service("alias.service", "zalias", "/usr/bin/x")
	w.refuses("a second name in the group docker", "docker", argsOf())
}

// The restore test asks the same question about a unit whose processes nobody can see.
func TestAnOdooOfASecondNameThatCannotBeSeen(t *testing.T) {
	w := newWorld(t)
	w.users["zalias"] = "4041 zalias"
	w.write("/etc/odoo/b.conf", "[options]\ndb_name = b\ndata_dir = /var/lib/b\n")
	w.service("b.service", "zalias", "/usr/bin/odoo -c /etc/odoo/b.conf")
	w.write("/proc/"+w.units["b.service"]["MainPID"]+"/status", "Name: b\n")
	if _, _, _, err := w.s.otherOdoos(t.Context(), odoo, accountOf{name: "odoo", uid: "4041"}); err == nil {
		t.Error("its files are not known, and nothing is said")
	}
}

// A unit without User= that takes its user from its name is an Odoo of that user too.
func TestAnOdooWhoseUnitNamesItsUser(t *testing.T) {
	w := newWorld(t)
	w.service("odoo.service", "odoo", "/usr/bin/odoo")
	w.units["odoo.service"]["User"], w.units["odoo.service"]["DynamicUser"] = "", "yes"
	w.stop("odoo.service")
	if _, _, _, err := w.s.otherOdoos(t.Context(), odoo, accountOf{name: "odoo", uid: "4041"}); err == nil {
		t.Error("its files are not known, and nothing is said")
	}
}
