package deploy

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	place    = "/opt/shiso/envs/41"
	ours     = place + "/current/code"
	confPath = "/etc/odoo/odoo.conf"
	acme     = "# planted-secret\n[options]\nadmin_passwd = planted-secret\naddons_path = /opt/odoo/addons,\n   # planted-secret\n   /opt/custom\nx_secret = a\n  planted-secret\n[DEFAULT]\ndb_password = planted-secret\n"
	acmeNew  = "# planted-secret\n[options]\nadmin_passwd = planted-secret\naddons_path = " + ours + ",/opt/odoo/addons\n   # planted-secret\nx_secret = a\n  planted-secret\n[DEFAULT]\ndb_password = planted-secret\n"
)

// withConf is an environment whose service reads an odoo.conf, below a folder in place of "/".
type withConf struct {
	server
	root string
}

func newWithConf(t *testing.T, text string) withConf {
	t.Helper()
	s := withConf{newServer(t), t.TempDir()}
	os.MkdirAll(s.root+"/etc/odoo", 0o755)
	if err := os.WriteFile(s.root+confPath, []byte(text), 0o640); err != nil {
		t.Fatal(err)
	}
	os.WriteFile(s.records+"/"+FingerprintFile, []byte(NewFingerprintKey()), 0o600)
	return s
}

func (s withConf) open(t *testing.T) *Environment {
	t.Helper()
	e := s.server.open(t)
	e.Server, e.Place, e.Conf = s.root, place, confPath
	return e
}

func (s withConf) conf() string {
	raw, _ := os.ReadFile(s.root + confPath)
	return string(raw)
}

// module makes a finished release whose code/ holds a module, and returns its content number.
func (s withConf) module(t *testing.T, name string) string {
	t.Helper()
	at := s.env + "/releases/" + name
	os.MkdirAll(at+"/code/sale_x", 0o755)
	os.WriteFile(at+"/code/sale_x/__init__.py", nil, 0o644)
	os.WriteFile(at+"/code/sale_x/__manifest__.py", nil, 0o644)
	os.MkdirAll(at+"/code/docs/api", 0o755)
	os.WriteFile(at+"/code/docs/api/text", nil, 0o644)
	os.Symlink("/etc", at+"/code/etc")
	os.Symlink("..", at+"/code/docs/round")
	s.place(t, name)
	code, err := os.OpenRoot(at + "/code")
	if err != nil {
		t.Fatal(err)
	}
	defer code.Close()
	files, err1 := releases.Read(code, os.Getuid())
	number, err2 := statement.ContentNumber(files)
	raw, _ := os.ReadFile(at + "/release.json")
	var r releases.Record
	if err := errors.Join(err1, err2, json.Unmarshal(raw, &r)); err != nil {
		t.Fatal(err)
	}
	r.ContentNumber = number
	os.WriteFile(at+"/release.json", []byte(r.Text()), 0o600)
	return number
}

// orderWith is an order that changes the folders from what a check read.
func (s withConf) orderWith(t *testing.T, e *Environment, name, number string, after ...string) statement.Statement {
	t.Helper()
	before, mark, err := e.Addons()
	if err != nil {
		t.Fatal(err)
	}
	o := orderFor(e, name, number)
	o.Deploy.AddonsPath = &statement.AddonsPath{Before: before, After: after, FileSHA256: mark}
	return o
}

func carryOut(e *Environment, o statement.Statement) error {
	if err := e.Accept(o); err != nil {
		return err
	}
	return e.Apply(o)
}

// secrets looks for the planted passwords in everything that stays in the state folder, and for a half-written file.
func (s withConf) secrets(t *testing.T, what string) {
	t.Helper()
	entries, _ := os.ReadDir(s.records)
	for _, f := range entries {
		raw, _ := os.ReadFile(s.records + "/" + f.Name())
		if strings.Contains(string(raw), planted) || f.Name() == savedFile {
			t.Errorf("%s: %s is left in the state folder: %q", what, f.Name(), raw)
		}
	}
	if left, _ := os.ReadDir(s.root + filepath.Dir(confPath)); len(left) != 1 {
		t.Errorf("%s: left beside odoo.conf: %v", what, left)
	}
}

// Rules 1, 5, 8: the folders change with the link, and go back with it.
func TestTheFoldersChangeWithTheLink(t *testing.T) {
	s := newWithConf(t, acme)
	number := s.module(t, "r1")
	e := s.open(t)
	if err := carryOut(e, s.orderWith(t, e, "r1", number, ours, "/opt/odoo/addons")); err != nil {
		t.Fatal(err)
	}
	if s.conf() != acmeNew || s.link() != "releases/r1" {
		t.Errorf("%q, link %q", s.conf(), s.link())
	}
	info, err := os.Stat(s.records + "/" + savedFile)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Errorf("what is kept for the way back: %v %v", info, err)
	}
	if err := s.open(t).Restore(); err != nil || s.conf() != acme || s.link() != "" {
		t.Errorf("back: %v %q, link %q", err, s.conf(), s.link())
	}
	s.secrets(t, "after Restore")
	e = s.open(t)
	if err := carryOut(e, s.orderWith(t, e, "r1", number, ours, "/opt/odoo/addons")); err != nil {
		t.Fatal(err)
	}
	if err := e.Finish(); err != nil || s.conf() != acmeNew {
		t.Errorf("%v %q", err, s.conf())
	}
	s.secrets(t, "after Finish")
	if err := s.open(t).Restore(); err != nil || s.conf() != acmeNew {
		t.Errorf("a finished change went back: %v %q", err, s.conf())
	}
}

// Rule 11.
func TestTheSameFoldersWriteNothing(t *testing.T) {
	s := newWithConf(t, acme)
	number := s.module(t, "r1")
	before, _ := os.Stat(s.root + confPath)
	e := s.open(t)
	if err := carryOut(e, s.orderWith(t, e, "r1", number, "/opt/odoo/addons", "/opt/custom")); err != nil {
		t.Fatal(err)
	}
	after, _ := os.Stat(s.root + confPath)
	if !os.SameFile(before, after) || !after.ModTime().Equal(before.ModTime()) || s.conf() != acme || s.link() != "releases/r1" {
		t.Errorf("%v %v %q", before, after, s.conf())
	}
	s.secrets(t, "unchanged")
}

// Rules 2, 8 and 9: what an order may put into the file.
func TestTheFoldersOfAnOrder(t *testing.T) {
	const old = "/opt/odoo/addons"
	s := newWithConf(t, strings.Replace(acme, "/opt/custom", "/opt/custom*,/opt/my addons,"+place+"/releases/r0/code,"+ours+"/gone,//opt/shiso/envs/42/current/code,/opt/./shiso/envs/42/current/code,/opt/x/../shiso/envs/42/code", 1))
	number := s.module(t, "r1")
	os.MkdirAll(s.env+"/releases/r2/code/other", 0o755)
	os.MkdirAll(s.root+"/tmp/x/sale_x", 0o755)
	refused := func(what string, after ...string) {
		t.Helper()
		e, was, saved := s.open(t), s.conf(), s.saved()
		err := carryOut(e, s.orderWith(t, e, "r1", number, after...))
		if !errors.Is(err, ErrBadFolder) || strings.Contains(err.Error(), planted) || s.conf() != was || s.saved() != saved || s.link() != "" {
			t.Errorf("%s: %v, link %q", what, err, s.link())
			s.open(t).Restore()
		}
		s.secrets(t, what)
	}
	for _, c := range []string{"\n", "\r", ",", "$", "~", "*", "?", "[", "%", ";", "#", " ", "'", `"`, `\`, "\t", "\u00a0", "\x00", "="} {
		module := s.env + "/releases/r1/code/a" + c + "b/m"
		os.MkdirAll(module, 0o755)
		os.WriteFile(module+"/__init__.py", nil, 0o644)
		os.WriteFile(module+"/__manifest__.py", nil, 0o644)
		refused(fmt.Sprintf("a path with %q", c), ours+"/a"+c+"b", old)
		os.RemoveAll(s.env + "/releases/r1/code/a" + c + "b")
	}
	for what, path := range map[string]string{
		"a leading hyphen": "-" + ours, "relative": "current/code", "two dots": ours + "/../code", "out with two dots": place + "/current/../../42/current/code", "one dot": ours + "/.",
		"two slashes": place + "//current/code", "a slash at the end": ours + "/", "elsewhere": "/tmp/x", "another environment": "/opt/shiso/envs/42/current/code",
		"a longer name": place + "/currently/code", "a longer number": place + "0/current/code", "another release": place + "/releases/r2/code", "this one by its name": place + "/releases/r1/code",
		"the link itself": place + "/current", "not there": ours + "/nothing", "a file": ours + "/file", "a module, not its folder": ours + "/sale_x", "no module": ours + "/docs",
		"a link out of the release": ours + "/etc", "empty": "",
	} {
		refused(what, path, old)
	}
	refused("twice", ours, ours, old)
	refused("an old one written otherwise", ours, old+"/")
	refused("an old one with a blank", ours, " "+old)
	refused("an old one of another release", ours, place+"/releases/r0/code")
	refused("an old one that this release does not have", ours, ours+"/gone")
	for _, other := range []string{"//opt/shiso/envs/42/current/code", "/opt/./shiso/envs/42/current/code", "/opt/x/../shiso/envs/42/code"} {
		refused("an old one of another environment, written otherwise", ours, other)
	}
	refused("none")
	// What is there already stays exactly as written, whatever it is; what is missing was signed away.
	e := s.open(t)
	if err := carryOut(e, s.orderWith(t, e, "r1", number, "/opt/my addons", ours, "/opt/custom*", ours+"/docs/round")); err != nil {
		t.Fatal(err)
	}
	if want := "addons_path = /opt/my addons," + ours + ",/opt/custom*," + ours + "/docs/round\n"; !strings.Contains(s.conf(), want) {
		t.Errorf("%q", s.conf())
	}
}

// Rules 4 and 12, and the order that names something else than the file says.
func TestAFileThatChangedSinceThePlan(t *testing.T) {
	for i := range len(acme) + 1 {
		if i > 60 && i%7 > 0 { // every place of the first lines, then some
			continue
		}
		s := newWithConf(t, acme)
		number := s.module(t, "r1")
		e := s.open(t)
		o := s.orderWith(t, e, "r1", number, ours, "/opt/odoo/addons")
		text := acme + " "
		if i < len(acme) {
			text = acme[:i] + string(acme[i]^1) + acme[i+1:]
		}
		os.WriteFile(s.root+confPath, []byte(text), 0o640)
		if err := carryOut(e, o); err == nil || s.conf() != text || s.link() != "" || strings.Contains(err.Error(), planted) {
			t.Fatalf("byte %d: %v", i, err)
		}
		s.secrets(t, "changed")
	}
	s := newWithConf(t, acme)
	number := s.module(t, "r1")
	e := s.open(t)
	rewritten := "[options]\nadmin_passwd = planted-secret\naddons_path = /opt/odoo/addons,/opt/custom\n"
	o := s.orderWith(t, e, "r1", number, ours, "/opt/odoo/addons")
	os.WriteFile(s.root+confPath, []byte(rewritten), 0o640)
	if err := carryOut(e, o); err == nil || !strings.Contains(err.Error(), "check again") {
		t.Errorf("rewritten: %v", err)
	}
	e = s.open(t)
	if err := carryOut(e, s.orderWith(t, e, "r1", number, ours, "/opt/odoo/addons")); err != nil {
		t.Errorf("after a new check: %v", err)
	}
	for what, change := range map[string]func(*Environment, *statement.AddonsPath){
		"another before":              func(_ *Environment, a *statement.AddonsPath) { a.Before = []string{"/opt/custom", "/opt/odoo/addons"} },
		"another file":                func(_ *Environment, a *statement.AddonsPath) { a.FileSHA256 = strings.Repeat("0", 64) },
		"nobody looked at the server": func(e *Environment, _ *statement.AddonsPath) { e.Conf = "" },
	} {
		s := newWithConf(t, acme)
		number := s.module(t, "r1")
		e := s.open(t)
		o := s.orderWith(t, e, "r1", number, ours, "/opt/odoo/addons")
		change(e, o.Deploy.AddonsPath)
		if err := carryOut(e, o); err == nil || s.conf() != acme || s.link() != "" {
			t.Errorf("%s: %v", what, err)
		}
	}
}

// Rule 3.
func TestOnlyThePlainFileInItsPlace(t *testing.T) {
	for what, change := range map[string]string{
		"a link":                "mv odoo/odoo.conf odoo/x && ln -s x odoo/odoo.conf",
		"a link elsewhere":      "mv odoo/odoo.conf x && ln -s ../x odoo/odoo.conf",
		"a pipe":                "rm odoo/odoo.conf && mkfifo odoo/odoo.conf",
		"a folder":              "rm odoo/odoo.conf && mkdir odoo/odoo.conf",
		"a second name":         "ln odoo/odoo.conf x",
		"a folder that is one":  "mv odoo y && ln -s y odoo",
		"not there":             "rm odoo/odoo.conf",
		"far too large":         "truncate -s 100G odoo/odoo.conf",
		"runs with more rights": "chmod 4640 odoo/odoo.conf",
	} {
		s := newWithConf(t, acme)
		number := s.module(t, "r1")
		e := s.open(t)
		o := s.orderWith(t, e, "r1", number, ours)
		cmd := exec.Command("sh", "-c", change)
		cmd.Dir = s.root + "/etc"
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatal(string(out))
		}
		if _, _, err := e.Addons(); err == nil {
			t.Errorf("%s: a check reads it", what)
		}
		if err := carryOut(e, o); err == nil || s.link() != "" || strings.Contains(err.Error(), planted) {
			t.Errorf("%s: %v", what, err)
		}
	}
	// Changed while it is read, and between the reading and the swap.
	for what, change := range map[string]string{
		"written to":              "echo >> odoo/odoo.conf",
		"written to and set back": "touch -r odoo/odoo.conf t && echo x > x && cat odoo/odoo.conf > y && cat y > odoo/odoo.conf && touch -r t odoo/odoo.conf",
		"another file":            "cp -p odoo/odoo.conf x && mv x odoo/odoo.conf",
		"another folder":          "cp -rp odoo x && mv odoo y && mv x odoo",
		"a link to the folder":    "mv odoo y && ln -s y odoo",
		"a second name":           "ln odoo/odoo.conf x",
	} {
		for _, when := range []string{"read", "written"} {
			s := newWithConf(t, acme)
			number := s.module(t, "r1")
			e := s.open(t)
			o := s.orderWith(t, e, "r1", number, ours)
			if err := e.Accept(o); err != nil {
				t.Fatal(err)
			}
			done := false
			swap := func() {
				if done {
					return
				}
				done = true
				time.Sleep(10 * time.Millisecond) // the clock of the disk
				cmd := exec.Command("sh", "-c", change)
				cmd.Dir = s.root + "/etc"
				if out, err := cmd.CombinedOutput(); err != nil {
					t.Fatal(string(out))
				}
			}
			if when == "read" {
				whileReading = swap
			} else {
				e.step = func() {
					if half, _ := filepath.Glob(s.root + "/etc/odoo/.*"); len(half) > 0 {
						swap()
					}
				}
			}
			err := e.Apply(o)
			whileReading = func() {}
			if err == nil || !done || strings.Contains(s.conf(), "shiso") || s.link() != "" || strings.Contains(err.Error(), planted) {
				t.Errorf("%s while %s: %v, changed %v, %q", what, when, err, done, s.conf())
			}
			filepath.Walk(s.root, func(p string, info os.FileInfo, _ error) error {
				if strings.Contains(info.Name(), "shiso") && !strings.Contains(what, "folder") {
					t.Errorf("%s while %s: %s is left", what, when, p)
				}
				return nil
			})
		}
	}
}

// aclOf gives a user of its own the right to read, as `setfacl -m u:1234:r` writes it.
func aclOf(mode uint16) []byte {
	b := binary.LittleEndian.AppendUint32(nil, 2)
	for _, e := range [][3]uint32{{1, uint32(mode >> 6 & 7), ^uint32(0)}, {2, 4, 1234}, {4, uint32(mode >> 3 & 7), ^uint32(0)}, {16, uint32(mode >> 3 & 7), ^uint32(0)}, {32, uint32(mode & 7), ^uint32(0)}} {
		b = binary.LittleEndian.AppendUint16(b, uint16(e[0]))
		b = binary.LittleEndian.AppendUint16(b, uint16(e[1]))
		b = binary.LittleEndian.AppendUint32(b, e[2])
	}
	return b
}

// Rule 7. As root the owner is another one too; elsewhere it is the one who runs the test.
func TestTheNewFileHasTheRightsOfTheOldOne(t *testing.T) {
	for _, mode := range []uint32{0o600, 0o640, 0o664, 0o444, 0o755} {
		for _, acl := range []bool{false, true} {
			s := newWithConf(t, acme)
			at := s.root + confPath
			number := s.module(t, "r1")
			if err := unix.Setxattr(s.root+"/etc/odoo", "system.posix_acl_default", aclOf(0o770), 0); err != nil { // a new file would get this
				t.Fatal(err)
			}
			if acl {
				if err := unix.Setxattr(at, "system.posix_acl_access", aclOf(uint16(mode)), 0); err != nil {
					t.Fatal(err)
				}
			}
			unix.Setxattr(at, "user.note", []byte("kept"), 0)
			os.Chmod(at, os.FileMode(mode))
			if os.Getuid() == 0 {
				os.Chown(at, 4041, 4042)
			}
			rights := func() string {
				var st syscall.Stat_t
				syscall.Lstat(at, &st)
				text := fmt.Sprintf("%o %d:%d", st.Mode, st.Uid, st.Gid)
				for _, name := range []string{"system.posix_acl_access", "security.selinux", "user.note"} {
					b := make([]byte, 1024)
					n, err := unix.Lgetxattr(at, name, b)
					text += fmt.Sprintf(" %s=%x %v", name, b[:max(n, 0)], err)
				}
				return text
			}
			before := rights()
			e := s.open(t)
			if err := carryOut(e, s.orderWith(t, e, "r1", number, ours, "/opt/odoo/addons")); err != nil || s.conf() != acmeNew {
				t.Fatalf("%o %v: %v", mode, acl, err)
			}
			if after := rights(); after != before {
				t.Errorf("%o %v: %s, before %s", mode, acl, after, before)
			}
			if err := s.open(t).Restore(); err != nil || rights() != before || s.conf() != acme {
				t.Errorf("%o %v, back: %v %s, before %s", mode, acl, err, rights(), before)
			}
		}
	}
}

// folderChanges are the ways a list can change; in some the new text begins like the old one, or the other way round.
var folderChanges = map[string][2]string{
	"new in front":     {"/opt/odoo/addons,\n   # planted-secret\n   /opt/custom", ours + ",/opt/odoo/addons"},
	"the last is gone": {"/opt/odoo,/opt/odoo/addons", "/opt/odoo"},
	"the last lines":   {"/opt/odoo,\n  /opt/odoo-x,\n  # planted-secret\n  /opt/odoo", "/opt/odoo,/opt/odoo-x"},
	"new behind":       {"/opt/odoo", "/opt/odoo," + ours},
	"the first stays":  {"/opt/odoo-x,/opt/odoo", "/opt/odoo-x," + ours + ",/opt/odoo"},
}

// What a killed run leaves is put in order by the next start, wherever it ended: all old or all new, and no password
// and no half file stays.
func TestTheFoldersAreWholeAfterAKill(t *testing.T) {
	if at := os.Getenv("CONF_DIE_AT"); at != "" {
		s := withConf{server{os.Getenv("ENV"), os.Getenv("RECORDS")}, os.Getenv("ROOT")}
		e := s.open(t)
		steps, _ := strconv.Atoi(at)
		die := func() {
			if steps--; steps == 0 {
				os.Exit(9)
			}
		}
		if os.Getenv("WHAT") == "restore" {
			e.step = die
			e.Restore()
			return
		}
		o := s.orderWith(t, e, "r2", os.Getenv("NUMBER"), strings.Split(os.Getenv("AFTER"), ",")...)
		e.step = die
		if err := carryOut(e, o); err != nil {
			t.Fatal(err)
		}
		if err := e.Finish(); err != nil {
			t.Fatal(err)
		}
		return
	}
	for name, change := range folderChanges {
		for _, what := range []string{"apply", "restore"} {
			killedAtEveryStep(t, what+", "+name, what, change)
		}
	}
}

func killedAtEveryStep(t *testing.T, name, what string, change [2]string) {
	t.Helper()
	{
		old := "[options]\nx = planted-secret\naddons_path = " + change[0] + "\ny = 1\n"
		parsed, err := parseConf([]byte(old))
		if err != nil {
			t.Fatal(err)
		}
		text, _, _, err := parsed.with(strings.Split(change[1], ","))
		if err != nil {
			t.Fatal(err)
		}
		seen := map[string]int{}
		for at := 1; ; at++ {
			s := newWithConf(t, old)
			s.deploy(t, "r1")
			number := s.module(t, "r2")
			if what == "restore" {
				e := s.open(t)
				if err := carryOut(e, s.orderWith(t, e, "r2", number, strings.Split(change[1], ",")...)); err != nil {
					t.Fatal(err)
				}
			}
			cmd := exec.Command(os.Args[0], "-test.run=^TestTheFoldersAreWholeAfterAKill$")
			cmd.Env = append(os.Environ(), "CONF_DIE_AT="+strconv.Itoa(at), "ENV="+s.env, "RECORDS="+s.records, "ROOT="+s.root, "NUMBER="+number, "WHAT="+what, "AFTER="+change[1])
			out, died := cmd.CombinedOutput()
			if died != nil && cmd.ProcessState.ExitCode() != 9 {
				t.Fatal(string(out))
			}
			if err := s.open(t).Restore(); err != nil {
				t.Fatalf("%s, killed at %d: %v", name, at, err)
			}
			now := current(s.open(t))
			if want := map[string]string{"r1": old, "r2": string(text)}[now]; s.conf() != want || s.link() != "releases/"+now || what == "restore" && now != "r1" {
				t.Errorf("%s, killed at %d: %s runs, link %q, %q", name, at, now, s.link(), s.conf())
			}
			s.secrets(t, fmt.Sprintf("%s, killed at %d", name, at))
			seen[now]++
			if died == nil {
				break
			}
		}
		if seen["r1"] < 6 || what == "apply" && seen["r2"] < 2 {
			t.Errorf("%s: %v", name, seen)
		}
	}
}

// The new file cannot be written, and nothing was killed: Apply itself puts back what it had not yet changed.
func TestTheNewFileCannotBeWritten(t *testing.T) {
	for name, change := range folderChanges {
		old := "[options]\naddons_path = " + change[0] + "\n"
		s := newWithConf(t, old)
		number := s.module(t, "r1")
		e := s.open(t)
		o := s.orderWith(t, e, "r1", number, strings.Split(change[1], ",")...)
		half := s.root + "/etc/odoo/.odoo.conf.shiso-new"
		e.step = func() {
			if s.link() != "" {
				os.MkdirAll(half+"/x", 0o755) // something that cannot be taken away
			}
		}
		err := carryOut(e, o)
		if now := s.open(t); now.State.Change != nil { // the file is the old one: what lies beside it holds nothing up
			t.Errorf("%s: the change is still open", name)
		}
		os.RemoveAll(half)
		if again := s.open(t).Restore(); err == nil || again != nil || s.conf() != old || s.link() != "" {
			t.Errorf("%s: %v, %v, %q", name, err, again, s.conf())
		}
		s.secrets(t, name)
	}
}

// A repair does not need the file to be as SHISO left it, and never takes away what somebody else wrote.
func TestTheRepairKeepsWhatOthersWrote(t *testing.T) {
	apply := func() withConf {
		s := newWithConf(t, acme)
		number := s.module(t, "r1")
		e := s.open(t)
		if err := carryOut(e, s.orderWith(t, e, "r1", number, ours, "/opt/odoo/addons")); err != nil {
			t.Fatal(err)
		}
		return s
	}
	s := apply()
	os.WriteFile(s.root+confPath, []byte("[options]\naddons_path = "+place+"/releases/r1/code,/opt/odoo/addons\nadmin_passwd = another\n"), 0o640)
	if err := s.open(t).Restore(); err != nil || s.conf() != "[options]\naddons_path = /opt/odoo/addons,\n   # planted-secret\n   /opt/custom\nadmin_passwd = another\n" || s.link() != "" {
		t.Errorf("Odoo wrote the file: %v %q", err, s.conf())
	}
	s.secrets(t, "after the repair")
	for what, text := range map[string]string{"nothing to read": "[options\n", "the line is gone": "[options]\nk = 1\n", "somebody chose other folders": "[options]\naddons_path = /opt/other\n",
		"one folder more": "[options]\naddons_path = " + ours + ",/opt/odoo/addons,/opt/more\n"} {
		s := apply()
		os.WriteFile(s.root+confPath, []byte(text), 0o640)
		if err := s.open(t).Restore(); err == nil || s.conf() != text || s.open(t).State.Change == nil {
			t.Errorf("%s: %v %q", what, err, s.conf())
		}
		os.WriteFile(s.root+confPath, []byte(acmeNew), 0o640) // somebody puts it in order, and the next start goes on
		if err := s.open(t).Restore(); err != nil || s.conf() != acme || s.link() != "" {
			t.Errorf("%s, afterwards: %v %q", what, err, s.conf())
		}
	}
	for what, text := range map[string]string{"gone": "", "cut off": `{"path":"/etc`, "another version": `{"path":"/etc/odoo/odoo.conf","before":["/a"],"after":["/b"],"was":"/a","now":"/b","version":2}` + "\n"} {
		s := apply()
		os.WriteFile(s.records+"/"+savedFile, []byte(text), 0o600)
		if text == "" {
			os.Remove(s.records + "/" + savedFile)
		}
		if err := s.open(t).Restore(); err == nil || s.conf() != acmeNew {
			t.Errorf("what was kept is %s: %v %q", what, err, s.conf())
		}
	}
}

// Something stands in the place of the new file before the deploy begins. It is found while nothing has changed yet.
func TestSomethingInThePlaceOfTheNewFile(t *testing.T) {
	s := newWithConf(t, acme)
	number := s.module(t, "r1")
	half := s.root + "/etc/odoo/.odoo.conf.shiso-new"
	os.MkdirAll(half+"/x", 0o755)
	e := s.open(t)
	o := s.orderWith(t, e, "r1", number, ours)
	linked := false
	e.step = func() { linked = linked || s.link() != "" }
	if err := carryOut(e, o); err == nil || linked || s.open(t).State.Change != nil || s.conf() != acme {
		t.Errorf("%v, link moved %v, %q", err, linked, s.conf())
	}
	if _, err := os.Lstat(half + "/x"); err != nil {
		t.Error("it was taken away")
	}
	os.RemoveAll(half)
	os.WriteFile(half, []byte("of a cut"), 0o600) // of ours: it goes, but not in a check
	e = s.open(t)
	o = s.orderWith(t, e, "r1", number, ours)
	if _, err := os.Lstat(half); err != nil {
		t.Error("a check took it away")
	}
	if err := carryOut(e, o); err != nil || !strings.Contains(s.conf(), ours) {
		t.Errorf("%v %q", err, s.conf())
	}
}

// In a sticky folder only the owner of a file or of the folder can replace it, and the job has no right around that.
func TestAStickyFolderOfSomebodyElse(t *testing.T) {
	s := newWithConf(t, acme)
	folder := s.root + "/etc/odoo"
	os.Chmod(folder, 0o755|os.ModeSticky)
	e := s.open(t)
	if _, _, err := e.Addons(); err != nil {
		t.Errorf("a sticky folder of its own: %v", err)
	}
	e.UID++
	if _, _, err := e.Addons(); err == nil || !strings.Contains(err.Error(), "chmod -t") {
		t.Errorf("%v", err)
	}
	os.Chmod(folder, 0o755)
	if _, _, err := e.Addons(); err != nil {
		t.Errorf("not sticky: %v", err)
	}
}

// The folder becomes a sticky one while a deploy is unfinished: the repair says what to do, and goes on after it.
func TestAFolderThatBecomesSticky(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("nothing stops root here")
	}
	s := newWithConf(t, acme)
	number := s.module(t, "r1")
	if err := carryOut(s.open(t), s.orderWith(t, s.open(t), "r1", number, ours)); err != nil {
		t.Fatal(err)
	}
	folder := s.root + "/etc/odoo"
	os.Chmod(folder, 0o555|os.ModeSticky)
	defer os.Chmod(folder, 0o755)
	e := s.open(t)
	e.UID++
	err := e.Restore()
	if err == nil || !strings.HasPrefix(err.Error(), ErrConf.Error()+": its folder ") || !strings.Contains(err.Error(), "chmod -t /etc/odoo") || s.conf() == acme {
		t.Errorf("%v", err)
	}
	os.Chmod(folder, 0o755)
	if err := s.open(t).Restore(); err != nil || s.conf() != acme {
		t.Errorf("after chmod -t: %v %q", err, s.conf())
	}
}

// An attribute that SHISO does not know would be missing in the new file, so such a file is left alone.
func TestAnAttributeThatNobodyKnows(t *testing.T) {
	s := newWithConf(t, acme)
	file := s.root + confPath
	if err := unix.Setxattr(file, "user.note", []byte("x"), 0); err != nil {
		t.Skip("this disk has no attributes: ", err)
	}
	e := s.open(t)
	if _, _, err := e.Addons(); err != nil {
		t.Errorf("a note of the administrator: %v", err)
	}
	rights := make([]byte, 20) // the right to use low ports, in the form of linux/capability.h
	binary.LittleEndian.PutUint32(rights, 0x02000000)
	binary.LittleEndian.PutUint32(rights[4:], 1<<unix.CAP_NET_BIND_SERVICE)
	if err := unix.Setxattr(file, "security.capability", rights, 0); err != nil {
		t.Skip("only root can set such an attribute: ", err)
	}
	if _, _, err := e.Addons(); err == nil || !strings.Contains(err.Error(), "security.capability") {
		t.Errorf("%v", err)
	}
}

// The folder takes no new file: nothing is changed, the link neither.
func TestTheFolderOfTheFileIsClosed(t *testing.T) {
	if os.Getuid() == 0 {
		t.Skip("root writes everywhere; the unit's own limits are in the acceptance tests")
	}
	s := newWithConf(t, acme)
	number := s.module(t, "r1")
	e := s.open(t)
	o := s.orderWith(t, e, "r1", number, ours)
	os.Chmod(s.root+"/etc/odoo", 0o555)
	defer os.Chmod(s.root+"/etc/odoo", 0o755)
	if err := carryOut(e, o); err == nil || s.link() != "" || s.open(t).State.Change != nil || s.conf() != acme {
		t.Errorf("%v, link %q", err, s.link())
	}
	s.secrets(t, "closed")
}

// The mark of the file goes through the journal, so nobody who reads it there can try passwords with it.
func TestTheFingerprintNeedsTheKeyOfTheServer(t *testing.T) {
	marks := map[string]bool{}
	for range 2 {
		s := newWithConf(t, acme)
		_, one, err1 := s.open(t).Addons()
		_, two, err2 := s.open(t).Addons()
		if err1 != nil || err2 != nil || one != two || !statement.ValidNumber(one) {
			t.Fatal(one, two, err1, err2)
		}
		marks[one] = true
		for _, text := range []string{"", "x", strings.Repeat("0", 63) + "\n"} {
			os.WriteFile(s.records+"/"+FingerprintFile, []byte(text), 0o600)
			if _, _, err := s.open(t).Addons(); err == nil {
				t.Errorf("with %q: accepted", text)
			}
		}
	}
	if len(marks) != 2 {
		t.Error("two servers give the same file the same mark")
	}
}

func TestFoldersThatOdooIgnores(t *testing.T) {
	root := t.TempDir()
	for _, f := range []string{"/a/m/__init__.py", "/a/m/__manifest__.py", "/b/m/__manifest__.py", "/c/__init__.py", "/c/__manifest__.py", "/f"} {
		os.MkdirAll(filepath.Dir(root+f), 0o755)
		os.WriteFile(root+f, nil, 0o644)
	}
	got := Ignored(root, []string{"/a", "/b", "/c", "/f", "/none", "~/x", "/a/$X", "/*", "/a/../a"})
	if strings.Join(got, " ") != "/b /c /f /none" {
		t.Error(got)
	}
}
