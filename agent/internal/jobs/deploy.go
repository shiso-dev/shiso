package jobs

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"text/template"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/place"
)

// deployCommand is `job remove deploy` on a real server. Deploys are allowed from SHISO, through the setup job.
func deployCommand(ctx context.Context, args []string, in io.Reader, out io.Writer) error {
	l, _, err := deployArguments(args, false)
	if err != nil {
		return errors.New(plain(err.Error()))
	}
	if _, err := ready(ctx, l.unitName()); err != nil {
		return err
	}
	if err := here.removeDeploy(ctx, args, in, out); err != nil {
		return errors.New(plain(err.Error()))
	}
	return nil
}

type several []string

func (s *several) String() string     { return "" }
func (s *several) Set(v string) error { *s = append(*s, v); return nil }

// deployArguments reads the command line into a list that has passed its checks. The arguments are what SHISO's
// page shows, so they are taken for hostile; SHISO itself is never asked.
func deployArguments(args []string, allow bool) (l List, container string, err error) {
	l = List{Version: 1, Also: []string{}, Submodules: []string{}, HostKeys: []string{}}
	var environment, unit string
	f := flag.NewFlagSet("job", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.StringVar(&l.Name, "name", "", "")
	if allow {
		f.StringVar(&environment, "environment", "", "")
		f.StringVar(&l.Kind, "kind", "", "")
		f.StringVar(&unit, "unit", "", "")
		f.StringVar(&container, "container", "", "")
		f.StringVar(&l.Repository, "repository", "", "")
		f.BoolVar(&l.AcceptsRules, "accept-rules", false, "")
		f.Var((*several)(&l.Submodules), "submodule", "")
		f.Var((*several)(&l.HostKeys), "host-key", "")
		f.Var((*several)(&l.Also), "also", "")
	}
	if err := f.Parse(args); err != nil || f.NArg() > 0 {
		return l, "", errors.New(usage)
	}
	if !allow {
		if !jobName.MatchString(l.Name) {
			return l, "", fmt.Errorf("--name %q: up to 40 small letters, digits and hyphens", l.Name)
		}
		return l, "", nil
	}
	if !environmentID.MatchString(environment) {
		return l, "", fmt.Errorf("--environment %q is not the number of an environment in SHISO", environment)
	}
	l.Environment, _ = strconv.ParseInt(environment, 10, 64) // at most 16 digits
	if container != "" {
		if unit != "" || !helper.ValidContainerName(container) {
			return l, "", fmt.Errorf("--container %q: the name of one container, without --unit", container)
		}
		unit = "container.service" // the other checks are the same
	}
	l.Service = "systemd:" + unit
	for _, list := range []*[]string{&l.Also, &l.Submodules, &l.HostKeys} {
		slices.Sort(*list)
		*list = slices.Compact(*list)
	}
	return l, container, l.checkArguments()
}

// allowDeploy lets this server take the deploys of one environment. It refuses before it asks, and it asks
// before it changes anything.
func (s server) allowDeploy(ctx context.Context, args []string, agent string, in io.Reader, out io.Writer) error {
	l, container, err := deployArguments(args, true)
	if err != nil {
		return err
	}
	if container != "" {
		return s.judgeContainer(ctx, container, l.AcceptsRules)
	}
	before := s.see(listPath(l.Name))
	if err := s.needsYes(); err != nil {
		return err
	}
	old, err := s.beside(l)
	if err != nil {
		return err
	}
	if old != nil && s.unitLost(*old) {
		return s.putBack(ctx, *old, before, in, out)
	}
	services := []List{l}
	if old != nil {
		services = append(services, *old) // it may name another service
	}
	if err := s.free(ctx, services...); err != nil {
		return err
	}
	if old != nil { // said before the person is asked anything
		if err := s.finished(*old); err != nil {
			return err
		}
	}
	shared, err := s.judge(ctx, &l)
	if err != nil {
		return err
	}
	if l.AcceptsRules {
		switch {
		case l.Kind == "production":
			return errors.New("--accept-rules: production always needs a person")
		case strings.HasPrefix(l.systemd(), "shiso-copy-"):
			return errors.New("--accept-rules: a staging copy (shiso-copy-) holds real data, so it always needs a person")
		case len(shared) > 0:
			return withLines{fmt.Errorf("--accept-rules: the code of this environment can reach another one, so it always needs a person: %s", strings.Join(texts(shared), "; ")), linesFor(shared)}
		}
	}
	if err := l.check(); err != nil {
		return err
	}
	w, err := s.plan(ctx, l, old, agent)
	if err != nil {
		return err
	}
	w.print(out, old, shared)
	if s, ok := out.(*screen); ok { // SHISO tells people of a project this number, and no name
		others := map[string]bool{}
		for _, who := range shared {
			others[who.what] = true // all that nobody can name is one
		}
		s.others = strconv.Itoa(len(others))
	}
	sayUnseen(out, w.unseen)
	ticks, err := s.ticksUnder(ctx, fmt.Sprint(l.Environment))
	if err != nil {
		return err
	}
	ticks.say(out)
	if len(w.changed) == 0 && !w.unread && !ticks.changes() {
		fmt.Fprintln(out, "\nEverything is as this command would make it: nothing changes.")
		return nil
	}
	whole, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer whole.Close()
	lock, err := s.lock(l)
	if err != nil {
		return err
	}
	defer lock.Close()
	// The question may have waited for hours, and a deploy may have run since: look at the files again.
	if err := errors.Join(s.free(ctx, services...), s.onlyOdoo(l)); err != nil {
		return err
	}
	if w, err = s.plan(ctx, l, old, agent); err != nil {
		return err
	}
	if err := s.make(ctx, w, out); err != nil {
		return err
	}
	return s.writeTicks(ctx, ticks)
}

// beside compares the list with those that are there: one environment has one service and one name here.
func (s server) beside(l List) (old *List, err error) {
	lists, err := s.lists()
	if err != nil {
		return nil, err
	}
	for _, other := range lists {
		same := other.Name == l.Name
		switch {
		case same && other.Environment != l.Environment:
			return nil, fmt.Errorf("--name %s belongs to environment %d here: take another name, or remove that one first", l.Name, other.Environment)
		case !same && other.Environment == l.Environment:
			return nil, fmt.Errorf("--environment %d is allowed here already, as %s", l.Environment, other.unitName())
		case !same && (other.Service == l.Service || slices.Contains(other.Also, l.systemd())):
			return nil, fmt.Errorf("--unit %s belongs to environment %d here, as %s", l.systemd(), other.Environment, other.unitName())
		case same:
			old = &other
		}
	}
	return old, nil
}

// lock keeps the jobs of this environment out while the command writes. It is taken after the yes: a question can wait
// for hours. It is an error while a change of the release is unfinished: the job that puts it back needs its list and
// its unit as they are.
func (s server) lock(l List) (*os.File, error) {
	lock, err := s.lockRecords(l)
	if err != nil {
		return nil, err
	}
	if err := s.finished(l); err != nil {
		return nil, errors.Join(err, lock.Close())
	}
	return lock, nil
}

func (s server) lockRecords(l List) (*os.File, error) {
	if err := s.ownFolder(l.stateFolder(), strconv.Itoa(s.uid), strconv.Itoa(s.gid), 0o700); err != nil {
		return nil, err
	}
	records, err := os.OpenRoot(s.at(l.stateFolder()))
	if err != nil {
		return nil, err
	}
	defer records.Close()
	return deploy.Lock(records, 0)
}

// unitLost: a change of the release was cut off, and the unit that would put it back is gone.
func (s server) unitLost(l List) bool {
	if _, err := os.Lstat(s.at(unitDir + "/" + l.unitName() + ".service")); !errors.Is(err, fs.ErrNotExist) {
		return false
	}
	_, open := os.Lstat(s.at(helper.ClosedMark(l.Service)))
	err := s.finished(l)
	// A record that cannot be read is for a person to look at: nothing is written for it.
	return open == nil || err != nil && !errors.As(err, new(unreadRun))
}

// unreadRun is the refusal for a record of the last run that cannot be read.
type unreadRun struct{ error }

// settleWait is how long a command waits for the job that ends a run.
const settleWait = 20 * time.Minute

// putBack writes that unit once more, as its list says, and starts it. Nothing else can be looked at before: the Odoo can
// still be closed.
func (s server) putBack(ctx context.Context, l List, before seen, in io.Reader, out io.Writer) error {
	unit := l.unitName() + ".service"
	fmt.Fprintf(out, `A change of the release of environment %d was cut off, and %s, which puts back what ran before, is gone.
This writes that unit as it was and starts it, and changes nothing else. Then look again.
`, l.Environment, unit)
	whole, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer whole.Close()
	confFolder, _ := s.confFolder(l)
	if err := replaceFile(s.at(unitDir+"/"+unit), l.render(confFolder)); err != nil {
		return err
	}
	if _, err := s.systemctl(ctx, "daemon-reload"); err != nil {
		return err
	}
	waiting, stop := context.WithTimeout(ctx, settleWait)
	_, started := s.systemctl(waiting, "start", "--wait", "--", unit)
	stop()
	if left := errors.Join(s.free(ctx, l), s.finished(l)); left != nil {
		return errors.Join(left, started)
	}
	return nil
}

func (s server) finished(l List) error {
	if _, err := os.Lstat(s.at(listPath(l.Name))); errors.Is(err, fs.ErrNotExist) {
		return nil // without a list the job repairs nothing: the command writes one, and keeps the state as it is
	}
	if err := s.runFinished(l); err != nil {
		return err
	}
	state, err := s.readState(l)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err == nil && state.Change != nil {
		err = fmt.Errorf("a change of the release of environment %d is not finished. Start %s.service, which puts back what ran before, and then run this command again", l.Environment, l.unitName())
	}
	return err
}

// runFinished is an error while the record of the last deploy is not done, or cannot be read.
func (s server) runFinished(l List) error {
	path := l.stateFolder() + "/" + deploy.RunFile
	raw, err := s.readOwn(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	var run deploy.Run
	if err == nil {
		run, err = deploy.ParseRun(raw)
	}
	switch {
	case err != nil:
		//lint:ignore ST1005 whole sentences, for a person at the terminal and in SHISO
		return unreadRun{fmt.Errorf("The record of the last deploy to environment %d cannot be read (%s). Do not deploy or set up here before a person has looked at the server.", l.Environment, path)}
	case run.Phase != deploy.RunDone:
		//lint:ignore ST1005 whole sentences, for a person at the terminal and in SHISO
		return fmt.Errorf("A deploy to environment %d is not finished. Start %s.service, which settles it, and then run this command again.", l.Environment, l.unitName())
	}
	return nil
}

// free: no run of a job is changing these services now, and none has to repair them first.
func (s server) free(ctx context.Context, services ...List) error {
	for _, l := range services {
		if err := s.idle(ctx, l.unitName()); err != nil {
			return err
		}
		mark := helper.ClosedMark(l.Service)
		if _, err := os.Lstat(s.at(mark)); !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("%s is closed (%s): a run of SHISO's is not finished. Start %s.service, which repairs it, and then run this command again", l.systemd(), mark, l.unitName())
		}
	}
	return nil
}

// onlyOdoo is an error while another service still has the drop-in for this environment. It stays after a
// `job remove`, because Odoo needs it, and also when the command names another service than before.
func (s server) onlyOdoo(l List) error {
	files, _ := filepath.Glob(s.at(unitDir) + "/*.d/shiso.conf")
	for _, f := range files {
		path := strings.TrimPrefix(f, s.root)
		if path == dropInPath(l.systemd()) {
			continue
		}
		text, _, err := s.readSmall(path, 0)
		if err != nil {
			return err
		}
		if strings.Contains(string(text), l.folder()+"/") {
			other := strings.TrimSuffix(filepath.Base(filepath.Dir(path)), ".d")
			return fmt.Errorf("%s makes %s load the packages of environment %d. Take that file away, run systemctl daemon-reload, restart %s, and then run this command again", path, other, l.Environment, other)
		}
	}
	return nil
}

type file struct {
	path, text string
	mode       os.FileMode
}

type folder struct {
	path, uid, gid string
	mode           uint32
}

// work is everything one run of the command makes.
type work struct {
	list    List
	folders []folder
	files   []file
	changed []string // the paths that are not yet as they will be
	unread  bool     // systemd has not read the units since they changed
	fetch   fetchJob
	group   string // the number of the group of the Odoo service, which may read the code
	facts   factsJob
	unseen  []string // services of which the setup cannot say what an Odoo there keeps
}

// The folder of an environment is closed to everybody but root and the group of its Odoo service, and with it all
// that lies below: one client's code is not for another one's.
const codeMode = 0o750

// serviceGroup is the number of the group that the Odoo service runs in: Group= of its unit, else that of its user.
func (s server) serviceGroup(ctx context.Context, l List) (string, error) {
	units, err := s.units(ctx, l.systemd())
	if err != nil {
		return "", err
	}
	name := units[0].one("Group")
	if name == "" {
		who, err := s.account(ctx, l.User)
		return who.gid, err
	}
	line, err := s.run(ctx, 0, "getent", "group", "--", name)
	f := strings.Split(strings.TrimSpace(line), ":")
	if err != nil || len(f) != 4 {
		return "", fmt.Errorf("there is no group %q", name)
	}
	return f[2], nil
}

func dropInPath(unit string) string { return unitDir + "/" + unit + ".d/shiso.conf" }

// dropIn is what a job of SHISO's adds to an Odoo service: it does not start while it is closed, and it finds the
// packages of the release beside its code. Either line can be there without the other, and without both there is none.
func dropIn(unit, python string, closable bool) string {
	text := "# Made by \"shiso-agent job allow\".\n"
	if closable {
		text += "[Unit]\nConditionPathExists=!" + helper.ClosedMark("systemd:"+unit) + "\n"
	}
	if python != "" {
		text += "[Service]\nEnvironment=PYTHONPATH=" + python + "\n"
	}
	return text
}

// Below a release's code, a module lies at most three levels deep: OCA/server-tools/<module> is one of a submodule.
// Of the client's code the agent may list these folders and read the manifests, through the helper, and no more. The helper matches
// the real path, so the link that names the running release is of no use here.
func (l List) readable() []string {
	code := l.folder() + "/releases/*/code"
	return []string{code + "/__manifest__.py", code + "/*/__manifest__.py", code + "/*/*/__manifest__.py", code + "/*/*/*/__manifest__.py"}
}

func (s server) plan(ctx context.Context, l List, old *List, agent string) (work, error) {
	w := work{list: l}
	agentUser, err := s.account(ctx, agent)
	if err != nil {
		return w, err
	}
	unit := l.unitName() + ".service"
	root, group := strconv.Itoa(s.uid), strconv.Itoa(s.gid)
	if w.group, err = s.serviceGroup(ctx, l); err != nil {
		return w, err
	}
	w.folders = []folder{
		{envDir, root, group, 0o755}, {l.folder(), root, w.group, codeMode}, {l.stateFolder(), root, group, 0o700},
		{l.releases(), root, group, 0o755}, {helper.ClosedDir, root, group, 0o755}, {listDir, root, group, 0o755}, {filepath.Dir(dropInPath(l.systemd())), root, group, 0o755},
		{requestDir, root, group, 0o755}, {RequestFolder(unit), agentUser.uid, group, 0o750},
		{RequestFolder(place.Unit(l.Environment)), agentUser.uid, group, 0o750},
	}
	if err := s.idle(ctx, factsName(l.Environment)); err != nil {
		return w, err
	}
	w.facts, err = s.planFacts(ctx, l)
	if err != nil {
		return w, err
	}
	w.folders = append(w.folders, folder{RequestFolder(w.facts.unit), agentUser.uid, w.facts.gid, 0o750})
	for _, f := range w.folders {
		if err := s.parents(f.path); err != nil {
			return w, err
		}
		info, err := os.Lstat(s.at(f.path))
		if errors.Is(err, os.ErrNotExist) {
			w.changed = append(w.changed, f.path)
		} else if err != nil || !info.IsDir() || f.uid == root && !s.rootOnly(f.path) {
			return w, fmt.Errorf("%s is a link or a file, or somebody other than root can write there", f.path)
		} else if f.path == l.folder() { // an earlier setup left it open to every user of the server
			if _, _, gid, err := s.ownerOf(f.path); err != nil || gid != f.gid || info.Mode().Perm() != codeMode {
				w.changed = append(w.changed, f.path)
			}
		}
	}
	if err := errors.Join(s.idle(ctx, placeName(l.Environment)), s.idle(ctx, copyUnitName(l.Environment))); err != nil {
		return w, err
	}
	fetching, changed, err := s.planFetch(ctx, l, agent, agentUser)
	if err != nil {
		return w, err
	}
	w.fetch, w.changed = fetching, append(w.changed, changed...)
	state, err := s.state(l, old)
	if err != nil {
		return w, err
	}
	if err := s.noForeignRelease(l); err != nil {
		return w, err
	}
	who, err := s.account(ctx, l.User)
	if err != nil {
		return w, err
	}
	trying, err := s.planTry(l, who, w.facts)
	if err != nil {
		return w, err
	}
	tried := tryName(l.Environment) + ".service"     // only root's job starts it: it is not on the helper's lists
	asked := pendingName(l.Environment) + ".service" // the same
	copier := copyUnitName(l.Environment) + ".service"
	fingerprint, err := s.readOwn(l.stateFolder() + "/" + deploy.FingerprintFile)
	if err != nil || !deploy.IsFingerprintKey(fingerprint) {
		fingerprint = []byte(deploy.NewFingerprintKey())
	}
	conf, err := os.ReadFile(s.at(helper.DefaultConfig))
	if err != nil {
		return w, err
	}
	allowed, err := listed(string(conf), unit, true, l.readable())
	if err == nil {
		allowed, err = listed(allowed, w.facts.unit, true, nil)
	}
	if err == nil {
		allowed, err = listed(allowed, fetching.unit, true, nil)
	}
	placing := place.Unit(l.Environment)
	if err == nil {
		allowed, err = listed(allowed, placing, true, nil)
	}
	if err != nil {
		return w, err
	}
	confFolder, _ := s.confFolder(l) // without it a check says why
	placeHidden, unseen, err := s.placeConfs(ctx, l)
	if err != nil {
		return w, err
	}
	w.unseen = unseen
	// The state before the list: a list without its state would be a fault.
	w.files = []file{
		{l.stateFolder() + "/state.json", state, 0o600}, {l.stateFolder() + "/" + deploy.FingerprintFile, string(fingerprint), 0o600}, {listPath(l.Name), l.text(), 0o644},
		{dropInPath(l.systemd()), dropIn(l.systemd(), l.pythonPath(), true), 0o644}, {unitDir + "/" + unit, l.render(confFolder), 0o644},
		{unitDir + "/" + w.facts.unit, w.facts.text, 0o644}, {unitDir + "/" + fetching.unit, fetching.text, 0o644},
		{unitDir + "/" + placing, placeText(l.Environment, w.group, placeHidden...), 0o644},
		{unitDir + "/" + tried, trying, 0o644}, {unitDir + "/" + asked, w.facts.pending, 0o644}, {unitDir + "/" + copier, w.facts.copying, 0o644}, {helper.DefaultConfig, allowed, 0o644},
	}
	// Before the units, which are what can place a release.
	switch used, err := within(readLimit, func() (string, error) { return s.readInUse(l) }); {
	case errors.Is(err, errCannotFollow): // no release could ever be placed here
		return w, err
	case err == nil:
		w.files = slices.Insert(w.files, 1, file{l.stateFolder() + "/" + deploy.InUseFile, used, 0o600})
	}
	for _, f := range w.files {
		if text, err := os.ReadFile(s.at(f.path)); err != nil || string(text) != f.text {
			w.changed = append(w.changed, f.path)
		}
	}
	if text, _ := os.ReadFile(s.at(agentDropIn)); string(text) != agentDropInText {
		w.changed = append(w.changed, agentDropIn)
	}
	if _, err := os.Lstat(s.at(wanted(unit))); err != nil {
		w.changed = append(w.changed, wanted(unit))
	}
	w.unread, err = s.unread(ctx, unit, w.facts.unit, fetching.unit, placing, tried, asked, copier, l.systemd(), agentUnit)
	return w, err
}

// noForeignRelease: a link "current", and releases without a state, have to be of a deploy that this agent made, not of
// an earlier SHISO.
func (s server) noForeignRelease(l List) error {
	state, unknown := s.readState(l)
	none := errors.Is(unknown, os.ErrNotExist)
	link := l.folder() + "/current"
	switch _, err := os.Lstat(s.at(link)); {
	case errors.Is(err, os.ErrNotExist):
	case unknown != nil && !none:
		return unknown
	case none || state.Current == nil && state.Change == nil:
		return fmt.Errorf("%s is there, and no deploy of this agent made it. Take its folder out of addons_path in %s if it stands there, remove the link with sudo rm %s, and run this command again", link, l.Conf, link)
	}
	// Only allowing deploys writes the key of the marks, and a removal keeps it. A state comes also with a backup.
	if _, err := os.Lstat(s.at(l.stateFolder() + "/" + deploy.FingerprintFile)); !errors.Is(err, os.ErrNotExist) {
		return err
	}
	there, err := os.ReadDir(s.at(l.releases()))
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if len(there) > 0 {
		//lint:ignore ST1005 whole sentences, for a person at the terminal and in SHISO
		return fmt.Errorf("%s holds releases that no deploy of this agent made. Take its folders out of addons_path in %s if they stand there, restart %s, then move the folder away, and run this command again.", l.releases(), l.Conf, l.systemd())
	}
	return nil
}

// unread: systemd still works with older text of one of these units, because a run of the command was cut off.
func (s server) unread(ctx context.Context, units ...string) (bool, error) {
	text, err := s.systemctl(ctx, append([]string{"show", "--property=NeedDaemonReload", "--"}, units...)...)
	// Each unit has to say that it was read: an empty answer is none.
	return err == nil && strings.Count(text, "NeedDaemonReload=no") != len(units), err
}

func wanted(unit string) string { return unitDir + "/multi-user.target.wants/" + unit }

// lines are the list as the administrator reads it. A key of a list with several values comes once for each.
func (l List) lines() (all [][2]string) {
	add := func(what string, values ...string) {
		for _, v := range values {
			all = append(all, [2]string{what, v})
		}
	}
	rules := "no: a person approves each deploy"
	if l.AcceptsRules {
		rules = "YES: SHISO deploys here without a person when its rules say so"
	}
	add("environment", fmt.Sprintf("%d, %s", l.Environment, l.Kind))
	add("service", l.systemd())
	add("also", l.Also...)
	add("user", l.User)
	add("settings", l.Conf)
	add("databases", l.Databases...)
	add("PostgreSQL", fmt.Sprintf("%s, port %d, as role %s", l.Socket, l.Port, l.Role))
	if l.Backups != "" {
		add("backups in", l.Backups)
	}
	if l.PythonPath != "" {
		add("PYTHONPATH", l.PythonPath)
	}
	add("without a person", rules)
	add("code from", l.Repository)
	add("submodule", l.Submodules...)
	for _, k := range l.HostKeys {
		host, print, _ := hostKeyOf(k)
		add("key of "+host, print)
	}
	return all
}

// print is the whole list each time, with its changes marked: SHISO shows this one text and no history.
func (w work) print(out io.Writer, old *List, shared []reached) {
	line := func(sign string, l [2]string) { fmt.Fprintf(out, "%s%-16s %s\n", sign, l[0], l[1]) }
	now, was := w.list.lines(), w.list.lines()
	fmt.Fprintf(out, "SHISO may deploy to this Odoo, with orders signed with the key of the yes for this server, and nothing else:\n\n")
	if old != nil {
		was = old.lines()
	}
	for _, l := range was {
		if !slices.Contains(now, l) {
			line("- ", l)
		}
	}
	for _, l := range now {
		if slices.Contains(was, l) {
			line("  ", l)
		} else {
			line("+ ", l)
		}
	}
	if old == nil {
		fmt.Fprintf(out, `
Compare the keys of the Git hosts with those that the hosts publish.
This Odoo gets a drop-in, and is not restarted now:

%s
`, dropIn(w.list.systemd(), w.list.pythonPath(), true))
	}
	fmt.Fprintf(out, "\nRoot and the group number %s of %s can read the code that is deployed here, and no other user. Whatever else runs in that group, the Odoo of another environment too, can read it.\n", w.group, w.list.systemd())
	if len(shared) > 0 {
		fmt.Fprintln(out, "\nSHARED: code that is deployed here can reach more than this environment, so every deploy needs a person with the code:")
		for _, who := range shared {
			fmt.Fprintf(out, "  %s\n", plain(who.text))
			if lines := linesFor([]reached{who}); lines != "" {
				paste(out, "    "+strings.ReplaceAll(lines, "\n", "\n    "))
			}
		}
	}
	if len(w.changed) > 0 {
		fmt.Fprintf(out, "\nWritten by this command:\n  %s\n", strings.Join(w.changed, "\n  "))
	}
	if w.unread {
		fmt.Fprintln(out, "\nThe units changed since systemd read them: it reads them again.")
	}
	if len(w.changed) > 0 || w.unread {
		restarted := "the helper"
		if slices.Contains(w.changed, agentDropIn) {
			restarted += " and the agent"
		}
		fmt.Fprintf(out, "Restarted: %s of SHISO.\n", restarted)
	}
}

// make writes everything. A run that is cut off is finished by the next one, which compares every file again.
func (s server) make(ctx context.Context, w work, out io.Writer) error {
	unit := w.list.unitName() + ".service"
	for _, f := range w.folders {
		if err := s.ownFolder(f.path, f.uid, f.gid, f.mode); err != nil {
			return err
		}
	}
	if err := s.makeFetch(ctx, w.fetch); err != nil {
		return err
	}
	for _, f := range w.files {
		if f.path == helper.DefaultConfig || !slices.Contains(w.changed, f.path) {
			continue // startable writes it, and takes it back when the helper does not start with it
		}
		if err := writeFile(s.at(f.path), f.text, f.mode); err != nil {
			return err
		}
	}
	for _, job := range []string{w.facts.unit, w.fetch.unit} {
		if err := s.startable(ctx, job); err != nil {
			return err
		}
	}
	if err := s.startable(ctx, place.Unit(w.list.Environment)); err != nil {
		return err
	}
	if err := s.startable(ctx, unit, w.list.readable()...); err != nil {
		return err
	}
	if _, err := os.Lstat(s.at(wanted(unit))); err != nil {
		if _, err := s.systemctl(ctx, "enable", "--", unit); err != nil {
			return err
		}
	}
	fmt.Fprintf(out, "\nThis server now takes deploys for environment %d. %s uses its new setting from its next start on.\n", w.list.Environment, w.list.systemd())
	return nil
}

// removeDeploy takes the permission back. What Odoo needs for its next start stays, and is named.
func (s server) removeDeploy(ctx context.Context, args []string, in io.Reader, out io.Writer) error {
	l, _, err := deployArguments(args, false)
	if err != nil {
		return err
	}
	before := s.see(listPath(l.Name))
	if l, err = s.readList(l.Name); err != nil {
		return err
	}
	if err := s.jobsIdle(ctx, l); err != nil {
		return err
	}
	unit, python := l.unitName()+".service", s.pythonPathAfter(l)
	fmt.Fprintf(out, "%s: SHISO can no longer deploy to %s (environment %d). Its unit, its list and its line in the drop-in go,\nand with them the job that reads Odoo's facts, the fetch job, its user and the code that it fetched, the place job,\nthe job that checks a release and the job that copies databases.\n\n", unit, l.systemd(), l.Environment)
	if python == "" {
		fmt.Fprintf(out, `No release was deployed, so its PYTHONPATH line goes too. What your own files set for PYTHONPATH, if anything, counts again.
These stay: %s, and %s as it is.
`, l.folder(), l.Conf)
	} else {
		fmt.Fprintf(out, `These stay, because Odoo needs them for its next start:
  %s, with the code that runs now
  %s, the PYTHONPATH line
  %s, as it is
Before you take away the first, change addons_path in odoo.conf, take the drop-in away, run systemctl daemon-reload and
restart %s.
Until you take the drop-in away, a PYTHONPATH in your own files has no effect. After that it counts again.
`, l.folder(), dropInPath(l.systemd()), l.Conf, l.systemd())
		if l.PythonPath != "" {
			fmt.Fprintf(out, "Of yours the drop-in holds, behind the packages of the release: %s\n", l.PythonPath)
		}
	}
	if _, err := os.Lstat(s.at(reachPath(l.Environment))); err == nil {
		fmt.Fprintf(out, "Its exception for databases stays, for when it is allowed again. To take it away: %s\n", takeBack(l.Environment))
	}
	ticks, err := s.ticksUnder(ctx, fmt.Sprint(l.Environment))
	if err != nil {
		return err
	}
	ticks.say(out)
	if err := s.finished(l); err != nil {
		return err
	}
	whole, err := s.agreed(before, in, out)
	if err != nil {
		return err
	}
	defer whole.Close()
	lock, err := s.lock(l)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := s.jobsIdle(ctx, l); err != nil { // the question may have waited for hours
		return err
	}
	if s.pythonPathAfter(l) != python {
		return fmt.Errorf("a deploy to %s ended meanwhile: run this command again", l.systemd())
	}
	if s.typed() { // as removedByHand, under the lock that is held already
		if err := s.writeNumber(l, s.removalNumber()); err != nil {
			return err
		}
	}
	// Any of this may be gone already, when an earlier try was cut off.
	if _, err := os.Lstat(s.at(unitDir + "/" + unit)); err == nil {
		if _, err := s.systemctl(ctx, "disable", "--", unit); err != nil {
			return err
		}
	}
	var dropin error
	if closable := s.closedByOthers(l); python == "" && !closable {
		dropin = gone(os.Remove(s.at(dropInPath(l.systemd()))))
	} else {
		dropin = writeFile(s.at(dropInPath(l.systemd())), dropIn(l.systemd(), python, closable), 0o644)
	}
	if err := errors.Join(dropin,
		gone(os.Remove(s.at(unitDir+"/"+unit))), os.RemoveAll(s.at(RequestFolder(unit)))); err != nil {
		return err
	}
	if err := errors.Join(s.removeFacts(ctx, l.Environment), s.removeFetch(ctx, l.Environment), s.removePlace(ctx, l.Environment), s.removeTry(l.Environment), s.unlist(ctx, unit), s.writeTicks(ctx, ticks)); err != nil {
		return err
	}
	return os.Remove(s.at(listPath(l.Name))) // the last: until here the command can be run again
}

// jobsIdle: no job of this environment is running, and none has to repair the service first.
func (s server) jobsIdle(ctx context.Context, l List) error {
	return errors.Join(s.free(ctx, l), s.idle(ctx, factsName(l.Environment)), s.idle(ctx, pendingName(l.Environment)), s.idle(ctx, fetchName(l.Environment)), s.idle(ctx, placeName(l.Environment)), s.idle(ctx, tryName(l.Environment)), s.idle(ctx, copyUnitName(l.Environment)))
}

// pythonPathAfter is what the drop-in still sets without the job. Before the first release Odoo needs nothing of ours,
// and our line would hide a value that the administrator set after he allowed the job.
func (s server) pythonPathAfter(l List) string {
	if state, err := s.readState(l); err == nil && state.Current == nil {
		return ""
	}
	return l.pythonPath()
}

func gone(err error) error {
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}

// closedByOthers: the list of another kind of job names the same service, so the line that keeps it closed stays.
func (s server) closedByOthers(l List) bool {
	files, _ := filepath.Glob(s.at(listDir) + "/*.json")
	for _, f := range files {
		text, _ := os.ReadFile(f)
		name := filepath.Base(f) // a list of a deploy, or an exception for databases, keeps no Odoo closed
		if !strings.HasPrefix(name, "deploy-") && !strings.HasPrefix(name, "reach-") && strings.Contains(string(text), strconv.Quote(l.Service)) {
			return true
		}
	}
	return false
}

func (l List) render(confFolder string) string {
	var b strings.Builder
	unit := l.unitName()
	if err := deployTemplate.Execute(&b, map[string]any{"L": l, "Service": l.systemd(), "Folder": l.folder(), "State": l.stateFolder(), "Request": RequestFolder(unit), "ConfFolder": confFolder, "Closed": helper.ClosedDir, "Minutes": 45 + 15*len(l.Databases)}); err != nil {
		panic(err) // the template and the fields are both compiled in
	}
	return b.String()
}

// It is the one unit of a job that starts with the server: a run that a power cut ended is repaired by the next
// start. It has only After=, so nothing of its own ever stops or starts another unit.
// Its rights are those of the look at the rules: files that only Odoo's user can read and the request that the agent owns
// (CAP_DAC_OVERRIDE), the environment of a running process (CAP_SYS_PTRACE), and a question to PostgreSQL and to sudo
// as another user (CAP_SETUID and CAP_SETGID); and CAP_CHOWN, because the odoo.conf it writes keeps its owner. There is no
// User=root: it is root without that line, and with it systemd 255 takes CAP_SETUID away. It can write in four folders
// and in that of odoo.conf, whatever its rights are, and not in the releases, which another job places. Its network is
// this server's own, for the question whether Odoo answers. Its memory has a limit, because what it reads belongs in part to other
// users; what the kernel keeps of a release's files it takes back by itself.
// A job that cannot put a change back ends with 75 and is started again each minute, without a last time; so is one
// that crashed (2) or whose folder is not mounted yet (226). Its time grows with the databases.
var deployTemplate = template.Must(template.New("deploy").Parse(`# Made by SHISO. To change it, set up the environment again in SHISO.
[Unit]
Description=SHISO deploy to {{.Service}}: environment {{.L.Environment}}
After=postgresql.service docker.service
StartLimitIntervalSec=0

[Service]
Type=exec
ExecStart=/usr/local/bin/shiso-agent job run deploy --name {{.L.Name}}
RuntimeMaxSec={{.Minutes}}min
Restart=on-abnormal
RestartForceExitStatus=2 75 226
RestartSec=1min
TimeoutStopSec=60
MemoryMax=512M
MemorySwapMax=0
TasksMax=64
KillMode=control-group
UMask=0077

ProtectSystem=strict
ReadWritePaths={{.Folder}} {{.State}} {{.Request}} {{.Closed}}
{{with .ConfFolder}}ReadWritePaths=-{{.}}
{{end}}ReadOnlyPaths=-{{.Folder}}/releases
ProtectHome=read-only
InaccessiblePaths=-/run/docker.sock
PrivateTmp=yes
PrivateDevices=yes
IPAddressDeny=any
IPAddressAllow=localhost
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_DAC_OVERRIDE CAP_CHOWN CAP_SETUID CAP_SETGID CAP_SYS_PTRACE
AmbientCapabilities=
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
RestrictRealtime=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service

[Install]
WantedBy=multi-user.target
`))
