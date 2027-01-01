package jobs

import (
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// lookLimit ends the look at the rules: the task that waits for a check ends after 90 seconds.
const lookLimit = time.Minute

// judge is look with an end, and fills in the folder of the service's backup job. What it reads belongs in part to other
// users of this server, whose disk can hang. It works with a list of its own, because it can be left behind.
func (s server) judge(ctx context.Context, l *List) ([]reached, error) {
	type answer struct {
		list   List
		shared []reached
	}
	now := *l
	a, err := within(s.limit, func() (answer, error) {
		shared, err := s.look(ctx, &now)
		now.Backups = ""
		for _, j := range s.installed() {
			if strings.HasPrefix(j.description, Owner(now.systemd())) {
				now.Backups = j.folder
			}
		}
		return answer{now, shared}, err
	})
	if a.list.Version == 0 { // nothing came back
		return nil, fmt.Errorf("looking at the services of this server took too long (%s): one of them has settings that do not answer, for example on a disk of another server", s.limit)
	}
	*l = a.list
	return a.shared, err
}

func texts(shared []reached) (all []string) {
	for _, r := range shared {
		all = append(all, r.text)
	}
	return all
}

// pasteable is the rule for what somebody is told to paste: printable ASCII only.
func pasteable(line string) bool {
	return !strings.ContainsFunc(line, func(r rune) bool { return r < ' ' || r > '~' })
}

// linesFor are all lines that help against these, for the server. Every line that is printed to be pasted goes through it.
// Each is a command of SQL or of psql, or a comment.
func linesFor(shared []reached) string {
	var all []string
	for _, r := range shared {
		lines := strings.Split(strings.TrimRight(r.lines, "\n"), "\n")
		if r.lines != "" && !slices.ContainsFunc(lines, func(l string) bool { return !pasteable(l) }) {
			all = append(all, lines...)
		}
	}
	return strings.Join(all, "\n")
}

// errNotAllowed: there are no facts for an order, because the administrator said yes to another server.
var errNotAllowed = errors.New("the server is not as its administrator allowed it")

// orderFacts is what the server's own files say about its environment, for the check of an order: there are none when
// what judge found (now) is not what the administrator said yes to, or when he did not say yes for this server: then an
// order meets no key. It leaves out what is read where the order is used: the agent, the machine, and whether the
// service is separate. Each of those refuses while it is not filled in.
func (s server) orderFacts(ctx context.Context, l, now List, st deploy.State) (statement.Server, error) {
	// A backup that was set up since does not stop a deploy.
	changed := slices.DeleteFunc(s.changedSince(ctx, l, now), func(field string) bool { return field == "backup_folder" })
	if len(changed) > 0 {
		return statement.Server{}, fmt.Errorf("%w (%s): set up this environment again in SHISO", errNotAllowed, strings.Join(changed, ", "))
	}
	y, err := s.readYes()
	if err != nil {
		return statement.Server{}, fmt.Errorf("no order counts on this server: %w", err)
	}
	facts := statement.Server{Keys: strings.Join(y.Keys, ","), Takes: statement.KindDeploy, Environment: l.Environment, EnvironmentKind: l.Kind, Service: l.Service, Databases: l.Databases,
		AcceptsRules: l.AcceptsRules, LastNumber: max(st.Floor(s.now()), y.LowestNumber)}
	if c := st.Current; c != nil {
		facts.Current = &statement.Current{Name: c.Name, Packages: c.Packages, Enterprise: c.Enterprise}
	}
	return facts, nil
}

// RunDeploy is `job run deploy`: the body of a deploy unit.
func RunDeploy(args []string, out io.Writer) int { return here.runDeploy(args, out) }

// runDeploy repairs a change that was cut off before it looks at anything of the agent's, which could hold it up.
// Then it takes the request, also when it cannot answer: nothing waits for the next start. It can be asked for a check,
// or for the run of a signed order.
func (s server) runDeploy(args []string, w io.Writer) int {
	out := deploy.Output{W: w}
	fail := func(code string) int {
		out.Fail(code)
		return 1
	}
	l, _, err := deployArguments(args, false)
	if err != nil {
		return fail("bad_list")
	}
	unit := l.unitName()
	l, e, lock, broken, why, code := s.repair(l.Name)
	if lock != nil {
		lock.Close() // a check changes nothing and can take a minute, and so can the deletion of what the agent left
	}
	request, asked, refused := s.takeRequest(unit)
	if request.ID != "" {
		out.Start(request.ID)
	}
	switch {
	case broken != "":
		out.FailBecause(broken, why)
		return code
	case refused != nil:
		return fail("bad_request")
	case !asked:
		out.Done(nil)
	case request.Order != nil:
		return s.runOrder(out, l.Name, *request.Order)
	default:
		out.Done(s.check(context.Background(), l, e))
	}
	return 0
}

// repair takes the lock, reads the list and the state, and ends what a run that was cut off left. The lock is the
// caller's to close. broken says what is wrong, and why is more about it for the journal: Odoo's user can stand in the
// way of a repair, and then only the administrator can go on. code is the job's exit code then: tryAgain while a run is
// not ended and can be, or while Odoo is closed and the disk does not give what the job needs, so that a disk that
// somebody clears or mounts brings Odoo back without a command.
func (s server) repair(name string) (l List, e *deploy.Environment, lock *os.File, broken, why string, code int) {
	var known List // the list as first read: it names the service whose mark counts
	fail := func(word, more string, err error) (List, *deploy.Environment, *os.File, string, string, int) {
		code := 1
		if diskFault(err) && known.Service != "" && s.markedClosed(known) {
			code = tryAgain
		}
		return l, nil, lock, word, more, code
	}
	l, err := s.readList(name)
	if err != nil {
		return fail("bad_list", "", err)
	}
	known = l
	records, err := s.openOwn(l.stateFolder(), true)
	if err != nil {
		return fail("bad_state", "", err)
	}
	defer records.Close()
	if lock, err = deploy.Lock(records, s.patience); errors.Is(err, deploy.ErrLocked) {
		unended := s.runFinished(l)
		l, e, lock, broken, why, code = fail("locked", "", nil)
		if unended != nil && !errors.As(unended, new(unreadRun)) {
			code = tryAgain
		}
		return l, e, lock, broken, why, code
	} else if err != nil {
		return fail("bad_state", "", err)
	}
	// Whoever had the lock may have been the command, with another list.
	environment := l.Environment
	if l, err = s.readList(name); err != nil || l.Environment != environment {
		return fail("bad_list", "", err)
	}
	if e, err = s.openEnvironment(l); err != nil {
		return fail("bad_state", "", err)
	}
	// What the record of the last run says comes before anything else. A record that is not known is left to a person.
	run, ran, err := e.ReadRun()
	phases := []string{deploy.RunAccepted, deploy.RunClosed, deploy.RunOpened, deploy.RunGoingBack, deploy.RunDone}
	if diskFault(err) {
		return fail("bad_state", said(err), err)
	}
	if err != nil || ran && !slices.Contains(phases, run.Phase) {
		return fail("bad_state", "the record of the last deploy, "+deploy.RunFile+", needs a person", err)
	}
	if ran && run.Phase != deploy.RunAccepted && run.Phase != deploy.RunDone {
		if broken, why = s.settleRun(l, e, run); broken != "" {
			return l, nil, lock, broken, why, tryAgain
		}
		return l, e, lock, "", "", 0
	}
	if err := e.Restore(); err != nil {
		return fail("not_repaired", said(err), err)
	}
	if ran && run.Phase == deploy.RunAccepted {
		run.Phase, run.Outcome, run.Reason = deploy.RunDone, "failed", "interrupted"
		if err := e.WriteRun(run); err != nil { // the agent's update waits for this record: tried again
			l, e, lock, broken, why, code = fail(recordWord(err), said(err), err)
			return l, e, lock, broken, why, tryAgain
		}
	}
	// No run is left to end, and only a run's record says what may open a closed Odoo.
	if s.markedClosed(l) {
		return fail("not_repaired", "Odoo is closed and no record says why", nil)
	}
	// A record that is not written could let a release go that odoo.conf names by now.
	if err := s.saveInUse(l, e); err != nil {
		return fail(recordWord(err), said(err), err)
	}
	return l, e, lock, "", "", 0
}

// markedClosed says whether the mark of this service is there. Only a mark that is certainly not there counts as open.
func (s server) markedClosed(l List) bool {
	_, err := os.Lstat(s.at(helper.ClosedMark(l.Service)))
	return !errors.Is(err, fs.ErrNotExist)
}

// diskFault says whether a later try can get what failed: a folder or file that the disk does not give now. What is
// there and is damaged or not known is no such fault: it waits for a person.
func diskFault(err error) bool {
	return errors.As(err, new(syscall.Errno)) || errors.Is(err, errNoAnswer)
}

// said is an error as an administrator reads it, in one line and without the word that SHISO knows it by.
func said(err error) string { return short(strings.TrimPrefix(err.Error(), release.CodeOf(err)+": ")) }

func (s server) takeRequest(unit string) (deploy.Request, bool, error) {
	folder, err := s.openOwn(RequestFolder(unit), false)
	if err != nil {
		return deploy.Request{}, false, err
	}
	defer folder.Close()
	return deploy.TakeDeploy(folder)
}

// openOwn opens a folder on the way to which only root can write; with whole, in the folder too.
func (s server) openOwn(path string, whole bool) (*os.Root, error) {
	if err := s.parents(path); err != nil {
		return nil, err
	}
	if info, err := os.Lstat(s.at(path)); err != nil || !info.IsDir() || whole && !s.rootOnly(path) {
		refusal := fmt.Errorf("%s is not there, is a link, or somebody other than root can write there", path)
		if err != nil {
			refusal = fmt.Errorf("%w: %w", refusal, errors.Unwrap(err))
		}
		return nil, refusal
	}
	return os.OpenRoot(s.at(path))
}

func (s server) openEnvironment(l List) (*deploy.Environment, error) {
	state, err := s.readState(l)
	if err != nil {
		return nil, err
	}
	records, err := s.openOwn(l.stateFolder(), true)
	if err != nil {
		return nil, err
	}
	folder, err := s.openOwn(l.folder(), true)
	if err != nil {
		return nil, errors.Join(err, records.Close())
	}
	return &deploy.Environment{Folder: folder, Records: records, UID: s.uid, State: state, Server: s.at("/"), Place: l.folder(), Now: s.now}, nil
}

// check says what runs, what the administrator's list says that is not so any more, and whom the code of this
// environment can reach. It changes nothing.
func (s server) check(ctx context.Context, l List, e *deploy.Environment) deploy.Result {
	r := deploy.Result{"result": {"checked"}, "environment": {strconv.FormatInt(l.Environment, 10)}, "environment_kind": {l.Kind}, "service": {l.Service}, "release": {""}}
	if e.State.Current != nil {
		r["release"][0] = e.State.Current.Name
	}
	now, start := l, time.Now()
	shared, err := s.judge(ctx, &now)
	if err == nil {
		if wrong := e.CheckLink(); wrong != nil {
			err = fmt.Errorf("%s/current: %w. Find out who changed it before the next deploy", l.folder(), wrong)
		}
	}
	if err != nil {
		r["result"][0], r["reason"] = "refused", []string{plain(err.Error())}
		return r
	}
	if changed := s.changedSince(ctx, l, now); len(changed) > 0 {
		r["changed"] = changed
	}
	if l.Socket == now.Socket && l.Port == now.Port { // another database server than the one allowed is not asked
		if mb, ok := s.freeDisk(ctx, l); ok {
			r["free_mb"] = []string{strconv.FormatInt(mb, 10)}
		}
	}
	for _, other := range shared {
		r["shared"] = append(r["shared"], plain(other.what))
		text := plain(other.text)
		if other.lines != "" {
			text += " Its administrator finds the lines for this on the server, after a new look at the setup in SHISO: sudo shiso-agent job last"
		}
		r["shared_text"] = append(r["shared_text"], text)
	}
	s.addons(ctx, l, now, e, s.limit-time.Since(start), r)
	return r
}

// changedSince is changedTo and the group of the Odoo service, which is not in the list: the folder of the
// environment has it. A group that cannot be found is another one. An environment that was never set up has no folder.
func (s server) changedSince(ctx context.Context, l, now List) []string {
	fields := l.changedTo(now)
	_, _, has, unread := s.ownerOf(l.folder())
	if errors.Is(unread, fs.ErrNotExist) {
		return fields
	}
	if group, err := s.serviceGroup(ctx, l); err != nil || unread != nil || group != has {
		fields = append(fields, "group")
	}
	return fields
}

// changedTo names the fields of the list that the server itself answers, and answers differently now: the
// administrator said yes to something else.
func (l List) changedTo(now List) (fields []string) {
	for _, f := range []struct {
		name string
		same bool
	}{
		{"user", l.User == now.User}, {"odoo_conf", l.Conf == now.Conf}, {"databases", slices.Equal(l.Databases, now.Databases)},
		{"role", l.Role == now.Role}, {"database_server", l.Socket == now.Socket}, {"database_port", l.Port == now.Port}, {"backup_folder", l.Backups == now.Backups},
		{"python_path", l.PythonPath == now.PythonPath},
	} {
		if !f.same {
			fields = append(fields, f.name)
		}
	}
	return fields
}
