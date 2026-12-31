package jobs

// What a run of a deploy looks at before Odoo would be stopped. Every case is a good order with one thing changed, and
// in none of them is a unit stopped or Odoo closed.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"reflect"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
	"unsafe"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const closedMark = "/var/lib/shiso-closed/systemd:" + odoo

// neverClosed: since the call numbered from, nothing was stopped but a question of the job's own that was still
// there, and there is no mark that keeps Odoo closed.
func (d *deploying) neverClosed(from int) {
	d.t.Helper()
	for _, call := range d.calls[from:] {
		if strings.HasPrefix(call, "systemctl stop ") && call != "systemctl stop -- "+pendingUnit {
			d.t.Errorf("a unit was stopped: %s", call)
		}
	}
	if _, err := os.Lstat(d.s.at(closedMark)); !errors.Is(err, fs.ErrNotExist) {
		d.t.Errorf("Odoo is closed: %v", err)
	}
}

// ends takes the order and wants this word, without anything being stopped.
func (d *deploying) ends(word string, alters ...alter) deploy.Result {
	d.t.Helper()
	o := d.order(alters...)
	from := len(d.calls)
	result := d.refusedAfter(o, word)
	d.neverClosed(from)
	return result
}

// journalOf is what the job wrote for the administrator while f ran.
func journalOf(t *testing.T, f func()) string {
	t.Helper()
	file, err := os.CreateTemp(t.TempDir(), "journal")
	if err != nil {
		t.Fatal(err)
	}
	old := os.Stderr
	os.Stderr = file
	defer func() { os.Stderr = old }()
	f()
	text, err := os.ReadFile(file.Name())
	if err != nil {
		t.Fatal(err)
	}
	return string(text)
}

// hasFolder puts a folder of add-ons, with one module, into a release that is then placed anew.
func (d *deploying) hasFolder(release, folder string) {
	d.t.Helper()
	at := env41 + "/releases/" + release + "/code/" + folder
	d.write(at+"/mod_x/__init__.py", "")
	d.write(at+"/mod_x/__manifest__.py", "{}\n")
	d.releaseIs(release)
}

// startsWith gives the Odoo of this server an add-ons path in its start command, and sets the deploys up again.
func (d *deploying) startsWith(folders ...string) {
	d.t.Helper()
	command := d.python + "/python3 /opt/odoo/odoo-bin -c " + odooConf + " --addons-path " + strings.Join(folders, ",")
	d.units[odoo]["ExecStartEx"] = execLine(command, "")
	d.write("/etc/systemd/system/"+odoo, "[Service]\nUser=odoo\nExecStart="+command+"\n")
	d.write("/proc/"+d.units[odoo]["MainPID"]+"/cmdline", strings.ReplaceAll(command, " ", "\x00")+"\x00")
	d.mustAllow(changed())
}

// Every folder of the releases that will be in the add-ons path is a folder of the new release and holds a module.
// The journal names the entry by its number, never by its value.
func TestEveryFolderOfTheReleasesThatWillBeInForceIsInTheNewRelease(t *testing.T) {
	const extra = currentCode + "/extra"
	// The release r1 runs and has the folder "extra"; r2 has not.
	onlyBefore := func(d *deploying) {
		d.hasFolder("r1", "extra")
		d.runsNow()
	}
	for name, c := range map[string]struct {
		change func(d *deploying)
		order  func(d *deploying) alter
		entry  int // 0: the order passes
	}{
		"a folder that only the old release has": {change: func(d *deploying) {
			onlyBefore(d)
			d.folders(odooFolder, currentCode, extra)
		}, entry: 3},
		"a folder without a module": {change: func(d *deploying) {
			d.write(env41+"/releases/r2/code/extra/readme", "")
			d.releaseIs("r2")
			d.folders(odooFolder, extra, currentCode)
		}, entry: 2},
		"a file": {change: func(d *deploying) {
			d.write(env41+"/releases/r2/code/notes.txt", "")
			d.releaseIs("r2")
			d.folders(currentCode, currentCode+"/notes.txt")
		}, entry: 2},
		"a folder that the order adds": {order: func(d *deploying) alter {
			return d.addonsPath([]string{currentCode, currentCode + "/none", odooFolder})
		}, entry: 2},
		"a folder of the start command": {change: func(d *deploying) {
			onlyBefore(d)
			d.folders(odooFolder, currentCode)
			d.startsWith(currentCode, extra)
		}, entry: 2},

		"the new release has the folder": {change: func(d *deploying) {
			d.hasFolder("r2", "extra")
			d.folders(odooFolder, currentCode, extra)
		}},
		"a folder that is missing outside the releases": {change: func(d *deploying) {
			d.folders(odooFolder, "/srv/none", currentCode)
		}},
		"the order takes the missing folder away": {change: func(d *deploying) {
			onlyBefore(d)
			d.folders(odooFolder, currentCode, extra)
		}, order: func(d *deploying) alter { return d.addonsPath([]string{currentCode, odooFolder}) }},
		"the start command counts over odoo.conf": {change: func(d *deploying) {
			onlyBefore(d)
			d.folders(currentCode, extra)
			d.startsWith(currentCode)
		}},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			if c.change != nil {
				c.change(d)
				d.checked()
			}
			var alters []alter
			if c.order != nil {
				alters = append(alters, c.order(d))
			}
			if c.entry == 0 {
				d.ends(notBuilt, alters...)
				return
			}
			journal := journalOf(t, func() { d.ends("folder_missing", alters...) })
			if !regexp.MustCompile(`(folder|entry) `+strconv.Itoa(c.entry)+`\b`).MatchString(journal) || strings.Contains(journal, currentCode+"/") {
				t.Errorf("the journal names entry %d by its number only: %q", c.entry, journal)
			}
		})
	}
}

// Without the drop-in, as systemd has read it, the mark would keep nothing closed.
func TestWithoutTheDropInThatSystemdHasReadARunIsRefused(t *testing.T) {
	changes := func(from, to string) func(*deploying) {
		return func(d *deploying) {
			text := d.read(dropIn17)
			if !strings.Contains(text, from) {
				d.t.Fatalf("no %q in the drop-in: %q", from, text)
			}
			d.write(dropIn17, strings.Replace(text, from, to, 1))
		}
	}
	for name, c := range map[string]struct {
		change func(d *deploying)
		want   string
	}{
		"no drop-in":                        {func(d *deploying) { os.Remove(d.s.at(dropIn17)) }, "set_up_again"},
		"no condition":                      {changes("ConditionPathExists=", "#ConditionPathExists="), "set_up_again"},
		"the condition is for another mark": {changes("/var/lib/shiso-closed/", "/var/lib/shiso-closed/x-"), "set_up_again"},
		"a line added":                      {func(d *deploying) { d.write(dropIn17, d.read(dropIn17)+"# more\n") }, "set_up_again"},
		"systemd has not read the service":  {func(d *deploying) { d.units[odoo]["NeedDaemonReload"] = "yes" }, "set_up_again"},
		"systemd has read it":               {func(d *deploying) { d.units[odoo]["NeedDaemonReload"] = "no" }, notBuilt},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			o := d.order()
			c.change(d)
			same, from := d.asItWas(), len(d.calls)
			if said := d.runs(o); said != "refused:"+c.want {
				t.Errorf("%q, want refused:%s", said, c.want)
			}
			same()
			d.neverClosed(from)
		})
	}
}

// unitRuns adds a unit of a job in this state, and lets systemctl answer "is-active" for it.
func (d *deploying) unitRuns(name, user, text, state string) {
	d.t.Helper()
	d.service(name, user, "/usr/local/bin/shiso-agent job run")
	d.write("/etc/systemd/system/"+name, text)
	d.isIn(name, state)
}

func (d *deploying) isIn(name, state string) {
	if state == "inactive" || state == "failed" {
		d.stop(name)
	}
	d.units[name]["ActiveState"] = state
	run := d.s.run
	d.s.run = func(ctx context.Context, uid int, program string, args ...string) (string, error) {
		if program == "systemctl" && args[0] == "is-active" && args[len(args)-1] == name {
			d.calls = append(d.calls, program+" "+strings.Join(args, " "))
			if state != "active" {
				return state + "\n", errors.New("exit status 3")
			}
			return "active\n", nil
		}
		return run(ctx, uid, program, args...)
	}
}

// backupsOf installs the backup job of one database of this environment, stopped, and names its folder.
func (d *deploying) backupsOf(name, database string, change ...func(*backupUnit)) (folder string) {
	d.t.Helper()
	u := good()
	u.Name, u.Service, u.Database, u.Folder = name, odoo, database, "/var/backups/shiso/"+name
	for _, c := range change {
		c(&u)
	}
	d.unitRuns(u.unit()+".service", u.User, u.render(), "inactive")
	return u.Folder
}

func manifestOf(database string, complete bool) string {
	b, _ := json.Marshal(copydb.Manifest{Format: 1, Method: "copy", Complete: complete, Database: copydb.Database{Name: database},
		Problems: []copydb.Problem{}, NotChecked: []string{}, Files: []copydb.File{}})
	return string(b)
}

// holds writes the manifest of one backup and gives what an order says of it.
func (d *deploying) holds(folder, id, database, manifest string) map[string]any {
	d.t.Helper()
	d.write(folder+"/"+id+"/manifest.json", manifest)
	sum := sha256.Sum256([]byte(manifest))
	return map[string]any{"database": database, "id": id, "manifest_sha256": hex.EncodeToString(sum[:])}
}

// The backups that an order names are looked for in the folder of that database's own backup job.
func TestTheBackupsOfAnOrderAreThereAndAsItSays(t *testing.T) {
	const id, incomplete = "20270115T000000Z-abcdefgh", "20270115T000000Z-abcdefgh.not-complete"
	const most = 64 << 20
	whole := manifestOf("prod", true)
	// In a folder of this environment's job for the database.
	there := func(id, manifest string) func(*deploying) map[string]any {
		return func(d *deploying) map[string]any { return d.holds(d.backupsOf("e41-d7", "prod"), id, "prod", manifest) }
	}
	elsewhere := func(name, database string, change ...func(*backupUnit)) func(*deploying) map[string]any {
		return func(d *deploying) map[string]any {
			return d.holds(d.backupsOf(name, database, change...), id, "prod", whole)
		}
	}
	padded := func(size int) string { return whole + strings.Repeat(" ", size-len(whole)) }
	for name, c := range map[string]struct {
		backup func(d *deploying) map[string]any
		want   []string
	}{
		"a whole backup":                   {there(id, whole), []string{notBuilt}},
		"one that is said to be not whole": {there(incomplete, manifestOf("prod", false)), []string{notBuilt}},
		"a manifest of 64 MB":              {there(id, padded(most)), []string{notBuilt}},

		"no backup job": {func(d *deploying) map[string]any { return d.holds("/var/backups/shiso/e41-d7", id, "prod", whole) }, []string{"backup_missing"}},
		"no such backup": {func(d *deploying) map[string]any {
			b := d.holds(d.backupsOf("e41-d7", "prod"), id, "prod", whole)
			b["id"] = "20270116T000000Z-abcdefgh"
			return b
		}, []string{"backup_missing"}},
		"the job of another environment": {elsewhere("e40-d7", "prod"), []string{"backup_missing"}},
		"the job of another database":    {elsewhere("e41-d8", "else"), []string{"backup_missing"}},
		"the job of another service":     {elsewhere("e41-d7", "prod", func(u *backupUnit) { u.Service = "odoo-18.service" }), []string{"backup_missing"}},

		"another SHA-256": {func(d *deploying) map[string]any {
			b := there(id, whole)(d)
			b["manifest_sha256"] = strings.Repeat("1", 64)
			return b
		}, []string{"backup_changed"}},
		"the manifest of another database":         {there(id, manifestOf("else", true)), []string{"backup_changed"}},
		"not whole, under the name of a whole one": {there(id, manifestOf("prod", false)), []string{"backup_changed"}},
		"whole, under the name of one that is not": {there(incomplete, whole), []string{"backup_changed"}},

		"a manifest that is a link": {func(d *deploying) map[string]any {
			folder := d.backupsOf("e41-d7", "prod")
			b := d.holds(folder, id, "prod", whole)
			at := d.s.at(folder + "/" + id + "/manifest.json")
			if err := errors.Join(os.Rename(at, at+".real"), os.Symlink("manifest.json.real", at)); err != nil {
				d.t.Fatal(err)
			}
			return b
		}, []string{"backup_missing", "backup_changed"}},
		"a backup folder that is a link": {func(d *deploying) map[string]any {
			folder := d.backupsOf("e41-d7", "prod")
			b := d.holds(folder, "real", "prod", whole)
			if err := os.Symlink("real", d.s.at(folder+"/"+id)); err != nil {
				d.t.Fatal(err)
			}
			b["id"] = id
			return b
		}, []string{"backup_missing", "backup_changed"}},
		"a manifest over 64 MB": {there(id, padded(most+1)), []string{"backup_missing", "backup_changed"}},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			b := c.backup(d)
			word := c.want[0]
			o := d.order(ofDeploy("backups", []any{b}))
			same, from := d.asItWas(), len(d.calls)
			said, result := d.sends(runRequest(o))
			same()
			d.neverClosed(from)
			if !slices.ContainsFunc(c.want, func(w string) bool { return said == "refused:"+w }) {
				t.Fatalf("%q, want refused:%s", said, strings.Join(c.want, " or "))
			}
			if word != notBuilt && !slices.Equal(result["database"], []string{"prod"}) {
				t.Errorf("the database is not named: %v", result)
			}
			if r, _ := d.runRecord(); r.Phase != deploy.RunDone || r.Outcome != "refused" {
				t.Errorf("run.json: %+v", r)
			}
		})
	}
}

// Each database has its own backup: one manifest never stands for two.
func TestTwoDatabasesNeverShareOneManifest(t *testing.T) {
	const id = "20270115T000000Z-abcdefgh"
	for name, shared := range map[string]bool{"each its own": false, "one for both": true} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t, databases("a1", "b1"))
			first := d.backupsOf("e41-d1", "a1")
			second := d.backupsOf("e41-d2", "b1")
			a := d.holds(first, id, "a1", manifestOf("a1", true))
			of := "b1"
			if shared {
				of = "a1"
			}
			b := d.holds(second, id, "b1", manifestOf(of, true))
			if !shared {
				d.ends(notBuilt, ofDeploy("backups", []any{a, b}))
				return
			}
			if result := d.ends("backup_changed", ofDeploy("backups", []any{a, b})); !slices.Equal(result["database"], []string{"b1"}) {
				t.Errorf("%v", result)
			}
		})
	}
}

// A backup's connection would spoil the copy of a database: no job of this environment that opens one may run.
func TestAJobOfTheEnvironmentThatRunsRefusesTheRun(t *testing.T) {
	backup := func(name string, change ...func(*backupUnit)) func(d *deploying, state string) {
		return func(d *deploying, state string) {
			d.backupsOf(name, "prod", change...)
			d.isIn("shiso-job-backup-"+name+".service", state)
		}
	}
	restore := func(environment string) func(d *deploying, state string) {
		return func(d *deploying, state string) {
			u := restoreUnit{Name: "e" + environment, Environment: environment, Service: odoo, Port: 5432}
			if environment != "41" {
				u.Service = "odoo-18.service"
			}
			d.unitRuns(u.unit()+".service", "root", u.render(), state)
		}
	}
	facts := func(d *deploying, state string) {
		d.units["shiso-job-facts-e41.service"] = map[string]string{"Id": "shiso-job-facts-e41.service", "LoadState": "loaded", "ActiveState": state,
			"MainPID": "0", "FragmentPath": "/etc/systemd/system/shiso-job-facts-e41.service", "DropInPaths": ""}
		d.isIn("shiso-job-facts-e41.service", state)
	}
	for name, c := range map[string]struct {
		job   func(d *deploying, state string)
		state string
		want  string
	}{
		"a backup":                     {backup("e41-d7"), "active", "job_running"},
		"a backup that starts":         {backup("e41-d7"), "activating", "job_running"},
		"a restore test":               {restore("41"), "active", "job_running"},
		"a restore test that starts":   {restore("41"), "activating", "job_running"},
		"the facts job":                {facts, "active", "job_running"},
		"the facts job that starts":    {facts, "activating", "job_running"},
		"a backup that has ended":      {backup("e41-d7"), "inactive", notBuilt},
		"a restore test that failed":   {restore("41"), "failed", notBuilt},
		"the facts job that has ended": {facts, "inactive", notBuilt},
		"a backup of another environment": {backup("e40-d7", func(u *backupUnit) {
			u.Service, u.Database, u.User, u.Role, u.Conf = "odoo-18.service", "else", "other", "other", "/etc/odoo/dev.conf"
		}), "active", notBuilt},
		"a restore test of another environment": {restore("40"), "active", notBuilt},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			c.job(d, c.state)
			d.ends(c.want)
		})
	}
}

// answered runs the order and gives the answer. A cancel file may stay beside the requests, so unlike sends it does
// not want that folder empty.
func (d *deploying) answered(o *setup.Order) string {
	d.t.Helper()
	d.ask(runRequest(o))
	_, lines := d.start()
	g := deploy.Gather{ID: requestID}
	for _, l := range lines {
		if ended, err := g.Add(l); err != nil {
			d.t.Fatalf("%v: %q", err, lines)
		} else if ended {
			return strings.Join(append(slices.Clone(g.Result["result"]), g.Result["reason"]...), ":")
		}
	}
	d.t.Fatalf("no end: %q", lines)
	return ""
}

// onPending calls f once, when the job starts the question about the modules: one of the looks.
func (d *deploying) onPending(f func()) {
	done := false
	d.during = func() {
		if done || len(d.calls) == 0 {
			return
		}
		if slices.ContainsFunc(d.calls, func(c string) bool {
			return c == "systemctl start "+pendingUnit || strings.HasSuffix(c, " "+pendingUnit) && strings.HasPrefix(c, "systemctl start")
		}) {
			done = true
			f()
		}
	}
}

// The cancel file of this run counts while Odoo has not been closed. The agent writes it into the folder of the
// requests, with the invocation ID of the run in its name, as for a backup.
func TestACancelBeforeTheLastLookEndsTheRun(t *testing.T) {
	const this, other = "0a0b0c0d0e0f00010203040506070809", "99999999999999999999999999999999"
	plant := func(d *deploying, id string) { d.write(requests+"/cancel-"+id, "") }
	for name, c := range map[string]struct {
		cancel func(d *deploying)
		want   string
	}{
		"during the looks":  {func(d *deploying) { d.onPending(func() { plant(d, this) }) }, "cancelled"},
		"of an earlier run": {func(d *deploying) { d.onPending(func() { plant(d, other) }) }, "refused:" + notBuilt},
		"after the last look": {func(d *deploying) {
			steps := 0
			runStep = func() {
				if steps++; steps == 5 { // the end is about to be written
					plant(d, this)
				}
			}
		}, "refused:" + notBuilt},
	} {
		t.Run(name, func(t *testing.T) {
			t.Setenv("INVOCATION_ID", this)
			t.Cleanup(func() { runStep = func() {} })
			d := deployable(t)
			o := d.order()
			c.cancel(d)
			same, from := d.asItWas(), len(d.calls)
			said := d.answered(o)
			same()
			d.neverClosed(from)
			outcome, _, _ := strings.Cut(c.want, ":")
			r, _ := d.runRecord()
			if !strings.HasPrefix(said, c.want) || r.Phase != deploy.RunDone || r.Outcome != outcome || r.ClosedAt != "" {
				t.Errorf("%q, run.json %+v, want %s", said, r, c.want)
			}
		})
	}
}

// Once the record says "closed", a cancel no longer counts.
func TestACancelDoesNotCountOnceTheRecordSaysClosed(t *testing.T) {
	const this = "0a0b0c0d0e0f00010203040506070809"
	t.Setenv("INVOCATION_ID", this)
	d := deployable(t)
	l := d.list()
	seam, ok := any(d.s).(interface {
		cancelAsked(List, deploy.Run) bool
	})
	if !ok {
		t.Fatal("no look at the cancel file: func (s server) cancelAsked(l List, run deploy.Run) bool")
	}
	accepted, closed := deploy.Run{Version: 1, Phase: deploy.RunAccepted}, deploy.Run{Version: 1, Phase: deploy.RunClosed}
	if seam.cancelAsked(l, accepted) {
		t.Error("nobody asked")
	}
	d.write(requests+"/cancel-"+this, "")
	if !seam.cancelAsked(l, accepted) {
		t.Error("a cancel before Odoo is closed counts")
	}
	for _, run := range []deploy.Run{closed, {Version: 1, Phase: deploy.RunOpened}, {Version: 1, Phase: deploy.RunGoingBack}} {
		if seam.cancelAsked(l, run) {
			t.Errorf("a cancel counts in the phase %s", run.Phase)
		}
	}
}

// A recorded number more than 70 minutes ahead of the clock is left out: it is of no order that could be signed.
func TestARecordedNumberFarAheadOfTheClockIsLeftOut(t *testing.T) {
	ahead := func(d *deploying, minutes int) int64 { return d.number() + int64(minutes)*60_000 }
	inState := func(d *deploying, number int64) {
		state := deploy.NoState()
		state.LastNumber = number
		d.write(state41, state.Text())
	}
	inRecord := func(d *deploying, number int64) {
		d.write(run41, deploy.Run{Version: 1, Order: strings.Repeat("a", 64), Operation: agentID, Phase: deploy.RunDone,
			AcceptedAt: "2027-01-15T08:00:00Z", Outcome: "refused", Reason: notBuilt, Number: number}.Text())
		os.Chmod(d.s.at(run41), 0o600)
	}
	for name, record := range map[string]func(*deploying, int64){"the state": inState, "run.json": inRecord} {
		for _, minutes := range []int{69, 70, 71} {
			t.Run(name+" "+strconv.Itoa(minutes)+" minutes ahead", func(t *testing.T) {
				d := deployable(t)
				record(d, ahead(d, minutes))
				if minutes <= 70 {
					d.refusedAtOnce(d.order(), statement.ErrOldNumber.Code)
					return
				}
				d.ends(notBuilt)
				if d.lastNumber() != d.number() {
					t.Errorf("the state keeps %d, not the number of the order", d.lastNumber())
				}
			})
		}
	}
	t.Run("the state far ahead, run.json not", func(t *testing.T) {
		d := deployable(t)
		inState(d, ahead(d, 71))
		inRecord(d, ahead(d, 10))
		d.refusedAtOnce(d.order(), statement.ErrOldNumber.Code)
	})
}

// odoo.conf can change while the looks run: the names of the record of the releases in use are never enough then.
func TestAnOdooConfThatBecomesUncertainDuringTheLooksRefusesTheRun(t *testing.T) {
	for name, damage := range map[string]func(d *deploying){
		"addons_path twice": func(d *deploying) { d.write(odooConf, d.read(odooConf)+"addons_path = "+currentCode+"\n") },
		"a section that Odoo reads too": func(d *deploying) {
			d.write(odooConf, "[DEFAULT]\naddons_path = /x\n"+d.read(odooConf))
		},
		"gone": func(d *deploying) { os.Remove(d.s.at(odooConf)) },
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			o := d.order()
			d.onPending(func() { damage(d) })
			from := len(d.calls)
			said := d.runs(o)
			d.neverClosed(from)
			if !strings.HasPrefix(said, "refused:") || said == "refused:"+notBuilt {
				t.Errorf("%q", said)
			}
		})
	}
}

// All the looks of a run have one end, ten minutes after they begin.
func TestAllTheLooksOfARunHaveOneEndOfTenMinutes(t *testing.T) {
	d := deployable(t)
	o := d.order()
	run := d.s.run
	var ends []time.Time
	without := []string{}
	looks := 0
	d.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		if r, there := d.runRecord(); there && r.Phase == deploy.RunAccepted { // the record is written: the looks
			looks++
			end, has := ctx.Deadline()
			if !has {
				without = append(without, name+" "+strings.Join(args, " "))
			} else {
				ends = append(ends, end)
			}
		}
		return run(ctx, uid, name, args...)
	}
	before := time.Now()
	d.refusedAfter(o, notBuilt)
	after := time.Now()
	if looks == 0 {
		t.Fatal("no look was seen")
	}
	if len(without) > 0 {
		t.Errorf("without an end: %q", without)
	}
	// A look may have a shorter end of its own; none has a later one, and there is one end of all of them.
	var one []time.Time
	for _, end := range ends {
		if end.After(after.Add(10 * time.Minute)) {
			t.Errorf("a look ends later than 10 minutes after the looks began: %v", end.Sub(before))
		}
		if end.After(before.Add(9*time.Minute)) && !slices.ContainsFunc(one, end.Equal) {
			one = append(one, end)
		}
	}
	if len(one) != 1 || one[0].Before(before.Add(10*time.Minute)) {
		t.Errorf("%d ends about 10 minutes ahead, want one, 10 minutes after the looks began", len(one))
	}
}

// endable is a context whose end the test chooses: by end, or after a number of looks at it.
type endable struct {
	context.Context
	mu    sync.Mutex
	left  int // looks at it until it ends; 0: none
	ended bool
	done  chan struct{}
}

func newEndable(after int) *endable {
	return &endable{Context: context.Background(), left: after, done: make(chan struct{})}
}

func (e *endable) end() {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.endLocked()
}

func (e *endable) endLocked() {
	if !e.ended {
		e.ended = true
		close(e.done)
	}
}

func (e *endable) look() bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.left > 0 {
		if e.left--; e.left == 0 {
			e.endLocked()
		}
	}
	return e.ended
}

func (e *endable) Done() <-chan struct{} { e.look(); return e.done }

func (e *endable) Err() error {
	if e.look() {
		return context.DeadlineExceeded
	}
	return nil
}

// endsTheLooksAt gives the server looks whose end the test chooses, in place of the ten minutes of a real run. begin is
// called when the looks begin.
func (d *deploying) endsTheLooksAt(clock *endable, begin func()) {
	d.t.Helper()
	field := reflect.ValueOf(&d.s).Elem().FieldByName("looks")
	want := reflect.TypeOf((func(context.Context) (context.Context, context.CancelFunc))(nil))
	if !field.IsValid() || field.Type() != want {
		d.t.Fatal("no seam for the end of the looks: a field of server, looks func(context.Context) (context.Context, context.CancelFunc); nil: 10 minutes")
	}
	looks := func(context.Context) (context.Context, context.CancelFunc) {
		begin()
		return clock, func() {}
	}
	reflect.NewAt(field.Type(), unsafe.Pointer(field.UnsafeAddr())).Elem().Set(reflect.ValueOf(looks))
}

// When the end of the looks passes, the run is refused with its own word, whichever look was running: also while the
// release is read, where an error otherwise means that the release is bad.
func TestLooksThatPassTheirEndRefuseTheRun(t *testing.T) {
	question := "systemctl start --wait -- " + pendingUnit
	for name, c := range map[string]struct {
		large  bool   // the release has a large file, and the end comes after 50 looks at the context: inside that file
		atOnce bool   // the end has passed when the looks begin
		during string // the end passes while this program runs
	}{
		"before the first look":                 {atOnce: true},
		"during the question about the modules": {during: question},
		"while the release is read":             {large: true},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			after := 0
			if c.large {
				d.write(env41+"/releases/r2/code/sale_x/large.bin", strings.Repeat("x", 64<<20))
				d.releaseIs("r2")
				after = 50
			}
			o := d.order()
			clock := newEndable(after)
			d.endsTheLooksAt(clock, func() {
				if c.atOnce {
					clock.end()
				}
			})
			run := d.s.run
			d.s.run = func(ctx context.Context, uid int, program string, args ...string) (string, error) {
				select {
				case <-clock.done: // no program starts any more, and a look that was left behind does nothing
					return "", context.DeadlineExceeded
				default:
				}
				said, err := run(ctx, uid, program, args...)
				if program+" "+strings.Join(args, " ") == c.during {
					clock.end()
					return "", context.DeadlineExceeded
				}
				return said, err
			}
			from := len(d.calls)
			same := d.asItWas()
			if said := d.runs(o); said != "refused:time_limit" {
				t.Errorf("%q, want refused:time_limit", said)
			}
			same()
			d.neverClosed(from)
			if r, _ := d.runRecord(); r.Phase != deploy.RunDone || r.Reason != "time_limit" {
				t.Errorf("run.json: %+v", r)
			}
		})
	}
}

// Reading a release stops when the looks end, also in the middle of one large file.
func TestReadingAReleaseStopsWhenTheLooksEnd(t *testing.T) {
	d := deployable(t)
	d.write(env41+"/releases/r2/code/sale_x/large.bin", strings.Repeat("x", 64<<20))
	d.releaseIs("r2")
	o := d.order()
	root, err := os.OpenRoot(d.s.at(env41))
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()

	t.Run("releases.Check", func(t *testing.T) {
		check, ok := any(releases.Check).(func(context.Context, *os.Root, string, int) (releases.Record, error))
		if !ok {
			t.Fatal("releases.Check does not take a context: Check(ctx, env, name, uid)")
		}
		if _, err := check(context.Background(), root, "r2", d.s.uid); err != nil {
			t.Fatal(err)
		}
		// 20 looks at the context: more than a look for each of the few files, fewer than the parts of the large one.
		for name, after := range map[string]int{"ended already": 1, "ends inside a file": 20} {
			if _, err := check(newEndable(after), root, "r2", d.s.uid); !errors.Is(err, context.DeadlineExceeded) {
				t.Errorf("%s: %v", name, err)
			}
		}
	})
	t.Run("Environment.Ready", func(t *testing.T) {
		l := d.list()
		e, err := d.s.openEnvironment(l)
		if err != nil {
			t.Fatal(err)
		}
		ready, ok := any(e).(interface {
			Ready(context.Context, statement.Statement) error
		})
		if !ok {
			t.Fatal("Environment.Ready does not take a context: Ready(ctx, order)")
		}
		var order statement.Statement
		if err := json.Unmarshal([]byte(o.Statement), &order); err != nil {
			t.Fatal(err)
		}
		if err := ready.Ready(context.Background(), order); err != nil {
			t.Fatal(err)
		}
		if err := ready.Ready(newEndable(20), order); !errors.Is(err, context.DeadlineExceeded) {
			t.Errorf("%v", err)
		}
	})
}
