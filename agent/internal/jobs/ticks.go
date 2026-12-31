package jobs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// The two ticks of an environment, "Start and stop" and "Logs", are two lines of the helper's lists for its Odoo
// service. Which lines a setup wrote is kept beside the yes, so that only those are ever taken away again: a line that
// somebody wrote by hand stays.

const linesPath = "/etc/shiso-agent/lines.json"

type tickLine struct {
	Environment int64  `json:"environment"`
	Unit        string `json:"unit"`
	List        string `json:"list"` // the key in helper.toml
}

type tickRecord struct {
	Version int        `json:"version"`
	Lines   []tickLine `json:"lines"`
}

const (
	controlList = "allow_units"
	logList     = "allow_log_units"
)

func recordText(all []tickLine) string {
	if len(all) == 0 {
		all = []tickLine{}
	}
	b, _ := json.Marshal(tickRecord{Version: 1, Lines: all}) // strings and numbers always marshal
	return string(b) + "\n"
}

// tickLines are the lines that setups wrote.
func (s server) tickLines() ([]tickLine, error) {
	raw, err := s.readOwn(linesPath)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var r tickRecord
	if json.Unmarshal(raw, &r) != nil || r.Version != 1 || recordText(r.Lines) != string(raw) || !bytes.HasSuffix(raw, []byte("\n")) {
		return nil, fmt.Errorf("%s is not as this program writes it", linesPath)
	}
	return r.Lines, nil
}

// ticking is what one setup does about the ticks of one environment.
type ticking struct {
	environment   int64
	unit          string
	on            map[string]bool // by list
	was, now      []tickLine      // the record
	before, after []tickLine      // the lines that go and come, to say and to write
	byHand        []string        // lists that keep the service although its tick is off
}

// edit applies it to the text of helper.toml.
func (t ticking) edit(conf string) (string, error) {
	var err error
	for _, l := range t.before {
		if conf, err = helper.EditList(conf, l.List, l.Unit, false); err != nil {
			return "", err
		}
	}
	for _, l := range t.after {
		if conf, err = helper.EditList(conf, l.List, l.Unit, true); err != nil {
			return "", err
		}
	}
	return conf, nil
}

func (t ticking) changes() bool { return !slices.Equal(t.was, t.now) || len(t.before)+len(t.after) > 0 }

// plannedTicks compares what is asked with the lists. The ticks are the environment's: a line that was written for
// another service of it goes.
func (s server) plannedTicks(environment int64, o statement.Setup) (ticking, error) {
	t := ticking{environment: environment, unit: o.Unit, on: map[string]bool{controlList: o.Control, logList: o.Logs}}
	all, err := s.tickLines()
	if err != nil {
		return t, err
	}
	text, err := s.readOwn(helper.DefaultConfig)
	if err != nil {
		return t, err
	}
	conf, err := helper.ParseConfig(string(text))
	if err != nil {
		return t, fmt.Errorf("%s: %w", helper.DefaultConfig, err)
	}
	listed := map[string][]string{controlList: conf.AllowUnits, logList: conf.AllowLogUnits}
	t.was = all
	for _, l := range all {
		switch {
		case l.Environment != environment:
			t.now = append(t.now, l)
		case l.Unit != o.Unit || !t.on[l.List]:
			t.before = append(t.before, l)
		}
	}
	for _, list := range []string{controlList, logList} {
		mine := tickLine{environment, o.Unit, list}
		ours, there := slices.Contains(all, mine), slices.Contains(listed[list], o.Unit)
		switch {
		case t.on[list] && !there:
			t.after = append(t.after, mine)
			t.now = append(t.now, mine)
		case t.on[list] && ours:
			t.now = append(t.now, mine)
		case !t.on[list] && there && !ours:
			t.byHand = append(t.byHand, list)
		}
	}
	return t, nil
}

func (t ticking) print(out io.Writer) {
	said := func(on bool, yes, no string) string {
		if on {
			return yes
		}
		return no
	}
	fmt.Fprintf(out, "\nThe service %s, for environment %d:\n", t.unit, t.environment)
	byHand := func(list, otherwise, still string) string {
		return said(slices.Contains(t.byHand, list), still, otherwise)
	}
	fmt.Fprintf(out, "  Start and stop   %s\n", said(t.on[controlList], "SHISO may start, stop and restart it.",
		byHand(controlList, "SHISO may not start or stop it.", "SHISO still may start, stop and restart it: see below.")))
	fmt.Fprintf(out, "  Logs             %s\n", said(t.on[logList], "SHISO may read its log, which can hold names and email addresses of customers.",
		byHand(logList, "SHISO may not read its log.", "SHISO still may read its log: see below.")))
	if t.on[controlList] || t.on[logList] {
		fmt.Fprintln(out, "Whoever takes over the program shiso-agent on this server can do this without SHISO and without a code.")
	}
	for _, list := range t.byHand {
		fmt.Fprintf(out, "%s of %s names it in a line that was written by hand: that line stays.\n", list, helper.DefaultConfig)
	}
	for _, l := range t.before {
		fmt.Fprintf(out, "- %s: %s\n", l.List, l.Unit)
	}
	for _, l := range t.after {
		fmt.Fprintf(out, "+ %s: %s\n", l.List, l.Unit)
	}
}

// writeTicks writes them. The record holds old and new lines before the lists change, and only the new ones after:
// wherever this is cut off, no line of a setup is taken for one that somebody wrote by hand.
func (s server) writeTicks(ctx context.Context, t ticking) error {
	if !t.changes() {
		return nil
	}
	both := slices.Clone(t.was)
	for _, l := range t.now {
		if !slices.Contains(both, l) {
			both = append(both, l)
		}
	}
	if err := writeFile(s.at(linesPath), recordText(both), 0o644); err != nil {
		return err
	}
	if len(t.before)+len(t.after) > 0 {
		old, err := s.readOwn(helper.DefaultConfig)
		if err != nil {
			return err
		}
		after, err := t.edit(string(old))
		if err == nil {
			err = s.putConfig(ctx, string(old), after)
		}
		if err != nil {
			return errors.Join(err, writeFile(s.at(linesPath), recordText(t.was), 0o644))
		}
	}
	return writeFile(s.at(linesPath), recordText(t.now), 0o644)
}

var (
	backupOfEnvironment  = regexp.MustCompile(`^shiso-job-backup-e([1-9][0-9]*)-d[1-9][0-9]*$`)
	restoreOfEnvironment = regexp.MustCompile(`: environment ([1-9][0-9]*)$`)
)

// othersService is an error when something here says that the service belongs to another environment.
func (s server) othersService(environment int64, unit string) error {
	belongs := func(other string) error {
		return fmt.Errorf("%s belongs to environment %s here: take it away from that one first", unit, other)
	}
	mine := fmt.Sprint(environment)
	lists, err := s.lists()
	if err != nil {
		return err
	}
	for _, l := range lists {
		if l.Environment != environment && (l.systemd() == unit || slices.Contains(l.Also, unit)) {
			return belongs(fmt.Sprint(l.Environment))
		}
	}
	lines, err := s.tickLines()
	if err != nil {
		return err
	}
	for _, l := range lines {
		if l.Environment != environment && l.Unit == unit {
			return belongs(fmt.Sprint(l.Environment))
		}
	}
	for _, j := range s.installed() {
		name, backup := strings.CutPrefix(j.unit, "shiso-job-backup-")
		if backup && !backupOfEnvironment.MatchString(j.unit) && strings.Contains(j.description, " "+unit+":") {
			return withLines{fmt.Errorf("%s has the backup job %s, which was allowed by hand, and its name says no environment: take it away on the server (its backups stay), then set its backups up here. %s", unit, j.unit, seeLast),
				linesFor([]reached{{lines: "sudo shiso-agent job remove backup --name " + name}})}
		}
		m := backupOfEnvironment.FindStringSubmatch(j.unit)
		if m == nil && strings.HasPrefix(j.unit, "shiso-job-restoretest-") {
			m = restoreOfEnvironment.FindStringSubmatch(j.description)
		}
		if m != nil && m[1] != mine && strings.Contains(j.description, " "+unit+":") {
			return belongs(m[1])
		}
	}
	return nil
}

// anOdooService is an error for a service that is no Odoo, or that SHISO may not get a hand on: it runs with root's
// rights, or somebody other than root wrote what systemd reads for it. The database is asked, not only odoo.conf,
// which deployed code can write.
func (s server) anOdooService(ctx context.Context, unit string) error {
	p, who, err := s.serviceUnit(ctx, unit)
	if err != nil {
		return err
	}
	if err := errors.Join(s.equalToRoot(ctx, unit, p, who), s.unitIsRoots(ctx, unit, p, who)); err != nil {
		return err
	}
	running, err := s.running(p)
	if err != nil {
		return err
	}
	noOdoo := fmt.Errorf("%s is not an Odoo with a database here", unit)
	// The start line is the unit's, which only root writes; a process can call itself what it likes.
	if !slices.ContainsFunc(startLines(p), startsOdoo) {
		return noOdoo
	}
	odoos := s.odoosOf(ctx, p, running, who.name)
	i := slices.IndexFunc(odoos, func(o anOdoo) bool { return o.unknown == "" })
	if i < 0 {
		return noOdoo
	}
	set := odoos[i].odooSettings
	if !account.MatchString(set.Role) { // it goes into a question to PostgreSQL
		return noOdoo
	}
	asking, stop := context.WithTimeout(ctx, s.limit/2)
	defer stop()
	pg, err := s.databasesOf(asking, set, who)
	if err != nil {
		return err
	}
	for _, d := range pg.databases {
		if !d.owned || d.template || len(set.Databases) > 0 && !slices.Contains(set.Databases, d.name) {
			continue
		}
		if a, err := s.about(asking, pg.owner, set, d.name); err == nil && a.Odoo {
			return nil
		}
	}
	return noOdoo
}

// checkedTicks are the planned ones. Whose the service is counts for every tick that is on. The service itself is looked
// at only when a line is to come: to take one away it may be stopped or gone.
func (s server) checkedTicks(ctx context.Context, environment int64, o statement.Setup) (ticking, error) {
	t, err := s.plannedTicks(environment, o)
	if err != nil || !t.on[controlList] && !t.on[logList] {
		return t, err
	}
	err = s.othersService(environment, o.Unit)
	if len(t.after) > 0 {
		err = errors.Join(err, s.anOdooService(ctx, o.Unit))
	}
	return t, err
}

// ticksUnder are the ticks that stand under an order for another part. A command has none.
func (s server) ticksUnder(ctx context.Context, environment string) (ticking, error) {
	id, err := strconv.ParseInt(environment, 10, 64)
	if s.ticks == nil || err != nil {
		return ticking{}, err
	}
	return s.checkedTicks(ctx, id, *s.ticks)
}

// say prints them after the text of their part, when there is something to say.
func (t ticking) say(out io.Writer) {
	if t.changes() || t.on[controlList] || t.on[logList] {
		t.print(out)
	}
}

// allowService is the part "service": the two ticks alone. To take both away nothing is asked of the service, which
// may be gone.
func (s server) allowService(ctx context.Context, environment int64, o statement.Setup, out io.Writer) error {
	before := s.see(helper.DefaultConfig, linesPath)
	t, err := s.checkedTicks(ctx, environment, o)
	if err != nil {
		return err
	}
	// A list that the helper would not start with is refused here, before the question.
	text, err := s.readOwn(helper.DefaultConfig)
	if err != nil {
		return err
	}
	if _, err := t.edit(string(text)); err != nil {
		return err
	}
	if !t.changes() {
		fmt.Fprintln(out, "Everything is as this command would make it: nothing changes.")
		return nil
	}
	t.print(out)
	fmt.Fprintln(out, "\nRestarted: the helper of SHISO.")
	lock, err := s.agreed(before, strings.NewReader(""), out)
	if err != nil {
		return err
	}
	defer lock.Close()
	return s.writeTicks(ctx, t)
}
