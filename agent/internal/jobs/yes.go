package jobs

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/config"
	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/release"
)

const (
	yesPath = "/etc/shiso-agent/server.json"
	// lockPath is held by the one command that writes. Every removal of the yes adds a letter to it, so that a command
	// that asked before sees it, also on a server that had no yes.
	lockPath = "/run/shiso-jobs.lock"

	backupsDefault  = "/var/backups/shiso"
	postgresDefault = "postgres"
)

// yes is what the administrator allowed once for the whole server. Without it no order of SHISO's counts. Every field
// is always written, so a reader can take a missing one for a fault.
type yes struct {
	Version  int      `json:"version"` // of the text that he read: a later one that gives away more needs a new yes
	Keys     []string `json:"approval_keys"`
	Since    string   `json:"since"`
	Backups  string   `json:"backup_folder"`
	Postgres string   `json:"postgres_user"` // as whom PostgreSQL runs here: nobody else is believed to be it
	// LowestNumber is the time of the yes, or of the last key that went. An order needs a higher number.
	LowestNumber int64 `json:"lowest_number"`
	// Copies are the folders of this server that backups may be copied to. Left out when there are none, so a yes of
	// before them reads as it did.
	Copies []string `json:"copies_to,omitempty"`
}

func (y yes) text() string {
	b, _ := json.Marshal(y) // strings, numbers and lists of them always marshal
	return string(b) + "\n"
}

func (y yes) check() error {
	if err := checkKeys(y.Keys); err != nil {
		return err
	}
	if since, err := time.Parse(time.RFC3339, y.Since); err != nil || since.UTC().Format(time.RFC3339) != y.Since {
		return errors.New("its date is not valid")
	}
	if y.Version != 1 || y.LowestNumber < 1 || !account.MatchString(y.Postgres) || strings.Contains(y.Postgres, "..") {
		return errors.New("a value is not valid")
	}
	for _, c := range y.Copies {
		if err := checkPath("--copies-to", c); err != nil {
			return err
		}
	}
	return checkBackups(y.Backups)
}

func checkKeys(keys []string) error {
	if len(keys) < 1 || len(keys) > 2 {
		return errors.New("--approval-key: one key, or two while SHISO changes from one to the other")
	}
	for _, k := range keys {
		if key, err := release.ParseKey(k); err != nil || base64.StdEncoding.EncodeToString(key) != k {
			return fmt.Errorf("--approval-key %q: not a key of SHISO's", k)
		}
	}
	return nil
}

func checkBackups(folder string) error {
	if err := checkPath("--backup-folder", folder); err != nil {
		return err
	}
	return outsideOurs("--backup-folder", folder)
}

// readYes answers only for a file that nobody but root can have written, and that is exactly what the command writes.
func (s server) readYes() (yes, error) {
	raw, err := s.readOwn(yesPath)
	if err != nil {
		return yes{}, err
	}
	var y yes
	if json.Unmarshal(raw, &y) != nil || !bytes.Equal([]byte(y.text()), raw) {
		return yes{}, fmt.Errorf("%s is not a yes that this version of the agent wrote: it is of another version, or somebody changed it", yesPath)
	}
	if err := y.check(); err != nil {
		return yes{}, fmt.Errorf("%s: %w", yesPath, err)
	}
	return y, nil
}

// needsYes is the reason why a command for one environment cannot go on without the yes for the server.
func (s server) needsYes() error {
	_, err := s.readYes()
	if errors.Is(err, fs.ErrNotExist) {
		return errors.New("no order of SHISO's counts on this server yet. First: sudo shiso-agent job allow server --approval-key KEY, with the key of your SHISO")
	}
	if err != nil {
		return fmt.Errorf("no order of SHISO's counts here: %w. Take it away with: sudo shiso-agent job remove server. Then allow the server again", err)
	}
	return nil
}

// enrolledPath is written by the installer at each enrolment, also one with the same address.
const enrolledPath = "/etc/shiso-agent/enrolled.json"

// seen is what a command knew when it began, to be compared once it has the lock.
type seen struct {
	paths []string
	text  string
}

// see reads the yes, the mark of a removal, the address of this server's SHISO, which agent of SHISO's this
// server has, and the command's own files.
func (s server) see(paths ...string) seen {
	var b strings.Builder
	for _, path := range append([]string{yesPath, lockPath, config.DefaultPath, enrolledPath}, paths...) {
		raw, _, err := s.readSmall(path, unix.O_NOFOLLOW)
		if err != nil && !errors.Is(err, fs.ErrNotExist) {
			raw = []byte(err.Error())
		}
		fmt.Fprintf(&b, "%q\n", raw)
	}
	return seen{paths, b.String()}
}

// agreed asks the question of every command that writes. It takes the lock after the answer, so that an open terminal
// holds up nobody, and then looks whether the server is still what the administrator read about.
func (s server) agreed(before seen, in io.Reader, out io.Writer) (*os.File, error) {
	if s.taking {
		return nil, nil // removeServer asked and has the lock; closing no file is harmless
	}
	if s.approve != nil {
		if s.see(before.paths...).text != before.text { // the installer waits for the lock ten seconds, and then goes on
			return nil, errChanged
		}
		return nil, s.approve()
	}
	if err := confirmed(in, out); err != nil {
		return nil, err
	}
	lock, err := s.lockServer()
	if err != nil {
		return nil, err
	}
	if s.see(before.paths...).text != before.text {
		lock.Close()
		return nil, errors.New("something changed while you were asked, and nothing was written. Run the command again")
	}
	return lock, nil
}

func (s server) openLock() (*os.File, error) {
	return os.OpenFile(s.at(lockPath), os.O_RDWR|os.O_APPEND|os.O_CREATE|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0o600)
}

// lockServer waits a moment for another command. Only root can open the file: whoever can read it could hold the lock.
func (s server) lockServer() (*os.File, error) {
	f, err := s.openLock()
	if err != nil {
		return nil, err
	}
	for end := time.Now().Add(s.patience); ; time.Sleep(50 * time.Millisecond) {
		if s.beforeLock != nil {
			s.beforeLock()
		}
		err := unix.Flock(int(f.Fd()), unix.LOCK_EX|unix.LOCK_NB)
		if err == nil {
			return f, nil
		}
		if err != unix.EINTR && (err != unix.EWOULDBLOCK || time.Now().After(end)) {
			f.Close()
			return nil, errors.New("another command of SHISO's writes on this server now: try again when it has ended")
		}
	}
}

// serverCommand is `job allow server` and `job remove server` on a real server.
func serverCommand(ctx context.Context, verb string, args []string, in io.Reader, out io.Writer) error {
	var err error
	if verb == "allow" {
		if _, err = helperReady(); err == nil {
			err = here.allowServer(ctx, args, in, out)
		}
	} else if len(args) > 0 {
		return errors.New(usage)
	} else if err = asRoot(); err == nil { // whether the helper works does not count here
		err = here.removeServer(ctx, in, out)
	}
	if err != nil {
		return errors.New(plain(err.Error()))
	}
	return nil
}

// allowServer writes the yes. What was chosen once stays until it is named again.
func (s server) allowServer(ctx context.Context, args []string, in io.Reader, out io.Writer) error {
	var keys, copies several
	var folder, postgres string
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.Var(&keys, "approval-key", "")
	f.StringVar(&folder, "backup-folder", "", "")
	f.StringVar(&postgres, "postgres-user", "", "")
	f.Var(&copies, "copies-to", "")
	if err := f.Parse(args); err != nil || f.NArg() > 0 {
		return errors.New(usage)
	}
	slices.Sort(keys)
	keys = slices.Compact(keys)
	if err := checkKeys(keys); err != nil {
		return err
	}
	before := s.see()
	old, err := s.readYes()
	first := errors.Is(err, fs.ErrNotExist)
	if err != nil && !first {
		return fmt.Errorf("%w. Take it away with: sudo shiso-agent job remove server. Then run this command again", err)
	}
	now := old
	if first {
		now = yes{Version: 1, Since: s.now().UTC().Format(time.RFC3339), Backups: backupsDefault, Postgres: postgresDefault}
	}
	now.Keys = keys
	if folder != "" {
		now.Backups = folder
	}
	if postgres != "" {
		now.Postgres = postgres
	}
	if len(copies) > 0 { // what is named replaces the list; an empty value alone empties it
		slices.Sort(copies)
		now.Copies = slices.DeleteFunc(slices.Compact(copies), func(c string) bool { return c == "" })
	}
	if !first && now.text() == old.text() && s.setupIsThere(ctx) && s.transfersAreThere(ctx) {
		fmt.Fprintln(out, "Everything is as this command would make it: nothing changes.")
		return nil
	}
	if err := s.canAllow(ctx, now, old); err != nil {
		return err
	}
	now.print(out, old, s.address())
	// A setup holds the lock while it runs.
	s.beforeLock = func() { s.systemctl(ctx, "stop", "--", setupName+".service") }
	lock, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer lock.Close()
	// Whoever had a key that goes can have signed ahead, and an order from before the yes was not signed for it.
	if first || slices.ContainsFunc(old.Keys, func(k string) bool { return !slices.Contains(now.Keys, k) }) {
		now.LowestNumber = s.now().UnixMilli()
	}
	if err := replaceFile(s.at(yesPath), now.text()); err != nil {
		return err
	}
	if err := s.makeSetup(ctx); err != nil {
		return fmt.Errorf("your yes is written, but the job that sets up environments is not ready: %w. Run this command again", err)
	}
	if err := s.remakeTransfers(ctx); err != nil {
		return fmt.Errorf("your yes is written, but the transfer jobs are not ready: %w. Run this command again", err)
	}
	fmt.Fprintln(out, "\nSHISO may now work on this server.")
	return nil
}

// canAllow looks at what the command would write, before it asks. A new key alone is never held up by a folder that was
// allowed before: it can be the answer to a theft.
func (s server) canAllow(ctx context.Context, now, old yes) error {
	if err := s.parents(yesPath); err != nil {
		return err
	}
	if now.Backups != old.Backups {
		if err := checkBackups(now.Backups); err != nil {
			return err
		}
		if err := s.parents(now.Backups + "/x"); err != nil {
			return fmt.Errorf("--backup-folder: %w", err)
		}
	}
	if !slices.Equal(now.Copies, old.Copies) || now.Backups != old.Backups {
		for _, c := range now.Copies {
			if err := s.checkCopies(c, now.Backups); err != nil {
				return err
			}
		}
	}
	if now.Postgres != old.Postgres && now.Postgres != postgresDefault {
		if !account.MatchString(now.Postgres) {
			return fmt.Errorf("--postgres-user %q is not a name that can be used here", now.Postgres)
		}
		if _, err := s.account(ctx, now.Postgres); err != nil {
			return fmt.Errorf("--postgres-user %s: %w", now.Postgres, err)
		}
	}
	return nil
}

// address is the SHISO of this server, as the administrator should recognise it.
func (s server) address() string {
	raw, _, err := s.readSmall(config.DefaultPath, 0)
	if err == nil {
		if c, err := config.Parse(string(raw)); err == nil {
			return "SHISO at " + plain(c.PlatformURL)
		}
	}
	return "SHISO (" + config.DefaultPath + " does not say at which address)"
}

// print is what the administrator says yes to. It names everything that this version gives away, and what nobody here
// checks. A change that gives away more needs another Version.
func (y yes) print(out io.Writer, old yes, address string) {
	fmt.Fprintf(out, `%s can watch this server. May it also work on it?

With your yes it can do this for every Odoo on this server, also for one that is added later:
  - deploy code, and change addons_path in its odoo.conf
  - back up its databases and files to %s,
    send these backups to the storage that is set in SHISO, and restore them
  - test backups and make staging copies, in closed places of their own
  - start, stop and restart it, and read its log, which can hold customers' data

It can also start, stop and restart this server's web proxy (Nginx, Caddy, Traefik) and its PostgreSQL. While one of
them is stopped, everything behind it stands still. Each of these is switched on in SHISO by itself.

For this it makes users, folders and services of its own, as root. Each environment is set up in SHISO, by a person
with the two-step code.

WHAT CAN GO WRONG

Whoever takes over SHISO can do all of this too, and this server cannot tell his orders from real ones. He can run his
own code in every Odoo of this server, with everything that the user of that Odoo can read and change.
This server still refuses:
  - an Odoo whose service runs as root
  - to deploy, or to set up an environment, without the signature of the key below
  - everything that is not in the lists above, but for what you allowed here before with another command, or wrote
    into /etc/shiso-agent/helper.toml yourself
It cannot find out whether root runs something that Odoo's user can change, for example a nightly script in a folder
of Odoo's. Then that code gets root's rights too. Look for that before you say yes.

Whoever takes over the program shiso-agent on this server needs neither SHISO nor a code to stop, start or restart a
service for which "Start and stop" is switched on, to read a log for which "Logs" is switched on, and to start a backup
or a test that is set up.

`, address, y.Backups)
	if len(y.Copies)+len(old.Copies) > 0 {
		fmt.Fprintln(out, "Backups may also be copied to these folders of this server, in which the job of each environment may write:")
		for _, c := range without(old.Copies, y.Copies) {
			fmt.Fprintf(out, "- %s\n", c)
		}
		for _, c := range y.Copies {
			fmt.Fprintf(out, "  %s\n", c)
		}
		fmt.Fprintln(out)
	}
	for _, k := range old.Keys {
		if !slices.Contains(y.Keys, k) {
			fmt.Fprintf(out, "- %s\n    this key goes: what it signed does not count any more\n", k)
		}
	}
	for _, k := range y.Keys {
		sign := " "
		if len(old.Keys) > 0 && !slices.Contains(old.Keys, k) {
			sign = "+"
		}
		fmt.Fprintf(out, "%s %s\n    the key of SHISO's orders: say yes only when your SHISO gave it to you\n", sign, k)
	}
	fmt.Fprintf(out, `
PostgreSQL runs here as the user %s.
This command installs %s/%s.service, which sets up what SHISO orders.
To take your yes back: sudo shiso-agent job remove server
With any other answer than yes nothing changes.
`, y.Postgres, unitDir, setupName)
}

// without are those of all that are not in left.
func without(all, left []string) []string {
	return slices.DeleteFunc(slices.Clone(all), func(a string) bool { return slices.Contains(left, a) })
}

// removeServer takes the yes back. It works without SHISO, with a list that nobody can read and with a helper that does
// not start. The yes goes first, before anything can hold the command up: from there on no order counts.
func (s server) removeServer(ctx context.Context, in io.Reader, out io.Writer) error {
	fmt.Fprint(out, `No order of SHISO's will count on this server any more, and SHISO's jobs here end, also those that run now:

`)
	for _, unit := range s.jobUnits() {
		fmt.Fprintf(out, "  %s\n", plain(unit))
	}
	fmt.Fprintf(out, `
Odoo keeps running. Releases and backups stay. The fetch jobs, their users and the code that they fetched are removed; other users and groups stay.
SHISO goes on watching this server.
Services that you wrote into %s yourself stay there: SHISO can still start, stop or restart them,
or read their logs, until you take those lines away.
`, helper.DefaultConfig)
	if err := confirmed(in, out); err != nil {
		return err
	}
	// The mark comes before the lock: a command that waits for its answer sees it also when this one never gets the lock.
	mark, noMark := s.openLock()
	if noMark == nil {
		_, noMark = mark.WriteString(".")
		mark.Close()
	}
	if err := s.dropYes(); err != nil {
		return err
	}
	// A setup that runs has the lock, whatever it does. Without the yes no other one takes it.
	s.systemctl(ctx, "stop", "--", setupName+".service")
	lock, err := s.lockServer()
	// A command that had the lock until now may have written the yes again.
	if err := s.dropYes(); err != nil {
		return err
	}
	if err := errors.Join(noMark, err); err != nil {
		return fmt.Errorf("the yes is taken back, and no order counts any more. The jobs are still there: %w", err)
	}
	defer lock.Close()
	if _, err := lock.WriteString("."); err != nil { // for a command that began while this one waited
		return err
	}
	return s.endJobs(ctx, out)
}

func (s server) dropYes() error {
	if err := os.RemoveAll(s.at(yesPath)); err != nil { // of a link it takes the link
		return fmt.Errorf("SHISO MAY STILL WORK ON THIS SERVER: %w. Take that file away yourself", err)
	}
	return nil
}

// jobUnits are the jobs that have a unit, and those that the helper would start.
func (s server) jobUnits() (units []string) {
	for _, j := range s.installed() {
		units = append(units, j.unit+".service")
	}
	text, _ := os.ReadFile(s.at(helper.DefaultConfig))
	conf, _ := helper.ParseConfig(string(text)) // none from a text that the helper would not start with
	for _, unit := range slices.Concat(conf.AllowUnits, conf.AllowLogUnits) {
		if helper.IsJobUnit(unit) {
			units = append(units, unit)
		}
	}
	slices.Sort(units)
	return slices.Compact(units)
}

// endJobs takes every job of SHISO's away. Nothing stops it: what cannot be cleaned up is named at the end.
func (s server) endJobs(ctx context.Context, out io.Writer) error {
	units, stayed := s.jobUnits(), []error(nil)
	if err := s.unlistAll(ctx, units); err != nil {
		stayed = append(stayed, err)
	}
	for _, unit := range units {
		_, err := s.systemctl(ctx, "stop", "--", unit)
		for n := 0; n < 5 && err != nil && strings.Contains(err.Error(), "canceled"); n++ { // by a start from before unlistAll
			_, err = s.systemctl(ctx, "stop", "--", unit)
		}
		if err != nil && !strings.Contains(err.Error(), "not loaded") {
			stayed = append(stayed, err)
		}
	}
	s.taking = true
	for _, j := range append(s.installed(), s.withoutUnit()...) {
		fmt.Fprintln(out)
		if err := s.endJob(ctx, j, out); err != nil {
			stayed = append(stayed, err)
		}
	}
	if _, err := s.systemctl(ctx, "daemon-reload"); err != nil {
		stayed = append(stayed, err)
	}
	reach, _ := filepath.Glob(s.at(listDir) + "/reach-*.json")
	for _, f := range reach {
		stayed = append(stayed, gone(os.Remove(f)))
	}
	stayed = slices.DeleteFunc(stayed, func(err error) bool { return err == nil })
	fmt.Fprintln(out, "\nNo order of SHISO's counts on this server any more.")
	if len(stayed) == 0 {
		return nil
	}
	fmt.Fprintln(out, "\nTHIS STAYED:")
	for _, err := range stayed {
		fmt.Fprintf(out, "  - %s\n", plain(err.Error()))
	}
	return errors.New("the yes is taken back, but not everything could be cleaned up: see above")
}

// withoutUnit are the deploy jobs of which only the list is there: a setup was cut off before it wrote the unit. A list
// that cannot be read was named when its unit went.
func (s server) withoutUnit() (jobs []installedJob) {
	files, _ := filepath.Glob(s.at(listDir) + "/deploy-*.json")
	for _, f := range files {
		l, unreadable := s.readList(strings.TrimSuffix(strings.TrimPrefix(filepath.Base(f), "deploy-"), ".json"))
		if _, err := os.Lstat(s.at(unitDir + "/" + l.unitName() + ".service")); err != nil && unreadable == nil {
			jobs = append(jobs, installedJob{unit: l.unitName()})
		}
	}
	return jobs
}

// unlistAll takes the jobs off the helper's lists in one step, which is never taken back: listUnit puts the old lists
// back when the helper does not start with the new ones. A helper whose lists cannot be changed is switched off.
func (s server) unlistAll(ctx context.Context, units []string) error {
	_, noHelper := os.Lstat(s.at(unitDir + "/" + helperUnit)) // then nothing starts a job, whatever the lists say
	conf := s.at(helper.DefaultConfig)
	before, err := os.ReadFile(conf)
	after := string(before)
	if err == nil {
		_, err = helper.ParseConfig(after)
	}
	for _, unit := range units {
		if err == nil {
			after, err = helper.EditUnits(after, unit, false)
		}
	}
	// The lines of the ticks name services of clients: they go from the lists, and are never stopped.
	ticks, unknown := s.tickLines()
	for _, l := range ticks {
		if err == nil {
			after, err = helper.EditList(after, l.List, l.Unit, false)
		}
	}
	if err == nil && after != string(before) {
		err = replaceFile(conf, after)
	}
	if unknown != nil {
		unknown = fmt.Errorf("which services SHISO was allowed to start, stop or read is not known (%w): look at allow_units and allow_log_units in %s", unknown, helper.DefaultConfig)
	}
	if err == nil && unknown == nil {
		unknown = gone(os.Remove(s.at(linesPath)))
	}
	if noHelper != nil {
		return unknown
	}
	if err != nil {
		_, off := s.systemctl(ctx, "disable", "--now", helperUnit)
		return errors.Join(unknown, fmt.Errorf("%s could not be changed (%w), so the helper is switched off. When the file is right: systemctl enable --now %s", helper.DefaultConfig, err, helperUnit), off)
	}
	if err := s.restartHelper(ctx); err != nil {
		return errors.Join(unknown, fmt.Errorf("the helper does not start (%w). It starts no job of SHISO's any more. See: journalctl -u %s", err, helperUnit))
	}
	return unknown
}

var deployLine = regexp.MustCompile(`^SHISO deploy to (\S+): environment ([1-9][0-9]{0,15})$`)

// endJob runs the command that removes this job. When that one fails, the unit goes all the same.
func (s server) endJob(ctx context.Context, j installedJob, out io.Writer) error {
	unit, answer := j.unit+".service", strings.NewReader("")
	kind, name, _ := strings.Cut(strings.TrimPrefix(j.unit, "shiso-job-"), "-")
	err := errors.New("this version of the agent does not know this kind of job")
	switch kind {
	case "deploy":
		if err := s.repaired(ctx, name, j); err != nil {
			return fmt.Errorf("%[1]s stays, with its list and its records: a change of the release was cut off and could not be put back (%[2]w). It takes no order. See: journalctl -u %[1]s. Put that right, then: systemctl start %[1]s. Then run this command again", unit, err)
		}
		err = s.removeDeploy(ctx, []string{"--name", name}, answer, out)
	case "setup":
		err = s.removeSetup(ctx)
	case "facts", "fetch", "place", "try": // the removal of its deploys may have taken it already
		var environment int64
		switch _, err = fmt.Sscanf(strings.TrimPrefix(strings.TrimPrefix(name, "pending-"), "copy-"), "e%d", &environment); {
		case err != nil:
		case kind == "facts":
			err = s.removeFacts(ctx, environment)
		case kind == "place":
			err = s.removePlace(ctx, environment)
		case kind == "try":
			err = s.removeTry(environment)
		default:
			err = s.removeFetch(ctx, environment)
		}
	case "backup":
		err = s.removeBackup(ctx, backupUnit{Name: name}, answer, out)
	case "restoretest":
		err = s.removeRestoreTest(ctx, restoreUnit{Name: name}, answer, out)
	case "transfer":
		err = s.removeTransfer(ctx, strings.TrimPrefix(name, "e"), answer, out)
	}
	if err == nil {
		return nil
	}
	s.systemctl(ctx, "disable", "--", unit) // fails for a unit that systemd never started by itself
	left := errors.Join(gone(os.Remove(s.at(filepath.Join(unitDir, unit)))), os.RemoveAll(s.at(RequestFolder(unit))))
	if left != nil {
		return fmt.Errorf("%s: %w", unit, errors.Join(err, left))
	}
	if _, err := os.Lstat(s.at(listPath(name))); kind == "deploy" && err == nil {
		return fmt.Errorf("%s is gone, but not what belongs to it: %w. %s allows nothing without it: take that file away", unit, err, listPath(name))
	}
	return fmt.Errorf("%s is gone, but not what belongs to it: %w", unit, err)
}

// repaired starts the deploy job once when a change of the release was cut off: it puts back what ran before, and
// without the yes it takes no order. What the unit says is enough for that question, also when its list is broken.
func (s server) repaired(ctx context.Context, name string, j installedJob) error {
	m := deployLine.FindStringSubmatch(j.description)
	if m == nil {
		return nil // removeDeploy looks at its list
	}
	l := List{Name: name, Service: "systemd:" + m[1]}
	fmt.Sscan(m[2], &l.Environment) // at most 16 digits
	unfinished := func() error { return errors.Join(s.free(ctx, l), s.finished(l)) }
	if unfinished() == nil {
		return nil
	}
	waiting, stop := context.WithTimeout(ctx, settleWait)
	defer stop()
	s.systemctl(waiting, "start", "--wait", "--", j.unit+".service") // whether it helped is asked of the files
	return unfinished()
}

func (s server) removeSetup(ctx context.Context) error {
	unit := setupName + ".service"
	return errors.Join(gone(os.Remove(s.at(filepath.Join(unitDir, unit)))), os.RemoveAll(s.at(RequestFolder(unit))), os.RemoveAll(s.at(setupDir)), s.unlist(ctx, unit))
}

func asRoot() error {
	if os.Geteuid() != 0 {
		return errors.New("run this as root")
	}
	syscall.Umask(0o022)
	return nil
}
