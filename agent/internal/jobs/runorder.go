package jobs

// The run of one signed deploy order: it is taken once, judged completely, and its end is written down. Odoo is not
// stopped and nothing of it is changed. Every word that ends a run has a sentence in SHISO.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"slices"
	"strings"
	"time"
	"unicode"

	"github.com/shiso-dev/shiso/agent/internal/discover"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/release"
	"github.com/shiso-dev/shiso/agent/internal/releases"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// runStep is called before and after each record that a run writes: a test sees there what a power cut leaves.
var runStep = func() {}

const (
	runRefused    = "refused"
	updatePending = "/var/lib/shiso-agent-update/pending.json" // update.Layout.RootDir, while an update is under way
)

// runOrder holds the lock from before its first look to its end. name is that of the list.
func (s server) runOrder(out deploy.Output, name string, sent deploy.Order) int {
	l, e, lock, broken, why, code := s.repair(name) // again: another may have deployed while the request was taken
	if lock != nil {
		defer lock.Close()
	}
	if broken != "" {
		out.FailBecause(broken, why)
		return code
	}
	sum := sha256.Sum256([]byte(sent.Statement))
	hash := hex.EncodeToString(sum[:])
	last, ran, err := e.ReadRun()
	if err != nil {
		out.FailBecause("bad_state", said(err))
		return 1
	}
	// The same order again is answered from the record, before every refusal: so a result is heard after a power cut.
	if ran && last.Order == hash {
		out.Done(answerOf(last, sent))
		return 0
	}
	asking, stop := context.WithTimeout(context.Background(), beforeStopLimit)
	defer stop()
	order, word, err := s.counts(asking, l, e, sent, last.Number)
	if word != "" { // an order that does not count changes nothing
		out.Done(answerOf(deploy.Run{Outcome: runRefused, Reason: word}, sent))
		toJournal(err)
		return 0
	}
	run := deploy.Run{Version: 1, Order: hash, Operation: order.OperationID, Phase: deploy.RunAccepted, AcceptedAt: s.now().UTC().Format(time.RFC3339), Number: order.Number}
	write := func() bool {
		runStep()
		err := e.WriteRun(run)
		runStep()
		if err != nil { // the next start settles what stands there
			out.FailBecause(recordWord(err), said(err))
		}
		return err == nil
	}
	// The record of the last run is about to be replaced, and the state may never have got its number.
	if err := e.Remember(last.Number); err != nil {
		out.FailBecause(recordWord(err), said(err))
		return 1
	}
	// The record first: a power cut between the two leaves no used number without an answer.
	if !write() {
		return 1
	}
	runStep()
	err = e.Accept(order)
	runStep()
	if err != nil {
		run.Outcome, run.Reason = "failed", release.CodeOf(err)
	} else {
		run.Outcome = runRefused
		run.Reason, run.Database, err = s.lookBeforeStop(l, e, order)
		// The last look before Odoo would be stopped: from there on a cancel does not count.
		if run.Reason == wordNotBuilt && s.cancelAsked(l, run) {
			run.Outcome, run.Reason, err = "cancelled", "", errors.New("Cancelled before Odoo was stopped") //lint:ignore ST1005 a sentence for a person
		}
	}
	run.Phase = deploy.RunDone
	if !write() {
		return 1
	}
	out.Done(answerOf(run, sent))
	toJournal(err)
	return 0
}

// answerOf is what SHISO hears of a run. The release is the one that the order names, also of an order that does not
// count: only a name that could be one is repeated.
func answerOf(run deploy.Run, sent deploy.Order) deploy.Result {
	var named statement.Statement
	_ = json.Unmarshal([]byte(sent.Statement), &named)
	name := ""
	if d := named.Deploy; d != nil && statement.ValidName(d.Release.Name) {
		name = d.Release.Name
	}
	r := deploy.Result{"result": {run.Outcome}, "reason": {run.Reason}, "release": {name}}
	if run.Database != "" {
		r["database"] = []string{run.Database}
	}
	return r
}

// toJournal writes what a program said for the administrator. It goes after the answer: a line of its own between the
// lines of an answer would spoil it.
func toJournal(err error) {
	if err != nil {
		fmt.Fprintln(os.Stderr, "deploy:", plain(said(err)))
	}
}

// counts is whether the order is one for this server as it is now. word says why not. recorded is the number in the
// record of the last run: after a cut, or a full disk, the state does not have it.
func (s server) counts(ctx context.Context, l List, e *deploy.Environment, sent deploy.Order, recorded int64) (order statement.Statement, word string, err error) {
	// A stopped, failed or restarting Odoo has no process to judge. A deploy that repairs an Odoo which does not start
	// needs a judgment of its own, and it belongs here.
	if state, _ := s.systemctl(ctx, "is-active", "--", l.systemd()); strings.TrimSpace(state) != "active" {
		unit := l.systemd()
		return order, "not_running", fmt.Errorf("%s is not running, or it restarts again and again: see why with journalctl -u %s, get it to run, then deploy again", unit, unit)
	}
	conf, err := s.readConf(l.Conf)
	if err == nil {
		err = discover.CheckOptions(conf)
	}
	if err != nil { // the record of the releases in use is then an old one
		return order, "bad_state", err
	}
	// The job that opens Odoo again is the agent's program: not while that is on probation. Root's own record says so.
	if _, err := os.Lstat(s.at(updatePending)); !errors.Is(err, fs.ErrNotExist) {
		return order, "agent_updating", errors.New("the agent is being updated: deploy again when that has ended")
	}
	// Before judge, which has a vaguer word for a drop-in that systemd has not read.
	if err := s.dropInAsNow(ctx, l); err != nil {
		return order, setUpAgain, err
	}
	const cannot = "cannot_judge"
	now := l
	shared, err := s.judge(ctx, &now)
	if err != nil {
		return order, cannot, err
	}
	agent, machine, err := s.identity()
	if err != nil {
		return order, cannot, err
	}
	facts, err := s.orderFacts(ctx, l, now, e.State)
	switch {
	case errors.Is(err, errNotAllowed):
		return order, "server_changed", err
	case err != nil:
		return order, cannot, err
	}
	facts.AgentID, facts.MachineID, facts.Separate = agent, machine, len(shared) == 0
	if !statement.NumberAhead(recorded, s.now()) {
		facts.LastNumber = max(facts.LastNumber, recorded)
	}
	verify := func() (statement.Statement, error) {
		return statement.Verify([]byte(sent.Statement), sent.Signature, facts, s.now())
	}
	order, err = verify()
	if errors.Is(err, statement.ErrCodeRequired) && !facts.Separate {
		facts.Separate = true
		if _, alone := verify(); !errors.Is(alone, statement.ErrCodeRequired) { // the code is asked because of the others
			return order, "shared", errors.New(strings.Join(texts(shared), "; "))
		}
	}
	if err == nil && e.State.Spent(order.Number) {
		err = statement.ErrOldNumber
	}
	if err != nil {
		return order, release.CodeOf(err), err
	}
	return order, "", nil
}

// beforeOdoo is every look at a taken order before Odoo would be stopped. database is the one that the word is about.
func (s server) beforeOdoo(ctx context.Context, l List, e *deploy.Environment, order statement.Statement) (word, database string, err error) {
	d := order.Deploy
	facts, err := s.setUpAsNow(ctx, l)
	if err == nil {
		err = s.dropInAsNow(ctx, l)
	}
	switch {
	case err != nil:
		return setUpAgain, "", err
	case len(d.Modules) > 0 || d.Direction != "deploy":
		return "not_supported", "", nil
	case !slices.Equal(d.Databases, slices.Sorted(slices.Values(l.Databases))):
		return "other_databases", "", nil
	}
	if word, database := s.pending(ctx, l); word != "" {
		return word, database, nil
	}
	if err := inTime(ctx, e.CheckLink); err != nil {
		return deploy.ErrLinkChanged.Code, "", err
	}
	var after []string
	if a := d.AddonsPath; a != nil {
		if _, err := within(s.limit, func() (bool, error) { return true, s.mayChangeConf(ctx, l) }); err != nil {
			return "conf_not_writable", "", err
		}
		e.Conf, after = l.Conf, a.After
	} else if err := s.variableSetsFolders(ctx, l); err != nil { // mayChangeConf looks at this for the others
		return "not_in_use", "", err
	}
	var missing deploy.MissingFolder
	switch err := inTime(ctx, func() error { return e.Ready(ctx, order) }); {
	case errors.As(err, &missing):
		return folderMissing, "", missing
	case errors.Is(err, releases.ErrBadRelease):
		return releases.ErrBadRelease.Code, "", err
	case errors.Is(err, deploy.ErrConfChanged):
		return deploy.ErrConfChanged.Code, "", err
	case err != nil:
		return "conf_not_writable", "", err
	}
	// What the start command says of the folders counts over odoo.conf.
	if i := slices.Index(facts.folders, "--addons-path"); i >= 0 {
		after = strings.Split(facts.folders[i+1], ",")
	}
	after, err = s.inForce(l, after)
	if err == nil {
		err = s.leadsToCurrent(l, after)
	}
	if err != nil {
		return "not_in_use", "", err
	}
	if err := inTime(ctx, func() error { return e.Holds(d.Release.Name, after) }); err != nil {
		return folderMissing, "", err
	}
	// Late, after the long read of the release: a timer can start a backup meanwhile.
	if word, err := s.busy(ctx, l); word != "" {
		return word, "", err
	}
	if word, database, err := s.backups(ctx, l, d.Backups); word != "" {
		return word, database, err
	}
	return wordNotBuilt, "", nil // nothing is switched yet
}

// setUpAsNow is an error when a unit that a deploy needs is not there, or is not the text of this version.
func (s server) setUpAsNow(ctx context.Context, l List) (factsJob, error) {
	facts, err := s.planFacts(ctx, l)
	if err != nil {
		return facts, err
	}
	who, err := s.account(ctx, l.User)
	if err != nil {
		return facts, err
	}
	trying, err := s.planTry(l, who, facts)
	if err != nil {
		return facts, err
	}
	confFolder, _ := s.confFolder(l) // without it a check says why
	var names []string
	for _, unit := range [][2]string{{l.unitName(), l.render(confFolder)}, {pendingName(l.Environment), facts.pending}, {tryName(l.Environment), trying}, {copyUnitName(l.Environment), facts.copying}} {
		names = append(names, unit[0]+".service")
		file := unitDir + "/" + unit[0] + ".service"
		if text, err := s.readOwn(file); err != nil || string(text) != unit[1] {
			return facts, errors.Join(fmt.Errorf("%s is not as this version of the agent writes it", file), err)
		}
	}
	// The files can be right while systemd still works with older text of them.
	if unread, err := s.unread(ctx, names...); err != nil || unread {
		return facts, errors.Join(fmt.Errorf("systemd has not read %s as it stands on the disk", strings.Join(names, ", ")), err)
	}
	return facts, nil
}

// inForce are the folders of Odoo's add-ons path: those given, else those of odoo.conf.
func (s server) inForce(l List, folders []string) ([]string, error) {
	if folders != nil {
		return folders, nil
	}
	conf, err := s.readConf(l.Conf)
	if err != nil {
		return nil, err
	}
	return strings.Split(discover.ParseOptions(conf)["addons_path"], ","), nil
}

// leadsToCurrent is an error when, with these folders in its add-ons path, Odoo would not run what "current" leads to:
// none lies below it, or one still leads into the releases by another way. Without folders odoo.conf says them.
func (s server) leadsToCurrent(l List, folders []string) error {
	folders, err := s.inForce(l, folders)
	if err != nil {
		return err
	}
	// A folder is named by its place and never by its value: a line indented below addons_path is part of it, and can be
	// anything of the file, a password too.
	current, found := l.folder()+"/current/", false
	for i, folder := range folders {
		folder = strings.TrimSpace(folder)
		switch {
		case folder == "":
		case !filepath.IsAbs(folder) || strings.ContainsFunc(folder, unicode.IsControl) || strings.ContainsAny(folder, "$~*?[") || strings.Contains(folder+"/", "/../"):
			return fmt.Errorf("only Odoo can say what add-ons folder %d is", i+1)
		case strings.HasPrefix(path.Clean(folder)+"/", current):
			found = true
		default:
			real, err := within(readLimit, func() (string, error) { return filepath.EvalSymlinks(s.at(folder)) })
			switch {
			case errors.Is(err, fs.ErrNotExist): // Odoo passes over it
				real = s.at(path.Clean(folder))
			case err != nil:
				return fmt.Errorf("add-ons folder %d cannot be looked at", i+1) // the error repeats the value
			}
			if inside(strings.TrimPrefix(real, s.root), l.releases()) {
				return fmt.Errorf("add-ons folder %d leads into one release, whatever runs", i+1)
			}
		}
	}
	if !found {
		return fmt.Errorf("no add-ons folder lies below %s", current)
	}
	return nil
}
