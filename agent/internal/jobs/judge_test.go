package jobs

// Who else the code of an environment reaches, when the server does not say it plainly.

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

func staging(more ...string) []string {
	return append(argsOf(append([]string{"--kind", "staging"}, more...)...), "--accept-rules")
}

// child is a process below a service: a program that the service started, and as whom.
func (w *world) child(unit, group, pid, uid, command string) {
	w.write("/sys/fs/cgroup/system.slice/"+unit+group+"/cgroup.procs", pid+"\n")
	w.write("/proc/"+pid+"/cmdline", strings.ReplaceAll(command, " ", "\x00")+"\x00")
	w.write("/proc/"+pid+"/environ", "LANG=C\x00")
	w.runsAs(pid, uid)
}

func TestDeploySharedOrUnknown(t *testing.T) {
	const other = "[options]\ndb_user = b\ndb_name = b\n"
	b := func(conf, command string) func(*world) {
		return func(w *world) { w.write("/etc/odoo/b.conf", conf); w.service("b.service", "other", command) }
	}
	inOdoo := "/usr/bin/odoo -c /etc/odoo/b.conf"
	for name, c := range map[string]struct {
		change func(*world)
		want   string
	}{
		// The unit says root, its processes say something else.
		"below a manager": {func(w *world) {
			w.service("supervisor.service", "root", "/usr/bin/supervisord")
			w.child("supervisor.service", "/b", "990", "4041", "/usr/bin/x")
		}, "supervisor.service"},
		"the second below it": {func(w *world) {
			w.write("/etc/odoo/b.conf", other)
			w.write("/etc/odoo/c.conf", "[options]\ndb_user = odoo\ndb_name = c\n")
			w.service("supervisor.service", "root", "/usr/bin/supervisord")
			w.child("supervisor.service", "/b", "990", "4042", inOdoo)
			w.child("supervisor.service", "/c", "991", "4042", "/usr/bin/odoo -c /etc/odoo/c.conf")
		}, "supervisor.service"},
		"only for a while": {func(w *world) {
			w.service("b.service", "root", "/usr/bin/x")
			w.write("/proc/102/status", "Uid:\t0\t4041\t0\t0\n")
		}, "b.service"},
		"its unit is gone": {func(w *world) {
			w.service("b.service", "root", "/usr/bin/x")
			w.runsAs("102", "4041")
			w.units["b.service"]["LoadState"] = "not-found"
		}, "b.service"},
		"the role of its process": {func(w *world) { // not the one of the unit
			w.users["odoo4"] = "4044 odoo4"
			w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\ndb_user = odoo4\n")
			w.write("/etc/odoo/b.conf", "[options]\n")
			w.service("b.service", "root", "/usr/bin/x")
			w.child("b.service", "/b", "990", "4044", inOdoo)
		}, "b.service"},
		"stopped, as another user": {func(w *world) {
			w.service("b.service", "root", "/usr/bin/sudo -u erp /srv/odoo-bin -c /etc/odoo/b.conf")
			w.write("/etc/odoo/b.conf", other)
			w.stop("b.service")
		}, "b.service"},
		"without a fixed user": {func(w *world) {
			b("[options]\ndb_user = odoo\n", inOdoo)(w)
			w.units["b.service"]["User"], w.units["b.service"]["DynamicUser"] = "", "yes"
		}, "b.service"},
		"the kernel does not say": {func(w *world) { os.RemoveAll(w.s.at("/sys/fs/cgroup")) }, "cannot be seen"},
		"nor for one process": {func(w *world) {
			w.service("b.service", "root", "/usr/bin/x")
			w.write("/proc/102/status", "Name:\tx\n")
		}, "b.service"},
		// An Odoo whose role nobody can tell.
		"no settings named":  {b(other, "/usr/bin/odoo"), "b.service"},
		"a relative path":    {b(other, "/usr/bin/odoo -c b.conf"), "b.service"},
		"settings not there": {b(other, "/usr/bin/odoo -c /etc/odoo/gone.conf"), "b.service"},
		"settings a pipe": {func(w *world) {
			b(other, "/usr/bin/odoo -c /etc/odoo/pipe.conf")(w)
			unix.Mkfifo(w.s.at("/etc/odoo/pipe.conf"), 0o644)
		}, "b.service"},
		"settings far too large": {func(w *world) {
			b(other, inOdoo)(w)
			w.sparse("/etc/odoo/b.conf")
		}, "b.service is an Odoo, and nobody can say"},
		"not settings of Odoo's": {b("x", inOdoo), "b.service"},
		"a role in its variables": {func(w *world) {
			b(other, inOdoo)(w)
			w.write("/proc/102/environ", "A=b\x00PGUSER=odoo\x00")
		}, "b.service"},
		"stopped, with a variable in its unit": {func(w *world) {
			b(other, inOdoo)(w)
			w.write("/etc/systemd/system/b.service", "[Service]\nEnvironment=PGUSER=odoo\n")
			w.stop("b.service")
		}, "b.service"},
		"only its workers are seen": {func(w *world) {
			b(other, "/usr/bin/x")(w)
			w.write("/proc/102/cmdline", "odoo: WorkerHTTP 102 b\x00")
		}, "b.service"},
		"the server by another name": {b("[options]\ndb_user = odoo\ndb_host = 10.0.0.5\n", inOdoo), "b.service"},
		"the socket by another name": {func(w *world) {
			b("[options]\ndb_user = odoo\ndb_host = /run/pg\n", inOdoo)(w)
			os.Symlink("postgresql", w.s.at("/run/pg"))
		}, "b.service"},
		// Databases.
		"a database of somebody else in db_name": {func(w *world) {
			w.pg = `{"found":true,"strong":false,"databases":[["prod",true,false]]}`
		}, `"prod"`},
		"no db_name and two databases": {func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\n")
			w.pg = `{"found":true,"strong":false,"databases":[["a1",true,true],["b1",true,true]]}`
		}, "db_name"},
	} {
		w := newWorld(t)
		c.change(w)
		w.refuses(name, c.want, staging())
		w.refuses(name, "--accept-rules", staging())
		if out := w.mustAllow(argsOf()); !strings.Contains(out, "SHARED") || !strings.Contains(out, c.want) {
			t.Errorf("%s: not said:\n%s", name, out)
		}
	}
}

// What is known and separate stays separate.
func TestDeployNotShared(t *testing.T) {
	const theirs = "[options]\ndb_user = b\ndb_name = b\n"
	for name, change := range map[string]func(*world){
		"another Odoo with its own role": func(w *world) {
			w.write("/etc/odoo/b.conf", theirs)
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
		},
		"its role is the name of its user": func(w *world) {
			w.write("/etc/odoo/b.conf", "[options]\n")
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
		},
		"with workers that have titles": func(w *world) {
			w.write("/etc/odoo/b.conf", theirs)
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
			w.child("b.service", "/w", "990", "4042", "x")
			w.write("/proc/990/cmdline", "odoo: WorkerHTTP 990 b\x00")
		},
		"its start line has a variable": func(w *world) {
			w.write("/etc/odoo/b.conf", theirs)
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
			w.units["b.service"]["ExecStartEx"] = execLine("/usr/bin/odoo -c $CONF", "")
		},
		"the same role on another PostgreSQL": func(w *world) {
			w.write("/etc/odoo/b.conf", "[options]\ndb_user = odoo\ndb_port = 5433\n")
			w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
		},
		"a process that ended meanwhile": func(w *world) {
			w.service("b.service", "root", "/usr/bin/x")
			w.write("/sys/fs/cgroup/system.slice/b.service/cgroup.procs", "102\n999\n")
		},
		"a masked unit that does not run": func(w *world) {
			w.units["b.service"] = map[string]string{"Id": "b.service", "LoadState": "masked", "MainPID": "0", "User": "odoo"}
		},
		"one database, and no db_name": func(w *world) {
			w.write("/etc/odoo/odoo.conf", "[options]\n")
		},
	} {
		w := newWorld(t)
		change(w)
		out, err := w.allow("yes", staging())
		if err != nil || strings.Contains(out, "SHARED") {
			t.Errorf("%s: %v\n%s", name, err, out)
		}
	}
}

// The settings are those that root wrote in the unit: Odoo's user can rewrite the command line of its own process.
func TestDeploySettingsOfTheStartLine(t *testing.T) {
	const line = "/opt/odoo/odoo-bin -c /etc/odoo/odoo.conf"
	for name, c := range map[string][3]string{ // the start line, the process, the refusal
		"another file":          {line, "python3 /opt/odoo/odoo-bin -c /etc/odoo/x.conf", "odoo.conf"},
		"another role":          {line, "python3 " + line + " -r harmless", "start line"},
		"another database":      {line + " -d prod", "python3 " + line + " -d else", "start line"},
		"no file in the unit":   {"/usr/bin/run-odoo", line, "start line"},
		"a variable instead":    {"/opt/odoo/odoo-bin -c $CONF", line, "start line"},
		"a relative one":        {"/opt/odoo/odoo-bin -c odoo.conf", line, "start line"},
		"a variable for a role": {line + " -r $ROLE", line + " -r odoo", "start line"},
	} {
		w := newWorld(t)
		w.write("/etc/odoo/x.conf", "[options]\ndb_name = prod\n")
		w.units[odoo]["ExecStartEx"] = execLine(c[0], "")
		w.write("/proc/100/cmdline", strings.ReplaceAll(c[1], " ", "\x00")+"\x00")
		w.refuses(name, c[2], argsOf())
	}
	w := newWorld(t) // the interpreter of the script's first line is no difference
	w.units[odoo]["ExecStartEx"] = execLine(line+" -d prod", "")
	w.write("/proc/100/cmdline", strings.ReplaceAll("/usr/bin/python3 "+line+" -d prod", " ", "\x00")+"\x00")
	w.mustAllow(argsOf())
}

// Odoo takes its database and its role from these variables too, and which one wins depends on its version.
func TestDeployLoginInVariables(t *testing.T) {
	for name, change := range map[string]func(*world, string){
		"in the process": func(w *world, v string) { w.write("/proc/100/environ", "A=b\x00"+v+"=planted-secret\x00") },
		"in the unit": func(w *world, v string) {
			w.write("/etc/systemd/system/"+odoo, "[Service]\nEnvironment=\"A=b\" "+v+"=planted-secret\n")
		},
		"in a file": func(w *world, v string) {
			w.units[odoo]["EnvironmentFiles"] = "/etc/default/odoo (ignore_errors=no)"
			w.write("/etc/default/odoo", v+"=planted-secret\n")
		},
	} {
		for _, v := range []string{"PGUSER", "PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGSERVICE"} {
			w := newWorld(t)
			change(w, v)
			w.refuses(name+" "+v, v, argsOf())
		}
	}
	w := newWorld(t)
	w.write("/proc/100/environ", "PGPASSWORD=planted-secret\x00PGAPPNAME=x\x00")
	w.mustAllow(argsOf())
	for _, v := range []string{"PGUSER", "PGDATABASE"} { // an empty one takes the place of odoo.conf too
		w = newWorld(t)
		w.write("/proc/100/environ", v+"=\x00")
		w.refuses("an empty "+v, v, argsOf())
	}
}

// Odoo reads more spellings than SHISO does. The command names the line and refuses; for another Odoo nobody can say.
func TestDeploySettingsThatOdooReadsOtherwise(t *testing.T) {
	for what, conf := range map[string]string{
		"a colon":                    "[options]\ndb_name = prod\ndb_user: acme\n",
		"a colon, then a sign":       "[options]\ndb_name = prod\ndb_user: acme=1\n",
		"every option is indented":   "[options]\n  db_name = prod\n  db_user = acme\n",
		"after an indented comment":  "[options]\n  # x\n  db_user = acme\n",
		"no value":                   "[options]\ndb_name = prod\ndb_user\n",
		"twice":                      "[options]\ndb_name = prod\ndb_user = odoo\ndb_user = acme\n",
		"twice, in capitals":         "[options]\ndb_name = prod\ndb_user = odoo\nDB_USER = acme\n",
		"a second section":           "[options]\ndb_name = prod\n[options]\ndb_user = acme\n",
		"a section that is a value":  "[options]\ndb_name = prod\n [x]\ndb_user = acme\n",
		"the section for all":        "[options]\ndb_name = prod\n[DEFAULT]\ndb_user = acme\n",
		"and before the options":     "[DEFAULT]\ndb_user = acme\n[options]\ndb_name = prod\n",
		"text behind the section":    "[options] x\ndb_name = prod\ndb_user = acme\n",
		"an old line end":            "[options]\ndb_name = prod\nproxy_mode = True\rdb_user = acme\n",
		"another kind of space":      "[options]\ndb_name = prod\n\u00a0db_user = acme\n",
		"a separator that is hidden": "[options]\ndb_name = prod\n\x1fdb_user = acme\n",
	} {
		w := newWorld(t)
		w.write("/etc/odoo/odoo.conf", conf)
		w.refuses(what, "line ", argsOf())
		w = newWorld(t)
		w.write("/etc/odoo/b.conf", conf)
		w.service("b.service", "other", "/usr/bin/odoo -c /etc/odoo/b.conf")
		if out := w.mustAllow(argsOf()); !strings.Contains(out, "b.service is an Odoo, and nobody can say") {
			t.Errorf("%s, in another Odoo:\n%s", what, out)
		}
	}
	// It says where the options belong.
	w := newWorld(t)
	w.write("/etc/odoo/odoo.conf", "[options]\ndb_name = prod\n\n[DEFAULT]\ndb_user = acme\n")
	w.refuses("the section for all", "line 4 begins [DEFAULT]", argsOf())
	// Another name for Odoo, which ignores it.
	w = newWorld(t)
	w.write("/etc/odoo/odoo.conf", "[default]\ndb_user = acme\n[options]\ndb_name = prod\n")
	w.mustAllow(argsOf())
	w = newWorld(t)
	w.write("/etc/odoo/odoo.conf", "# made by hand\r\n[options]\r\n; a comment\r\naddons_path = /a,\r\n    /b\r\n\r\n\t/c\r\ndb_name=prod\r\nDB_USER\t= odoo\r\nadmin_passwd = a:b=c\r\n\r\n[queue_job]\r\nchannels: root:2\r\n")
	w.mustAllow(argsOf())
}

// What is no plain file is not even opened: opening a device can already do something. A socket shows it, because the
// kernel has another answer for whoever opens one.
func TestOnlyAPlainFileIsOpened(t *testing.T) {
	w := newWorld(t)
	w.write("/etc/odoo/x", "")
	unix.Mknod(w.s.at("/etc/odoo/socket"), unix.S_IFSOCK|0o666, 0)
	os.Symlink("socket", w.s.at("/etc/odoo/link"))
	os.Symlink("x", w.s.at("/etc/odoo/file"))
	for path, flags := range map[string]int{"/etc/odoo/socket": 0, "/etc/odoo/link": 0, "/etc/odoo/file": unix.O_NOFOLLOW, "/etc/odoo": 0} {
		if _, _, err := w.s.readSmall(path, flags); err == nil || !strings.Contains(err.Error(), path+" is not a file") {
			t.Errorf("%s: %v", path, err)
		}
	}
	if _, _, err := w.s.readSmall("/etc/odoo/file", 0); err != nil {
		t.Errorf("a link to a file: %v", err)
	}
	if _, _, err := w.s.readSmall("/etc/odoo/none", 0); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("no file: %v", err)
	}
}

// A file on another server's disk can wait for ever when it is opened or read.
func TestAReadHasAnEnd(t *testing.T) {
	never := make(chan int)
	defer close(never)
	began := time.Now()
	if _, err := within(50*time.Millisecond, func() (int, error) { return <-never, nil }); !errors.Is(err, errNoAnswer) || time.Since(began) > 5*time.Second {
		t.Errorf("%v after %s", err, time.Since(began))
	}
	if n, err := within(time.Minute, func() (int, error) { return 7, os.ErrClosed }); n != 7 || err != os.ErrClosed {
		t.Errorf("%d %v", n, err)
	}
	if readLimit > 5*time.Second {
		t.Errorf("a read takes up to %s, and the whole look %s", readLimit, lookLimit)
	}
}

// Whoever calls the command says where programs are looked for, and it runs them as root.
func TestTheCommandLooksForProgramsInTheSystemOnly(t *testing.T) {
	t.Setenv("PATH", "/srv/somebody/bin")
	if err := Command(t.Context(), []string{"help"}, strings.NewReader(""), &bytes.Buffer{}); err == nil || os.Getenv("PATH") != systemPath {
		t.Errorf("%v, PATH=%s", err, os.Getenv("PATH"))
	}
}

// sparse makes a file 64 times as large as what may be read, without filling the disk.
func (w *world) sparse(path string) {
	if err := os.Truncate(w.s.at(path), 64*maxSmall); err != nil {
		w.t.Fatal(err)
	}
}

// The same for the command that allows a backup.
func TestBackupReadsSmallFilesOnly(t *testing.T) {
	was := here
	defer func() { here = was }()
	for want, change := range map[string]func(*world){
		"/etc/odoo/odoo.conf is not a file": func(w *world) {
			os.Remove(w.s.at("/etc/odoo/odoo.conf"))
			unix.Mkfifo(w.s.at("/etc/odoo/odoo.conf"), 0o644)
		},
		"/etc/odoo/odoo.conf is too large": func(w *world) { w.sparse("/etc/odoo/odoo.conf") },
		"/proc/102/cmdline is too large":   func(w *world) { w.sparse("/proc/102/cmdline") },
	} {
		w := newWorld(t)
		w.users["nobody"] = "65534 nobody"
		w.service("b.service", "nobody", "/usr/bin/odoo -c /etc/odoo/odoo.conf")
		change(w)
		here = w.s
		u := good()
		u.Service = "b.service"
		if _, err := here.inspect(t.Context(), &u); err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%v, want %q", err, want)
		}
	}
}

// A file that belongs to somebody else never makes the command wait.
func TestDeployPipesInPlaceOfFiles(t *testing.T) {
	for name, change := range map[string]func(*world){
		"odoo.conf": func(w *world) {
			os.Remove(w.s.at("/etc/odoo/odoo.conf"))
			unix.Mkfifo(w.s.at("/etc/odoo/odoo.conf"), 0o644)
		},
		"/etc/default/odoo": func(w *world) {
			w.units[odoo]["EnvironmentFiles"] = "/etc/default/odoo (ignore_errors=no)"
			w.write("/etc/default/x", "")
			unix.Mkfifo(w.s.at("/etc/default/odoo"), 0o644)
		},
		"too large": func(w *world) {
			w.sparse("/etc/odoo/odoo.conf")
		},
	} {
		w := newWorld(t)
		change(w)
		done := make(chan error, 1)
		go func() { _, err := w.allow("yes", argsOf()); done <- err }()
		select {
		case err := <-done:
			if err == nil || !strings.Contains(err.Error(), name) {
				t.Errorf("%s: %v", name, err)
			}
		case <-time.After(5 * time.Second):
			t.Errorf("%s: the command waits", name)
		}
	}
}

// look alone decides, so that a run finds what the command found: --also is part of it.
func TestDeployLookKnowsAlso(t *testing.T) {
	w := newWorld(t)
	w.service("files.service", "odoo", "/usr/bin/python3 -m http.server")
	w.mustAllow(argsOf("--also", "files.service"))
	l := w.list()
	if shared, err := w.s.look(t.Context(), &l); err != nil || len(shared) > 0 {
		t.Fatal(shared, err)
	}
	w.service("files.service", "odoo", "/usr/bin/odoo -c /etc/odoo/odoo.conf")
	if _, err := w.s.look(t.Context(), &l); err == nil || !strings.Contains(err.Error(), "files.service is an Odoo") {
		t.Errorf("it is an Odoo now: %v", err)
	}
}

// The reason is PostgreSQL's own answer, short and without a password, and not the question that was asked.
func TestDeploySaysWhatPostgreSQLAnswered(t *testing.T) {
	for name, c := range map[string]struct{ says, want string }{
		"a login":    {`psql: error: FATAL:  Peer authentication failed for user "postgres"`, "Peer authentication failed"},
		"a password": {"psql: error: password=planted-secret postgres://x:planted-secret@h/db FATAL:  no", "FATAL: no"},
		"a long one": {"FATAL:  first " + strings.Repeat("é", 5000), "FATAL: first"},
		"no answer":  {"", "exit status 2"},
	} {
		w := newWorld(t)
		w.s.run = func(ctx context.Context, uid int, program string, args ...string) (string, error) {
			if program == "psql" {
				return run(ctx, 0, "sh", "-c", `printf %s "$0"; exit 2`, c.says)
			}
			return w.run(ctx, uid, program, args...)
		}
		_, refused := w.allow("yes", argsOf())
		out := fmt.Sprint(refused)
		at := strings.Index(out, "cannot be asked")
		if at < 0 || !strings.Contains(out[at:], c.want) || strings.Contains(out, "planted-secret") || strings.Contains(out, "printf") {
			t.Fatalf("%s: %s", name, out)
		}
		if reason, _, _ := strings.Cut(out[at:], "; nobody"); len([]rune(reason)) > 400 {
			t.Errorf("%s: %d letters", name, len([]rune(reason)))
		}
	}
}

// bk1e sets the memory of a job with `systemctl --runtime set-property`, and systemd then adds one drop-in to the unit
// of the backup until the server restarts. That one leaves it the backup of this service; anything else does not.
func TestTheMemoryOfABackupKeepsItOurs(t *testing.T) {
	const (
		unit    = "shiso-job-backup-acme.service"
		dir     = "/run/systemd/system.control/" + unit + ".d"
		memory  = dir + "/50-MemoryMax.conf"
		written = "# This is a drop-in unit file extension, created via \"systemctl set-property\"\n# or an equivalent operation. Do not edit.\n[Service]\nMemoryMax=268435456\n"
	)
	set := func(paths, text string) *world {
		w := newWorld(t)
		w.backup(odoo, "")
		w.units[unit]["DropInPaths"] = paths
		w.write(memory, text)
		return w
	}
	if out := set(memory, written).mustAllow(staging()); strings.Contains(out, "SHARED") {
		t.Error(out)
	}
	for name, w := range map[string]*world{
		"another name":        set(dir+"/51-MemoryMax.conf", written),
		"another folder":      set("/etc/systemd/system/"+unit+".d/50-MemoryMax.conf", written),
		"of another unit":     set("/run/systemd/system.control/other.service.d/50-MemoryMax.conf", written),
		"a second drop-in":    set(memory+" /etc/systemd/system/"+unit+".d/x.conf", written),
		"another property":    set(memory, "[Service]\nUser=root\n"),
		"a second line":       set(memory, written+"ExecStartPre=/bin/x\n"),
		"no number":           set(memory, "[Service]\nMemoryMax=infinity\n"),
		"another section":     set(memory, "[Unit]\nMemoryMax=1\n"),
		"a continuation":      set(memory, "[Service]\nMemoryMax=1\\\n"),
		"others can write it": set(memory, written),
		"a link":              set(memory, written),
	} {
		switch name {
		case "others can write it":
			os.Chmod(w.s.at(memory), 0o666)
		case "a link":
			w.write("/srv/memory.conf", written)
			os.Remove(w.s.at(memory))
			os.Symlink(w.s.at("/srv/memory.conf"), w.s.at(memory))
		}
		if out, err := w.allow("yes", append(staging(), "--accept-rules")); err == nil || !strings.Contains(err.Error(), unit) {
			t.Errorf("%s: %v\n%s", name, err, out)
		}
	}
}
