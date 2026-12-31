package jobs

// What a start of the deploy job does with a run that was cut off, phase by phase, and the way back.

import (
	"context"
	"errors"
	"io/fs"
	"os"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

func TestARunCutOffBeforeTheMarkEndsWithoutStoppingOdoo(t *testing.T) {
	c := closedWorld(t)
	c.record(aRun(deploy.RunClosed))
	code, said := c.boot()
	r := c.ended("went_back")
	if code != 0 || r.Reason != "interrupted" || r.EndedAt == "" || r.Site != "answers" || c.calledOdoo("stop") != 0 {
		t.Errorf("%d %q %+v, calls %q", code, said, r, c.calls)
	}
	c.isOpen("r1")
	c.isBack()
}

// Every cut between the mark and the opening ends with the old release open and nothing changed.
func TestARunCutOffWhileOdooIsClosedGoesBack(t *testing.T) {
	for name, plant := range map[string]func(c *closing){
		"the mark is there, Odoo stopped": func(c *closing) { c.record(aRun(deploy.RunClosed)); c.closedDown() },
		"the mark is there, Odoo still runs": func(c *closing) {
			c.record(aRun(deploy.RunClosed))
			c.mark()
		},
		"copies were being made": func(c *closing) { c.record(aRun(deploy.RunClosed)); c.closedDown(); c.withCopies() },
		"the change is written, the link still old": func(c *closing) {
			c.cut(deploy.RunClosed, true)
			c.closedDown()
			os.Remove(c.s.at(env41 + "/current"))
			os.Symlink("releases/r1", c.s.at(env41+"/current"))
		},
		"the link is new, odoo.conf still old": func(c *closing) {
			c.cut(deploy.RunClosed, true)
			c.closedDown()
			c.write(odooConf, c.conf)
		},
		"the link and odoo.conf are new": func(c *closing) { c.cut(deploy.RunClosed, true); c.closedDown() },
		"only the link changes":          func(c *closing) { c.cut(deploy.RunClosed, false); c.closedDown() },
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			plant(c)
			c.calls = nil
			code, said := c.boot()
			r := c.ended("went_back")
			if code != 0 || r.Reason != "interrupted" || r.Site != "answers" {
				t.Errorf("%d %q %+v", code, said, r)
			}
			c.isOpen("r1")
			c.isBack()
		})
	}
}

// Once "opened" is written the repair goes forward, from the removal of the mark.
func TestARunCutOffAfterItOpenedGoesForward(t *testing.T) {
	for name, c2 := range map[string]struct {
		plant   func(c *closing)
		running bool
	}{
		"the mark is still there":                      {plant: func(c *closing) { c.closedDown() }},
		"the mark is away, Odoo not started":           {plant: func(c *closing) { c.stopped() }},
		"Odoo answered before the change was finished": {plant: func(c *closing) {}, running: true},
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			c.cut(deploy.RunOpened, true)
			c2.plant(c)
			c.calls = nil
			code, said := c.boot()
			r := c.ended("succeeded")
			_, e := c.environment()
			if code != 0 || r.Site != "answers" || r.EndedAt == "" || e.State.Change != nil || e.State.Current.Name != "r2" || c.calledOdoo("stop") != 0 {
				t.Errorf("%d %q %+v %+v, calls %q", code, said, r, e.State, c.calls)
			}
			c.isOpen("r2")
			c.used(`{"version":1,"saved":[],"back":"r1"}` + "\n")
		})
	}
	t.Run("the change is finished, the run not ended", func(t *testing.T) {
		c := closedWorld(t)
		c.cut(deploy.RunOpened, false)
		_, e := c.environment()
		if err := e.Finish(); err != nil {
			t.Fatal(err)
		}
		c.withCopies()
		code, said := c.boot()
		c.ended("succeeded")
		c.isOpen("r2")
		// Nothing of this version can drop a copy: the file stays for the next start.
		if code != 0 || c.calledOdoo("stop") != 0 || c.read(copies41) == "" {
			t.Errorf("%d %q, calls %q", code, said, c.calls)
		}
	})
}

// A way back that was cut off begins again, and each step looks at what is there.
func TestAWayBackThatWasCutOffIsFinished(t *testing.T) {
	failed := func() deploy.Run {
		r := aRun(deploy.RunGoingBack)
		r.FailedStep, r.Reason = "checking", "time_limit"
		return r
	}
	for name, c2 := range map[string]struct {
		plant func(c *closing)
		stops bool // Odoo may be stopped again
	}{
		"something to put back, Odoo closed": {plant: func(c *closing) {
			c.cut(deploy.RunGoingBack, true)
			c.record(failed())
			c.closedDown()
		}},
		"something to put back, the site may be open": {plant: func(c *closing) {
			c.cut(deploy.RunGoingBack, true)
			c.record(failed())
		}, stops: true},
		"all put back, the mark there": {plant: func(c *closing) { c.record(failed()); c.closedDown() }},
		// On the way back the copies go only after the databases are back.
		"the databases are back and their copies gone": {plant: func(c *closing) {
			r := failed()
			r.UpdatingAt = r.ClosedAt
			c.record(r)
			c.closedDown()
		}},
		"all put back, Odoo open": {plant: func(c *closing) { c.record(failed()) }},
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			c2.plant(c)
			c.calls = nil
			markAtStop := true
			c.seen = func(call string) {
				if strings.HasPrefix(call, "systemctl stop") && strings.Contains(call, odoo) {
					markAtStop = markAtStop && c.marked()
				}
			}
			code, said := c.boot()
			r := c.ended("went_back")
			if code != 0 || r.Reason != "time_limit" || r.FailedStep != "checking" {
				t.Errorf("%d %q %+v", code, said, r)
			}
			if c2.stops && c.calledOdoo("stop") == 0 || !markAtStop {
				t.Errorf("the mark comes before the stop, and Odoo is stopped before anything moves: %q", c.calls)
			}
			if !c2.stops && name == "all put back, Odoo open" && c.calledOdoo("stop") != 0 {
				t.Errorf("Odoo was closed a second time: %q", c.calls)
			}
			c.isOpen("r1")
			c.isBack()
		})
	}
}

// Our units stop first: they have cgroups of their own and can still write. Then the files, then the mark, then Odoo.
func TestTheWayBackStopsOurUnitsFirstAndOpensLast(t *testing.T) {
	c := closedWorld(t)
	c.cut(deploy.RunClosed, true)
	c.closedDown()
	c.calls = nil
	stopped := map[string]bool{}
	starts := 0
	c.seen = func(call string) {
		for _, unit := range ourUnits {
			if strings.HasPrefix(call, "systemctl stop") && strings.Contains(call, unit) {
				stopped[unit] = true
				if c.runs() != "r2" || !c.marked() {
					t.Errorf("%s is stopped after something was put back", unit)
				}
			}
		}
		if strings.HasPrefix(call, "systemctl start") && strings.HasSuffix(call, odoo) {
			starts++
			r, _ := c.runRecord()
			if len(stopped) != len(ourUnits) || c.marked() || c.runs() != "r1" || c.read(odooConf) != c.conf || r.Phase != deploy.RunGoingBack {
				t.Errorf("at the start of Odoo: stopped %v, mark %v, current %q, phase %q", stopped, c.marked(), c.runs(), r.Phase)
			}
		}
	}
	c.boot()
	if starts != 1 {
		t.Errorf("Odoo was started %d times: %q", starts, c.calls)
	}
}

func TestAUnitOfOursThatDoesNotEndKeepsOdooClosed(t *testing.T) {
	for _, unit := range ourUnits {
		t.Run(unit, func(t *testing.T) {
			c := closedWorld(t)
			c.cut(deploy.RunClosed, true)
			c.closedDown()
			c.stays(unit)
			c.calls = nil
			code, said := c.boot()
			if c.runs() != "r2" || c.read(odooConf) == c.conf {
				t.Error("something was put back while the unit can still write")
			}
			c.staysClosed(code)
			if !strings.Contains(said, strings.TrimSuffix(unit, ".service")) {
				t.Errorf("nothing says what stands in the way: %q", said)
			}
			// The next start, when it has ended.
			c.stuck[unit] = false
			c.stop(unit)
			if code, said := c.boot(); code != 0 {
				t.Errorf("%d %q", code, said)
			}
			c.ended("went_back")
			c.isOpen("r1")
			c.isBack()
		})
	}
}

func TestAnOdooThatDoesNotStopHasNothingPutBack(t *testing.T) {
	for name, hold := range map[string]func(c *closing){
		"it stays active":         func(c *closing) { c.stuck[odoo] = true },
		"a process of it goes on": func(c *closing) { c.lingers = true },
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			c.cut(deploy.RunGoingBack, true)
			hold(c)
			code, said := c.boot()
			if c.calledOdoo("stop") == 0 || c.runs() != "r2" || c.read(odooConf) == c.conf {
				t.Errorf("%d %q: calls %q, current %q", code, said, c.calls, c.runs())
			}
			c.staysClosed(code)
		})
	}
}

// What somebody else changed after us is not overwritten: the job says so and stays closed.
func TestWhatSomebodyElseChangedKeepsOdooClosed(t *testing.T) {
	for name, change := range map[string]func(c *closing){
		"the link is a folder now": func(c *closing) {
			os.Remove(c.s.at(env41 + "/current"))
			c.write(env41+"/current/x", "")
		},
		"odoo.conf has other folders": func(c *closing) {
			c.write(odooConf, strings.Replace(c.read(odooConf), "addons_path = ", "addons_path = /srv/other,", 1))
		},
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			c.cut(deploy.RunClosed, true)
			c.closedDown()
			change(c)
			c.calls = nil
			code, said := c.boot()
			c.staysClosed(code)
			if !strings.Contains(said, "not_repaired") {
				t.Errorf("%q", said)
			}
		})
	}
}

// A database that was being updated is put back before anything opens. This version cannot, so it stays closed. On the
// way forward a missing copy means a database that nothing can put back.
func TestWithAnUpdatedDatabaseThatCannotBePutBackOdooStaysClosed(t *testing.T) {
	for name, c2 := range map[string]struct {
		phase  string
		copies bool
	}{"closed": {deploy.RunClosed, true}, "going back": {deploy.RunGoingBack, true}, "closed, and the copy is gone": {deploy.RunClosed, false}} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			c.cut(c2.phase, false)
			r, _ := c.runRecord()
			r.UpdatingAt = r.ClosedAt
			c.record(r)
			c.closedDown()
			if c2.copies {
				c.withCopies()
			}
			c.calls = nil
			code, _ := c.boot()
			c.staysClosed(code)
		})
	}
}

// A file of copies that cannot be read says nothing about which databases there are.
func TestAFileOfCopiesThatCannotBeReadKeepsOdooClosed(t *testing.T) {
	c := closedWorld(t)
	r := aRun(deploy.RunClosed)
	r.UpdatingAt = r.ClosedAt
	c.record(r)
	c.closedDown()
	c.write(copies41, "{")
	os.Chmod(c.s.at(copies41), 0o600)
	c.boot()
	if !c.marked() || c.calledOdoo("start") != 0 || c.read(copies41) != "{" {
		t.Errorf("calls %q", c.calls)
	}
}

// A record that cannot be written may stop the way forward, never the way to an open Odoo.
func TestAFullDiskNeverKeepsOdooClosed(t *testing.T) {
	for name, c2 := range map[string]struct {
		file, phase, ends string
	}{
		"run.json on the way back":   {"run.json", deploy.RunClosed, "went_back"},
		"state.json on the way back": {"state.json", deploy.RunClosed, "went_back"},
		"inuse.json on the way back": {"inuse.json", deploy.RunClosed, "went_back"},
		"run.json on the way on":     {"run.json", deploy.RunOpened, "succeeded"},
		"state.json on the way on":   {"state.json", deploy.RunOpened, "succeeded"},
		"inuse.json on the way on":   {"inuse.json", deploy.RunOpened, "succeeded"},
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			c.cut(c2.phase, true)
			// The record of the releases in use has to be written for the run to end.
			c.write(inUsePath41, `{"version":1,"saved":["r2"],"back":null}`+"\n")
			os.Chmod(c.s.at(inUsePath41), 0o600)
			c.closedDown()
			release := map[string]string{"went_back": "r1", "succeeded": "r2"}[c2.ends]
			blocked := c.s.at(stateFolder41 + "/" + c2.file + ".new")
			if err := os.Mkdir(blocked, 0o700); err != nil {
				t.Fatal(err)
			}
			c.calls = nil
			code, said := c.boot()
			c.isOpen(release)
			r, _ := c.runRecord()
			if r.Phase != deploy.RunDone && code != 75 {
				t.Errorf("exit code %d of a run that is not ended, want 75: %q", code, said)
			}
			// "back" is written before the change is finished, so without it the change waits.
			if _, e := c.environment(); c2.file == "inuse.json" && c2.ends == "succeeded" && e.State.Change == nil {
				t.Error("the change was finished without the record of the way back")
			}
			if err := os.Remove(blocked); err != nil {
				t.Fatal(err)
			}
			c.calls = nil
			if code, said := c.boot(); code != 0 || c.calledOdoo("stop") != 0 {
				t.Errorf("the next start: %d %q, calls %q", code, said, c.calls)
			}
			c.ended(c2.ends)
			c.isOpen(release)
		})
	}
}

// The old record of the releases in use stays, and the change waits until it can be read again.
func TestARecordOfReleasesInUseThatCannotBeReadHoldsOnlyTheEnd(t *testing.T) {
	c := closedWorld(t)
	c.cut(deploy.RunOpened, false)
	c.closedDown()
	c.write(inUsePath41, "{")
	os.Chmod(c.s.at(inUsePath41), 0o600)
	code, said := c.boot()
	c.isOpen("r2")
	_, e := c.environment()
	if r, _ := c.runRecord(); r.Phase == deploy.RunDone || e.State.Change == nil || c.read(inUsePath41) != "{" || code != 75 {
		t.Errorf("%d %q: %+v, change %+v, %q", code, said, r, e.State.Change, c.read(inUsePath41))
	}
	c.write(inUsePath41, `{"version":1,"saved":[],"back":null}`+"\n")
	if code, said := c.boot(); code != 0 {
		t.Errorf("%d %q", code, said)
	}
	c.ended("succeeded")
	c.used(`{"version":1,"saved":[],"back":"r1"}` + "\n")
}

// Between two runs it refuses before an order is taken, and nothing is stopped.
func TestAnUnreadableRecordOfReleasesInUseRefusesARunBeforeAnyStop(t *testing.T) {
	c := closedWorld(t)
	c.write(inUsePath41, "{")
	os.Chmod(c.s.at(inUsePath41), 0o600)
	o := c.order()
	same := c.asItWas()
	if said := c.deploying.runs(o); said != "job:bad_state" {
		t.Errorf("%q", said)
	}
	same()
}

// A record that changed or is not known: nothing is touched, Odoo stays as it is, and nothing tries again by itself.
func TestARecordThatIsNotKnownIsNotTouched(t *testing.T) {
	for name, damage := range map[string]func(c *closing){
		"run.json is rubbish":       func(c *closing) { c.write(run41, "{") },
		"run.json was changed":      func(c *closing) { c.write(run41, strings.Replace(c.read(run41), ":", ": ", 1)) },
		"a phase that is not known": func(c *closing) { c.record(aRun("waiting")) },
		"another version":           func(c *closing) { c.write(run41, strings.Replace(c.read(run41), `"version":1`, `"version":2`, 1)) },
		"state.json is rubbish":     func(c *closing) { c.write(state41, "{") },
	} {
		for _, closed := range []bool{true, false} {
			t.Run(name, func(t *testing.T) {
				c := closedWorld(t)
				c.cut(deploy.RunClosed, true)
				if closed {
					c.closedDown()
				}
				damage(c)
				c.calls = nil
				before := c.whole()
				code, said := c.boot()
				if code == 0 || code == 75 || c.whole() != before || c.calledOdoo("stop")+c.calledOdoo("start") != 0 {
					t.Errorf("%d %q, calls %q", code, said, c.calls)
				}
			})
		}
	}
}

// Somebody holds the lock at the start of the server: the job comes again in a minute.
func TestALockThatIsHeldWhileARunIsNotDoneEndsWith75(t *testing.T) {
	c := closedWorld(t)
	c.s.patience = 0
	c.record(aRun(deploy.RunClosed))
	c.closedDown()
	records, err := os.OpenRoot(c.s.at(stateFolder41))
	if err != nil {
		t.Fatal(err)
	}
	defer records.Close()
	held, err := deploy.Lock(records, 0)
	if err != nil {
		t.Fatal(err)
	}
	defer held.Close()
	c.calls = nil
	code, _ := c.boot()
	c.staysClosed(code)
}

// After an update the new site was opened and does not answer: a person decides, nothing is closed or dropped.
func TestAnUpdatedSiteThatDoesNotAnswerIsLeftForAPerson(t *testing.T) {
	c := closedWorld(t)
	c.needsPause()
	c.cut(deploy.RunOpened, false)
	r, _ := c.runRecord()
	r.UpdatingAt = r.ClosedAt
	c.record(r)
	c.withCopies()
	c.closedDown()
	c.silent["r2"] = true
	c.calls = nil
	code, said := c.boot()
	got := c.ended("needs_attention")
	_, e := c.environment()
	if code == 75 || got.Site != "silent" || c.calledOdoo("stop") != 0 || e.State.Change != nil || c.read(copies41) == "" {
		t.Errorf("%d %q %+v, calls %q", code, said, got, c.calls)
	}
	c.isOpen("r2")
	// And it stays so.
	c.calls = nil
	before := c.whole()
	c.boot()
	if c.calledOdoo("stop")+c.calledOdoo("start") != 0 || c.whole() != before {
		t.Errorf("a later start touched something: %q", c.calls)
	}
}

// Without an update, a new release that does not answer goes back.
func TestANewReleaseThatDoesNotAnswerGoesBack(t *testing.T) {
	c := closedWorld(t)
	c.needsPause()
	c.cut(deploy.RunOpened, true)
	c.closedDown()
	c.silent["r2"] = true
	c.calls = nil
	markAtStop := false
	c.seen = func(call string) {
		if strings.HasPrefix(call, "systemctl stop") && strings.Contains(call, odoo) {
			markAtStop = c.marked()
		}
	}
	code, said := c.boot()
	r := c.ended("went_back")
	if code != 0 || r.Site != "answers" || r.Reason == "" || !markAtStop {
		t.Errorf("%d %q %+v, mark at the stop %v, calls %q", code, said, r, markAtStop, c.calls)
	}
	c.isOpen("r1")
	c.isBack()
}

func TestAnOldReleaseThatDoesNotAnswerEitherIsSaidSo(t *testing.T) {
	c := closedWorld(t)
	c.needsPause()
	c.cut(deploy.RunClosed, true)
	c.closedDown()
	c.silent["r1"] = true
	c.calls = nil
	code, said := c.boot()
	r := c.ended("went_back_down")
	if code == 75 || r.Site != "silent" || c.marked() || !strings.Contains(said, "journalctl -u "+odoo) {
		t.Errorf("%d %q %+v", code, said, r)
	}
	c.isBack()
}

// The way back is cut at each program it starts, and before and after each record that it writes (runStep). Each cut ends, at the next start, with the old release open.
func TestACutAtAnyPointOfTheWayBackEndsTheSame(t *testing.T) {
	c := closedWorld(t)
	c.cut(deploy.RunClosed, true)
	c.closedDown()
	type left struct {
		files  map[string]string
		link   string
		marked bool
		active bool
	}
	snapshot := func() left {
		s := left{files: map[string]string{odooConf: c.read(odooConf)}, marked: c.marked(), active: c.active()}
		s.link, _ = os.Readlink(c.s.at(env41 + "/current"))
		entries, err := os.ReadDir(c.s.at(stateFolder41))
		if err != nil {
			t.Fatal(err)
		}
		for _, f := range entries {
			if f.Name() != "lock" && !f.IsDir() {
				s.files[stateFolder41+"/"+f.Name()] = c.read(stateFolder41 + "/" + f.Name())
			}
		}
		return s
	}
	cuts := []left{snapshot()}
	c.seen = func(string) { cuts = append(cuts, snapshot()) }
	runStep = func() { cuts = append(cuts, snapshot()) }
	t.Cleanup(func() { runStep = func() {} })
	c.boot()
	c.seen, runStep = nil, func() {}
	cuts = append(cuts, snapshot())
	if len(cuts) < 6 {
		t.Fatalf("the way back started %d programs", len(cuts)-2)
	}
	for i, s := range cuts {
		entries, _ := os.ReadDir(c.s.at(stateFolder41))
		for _, f := range entries {
			if _, was := s.files[stateFolder41+"/"+f.Name()]; !was && f.Name() != "lock" {
				os.Remove(c.s.at(stateFolder41 + "/" + f.Name()))
			}
		}
		for path, text := range s.files {
			c.write(path, text)
			os.Chmod(c.s.at(path), 0o600)
		}
		os.Chmod(c.s.at(odooConf), 0o644)
		os.Remove(c.s.at(env41 + "/current"))
		os.Symlink(s.link, c.s.at(env41+"/current"))
		os.Remove(c.s.at(closedMark))
		if s.marked {
			c.mark()
		}
		c.stopped()
		if s.active {
			c.running()
		}
		if code, said := c.boot(); code != 0 {
			t.Errorf("cut %d: %d %q", i, code, said)
		}
		if r, _ := c.runRecord(); r.Phase != deploy.RunDone || r.Outcome != "went_back" || c.marked() || !c.active() || c.runs() != "r1" || c.read(odooConf) != c.conf {
			t.Errorf("cut %d: %+v, closed %v, runs %v %q", i, r, c.marked(), c.active(), c.runs())
		}
	}
}

// The two steps of the way forward that close and open. Nothing calls them for an order yet.
type closer interface {
	closeOdoo(ctx context.Context, l List, e *deploy.Environment, run *deploy.Run) error
}

type opener interface {
	openOdoo(ctx context.Context, l List, e *deploy.Environment, run *deploy.Run) error
}

func (c *closing) closes() (deploy.Run, error) {
	c.t.Helper()
	s, ok := any(c.s).(closer)
	if !ok {
		c.t.Fatal("no step that closes: func (s server) closeOdoo(ctx context.Context, l List, e *deploy.Environment, run *deploy.Run) error")
	}
	l, e := c.environment()
	run := aRun(deploy.RunAccepted)
	c.record(run)
	ctx, cancel := context.WithTimeout(context.Background(), lookLimit)
	defer cancel()
	err := s.closeOdoo(ctx, l, e, &run)
	return run, err
}

func TestClosingWritesTheRecordThenTheMarkThenStops(t *testing.T) {
	c := closedWorld(t)
	stops := 0
	c.seen = func(call string) {
		if strings.HasPrefix(call, "systemctl stop") && strings.Contains(call, odoo) {
			stops++
			if r, _ := c.runRecord(); r.Phase != deploy.RunClosed || r.ClosedAt == "" || !c.marked() {
				t.Errorf("at the stop: %+v, mark %v", r, c.marked())
			}
		}
	}
	run, err := c.closes()
	if err != nil || stops != 1 || !c.marked() || c.active() || run.Phase != deploy.RunClosed {
		t.Errorf("%v, %d stops, run %+v", err, stops, run)
	}
}

func TestARecordThatCannotBeWrittenClosesNothing(t *testing.T) {
	c := closedWorld(t)
	s, ok := any(c.s).(closer)
	if !ok {
		c.closes() // says which step is missing
	}
	l, e := c.environment()
	run := aRun(deploy.RunAccepted)
	c.record(run)
	if err := os.Mkdir(c.s.at(run41)+".new", 0o700); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), lookLimit)
	defer cancel()
	if err := s.closeOdoo(ctx, l, e, &run); err == nil || c.marked() || c.calledOdoo("stop") != 0 {
		t.Errorf("%v, mark %v, calls %q", err, c.marked(), c.calls)
	}
}

func TestClosingAnOdooThatDoesNotStopIsAnError(t *testing.T) {
	for name, hold := range map[string]func(c *closing){
		"it stays active":         func(c *closing) { c.stuck[odoo] = true },
		"a process of it goes on": func(c *closing) { c.lingers = true },
	} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			hold(c)
			if _, err := c.closes(); err == nil {
				t.Error("no error")
			}
		})
	}
}

func TestOpeningWritesTheRecordThenRemovesTheMarkThenStarts(t *testing.T) {
	for name, blocked := range map[string]bool{"written": false, "not written": true} {
		t.Run(name, func(t *testing.T) {
			c := closedWorld(t)
			s, ok := any(c.s).(opener)
			if !ok {
				t.Fatal("no step that opens: func (s server) openOdoo(ctx context.Context, l List, e *deploy.Environment, run *deploy.Run) error")
			}
			c.cut(deploy.RunClosed, false)
			c.closedDown()
			run, _ := c.runRecord()
			c.calls = nil
			c.seen = func(call string) {
				if strings.HasPrefix(call, "systemctl start") && strings.HasSuffix(call, odoo) {
					if r, _ := c.runRecord(); r.Phase != deploy.RunOpened || r.OpenedAt == "" || c.marked() {
						t.Errorf("at the start: %+v, mark %v", r, c.marked())
					}
				}
			}
			if blocked {
				os.Mkdir(c.s.at(run41)+".new", 0o700)
			}
			l, e := c.environment()
			ctx, cancel := context.WithTimeout(context.Background(), lookLimit)
			defer cancel()
			err := s.openOdoo(ctx, l, e, &run)
			switch {
			case blocked && (err == nil || !c.marked() || c.calledOdoo("start") != 0):
				t.Errorf("%v, mark %v, calls %q", err, c.marked(), c.calls)
			case !blocked && (err != nil || c.marked() || !c.active()):
				t.Errorf("%v, mark %v, runs %v", err, c.marked(), c.active())
			}
		})
	}
}

// systemd gives the job no end that fits each step, so every program of root's gets one from the job.
func TestEveryProgramOfARepairHasAnEnd(t *testing.T) {
	c := closedWorld(t)
	c.cut(deploy.RunClosed, true)
	c.closedDown()
	c.calls, c.noLimit = nil, nil
	c.boot()
	if len(c.calls) == 0 || len(c.noLimit) > 0 {
		t.Errorf("%d programs, without an end: %q", len(c.calls), c.noLimit)
	}
}

func TestEveryProgramOfARunHasAnEnd(t *testing.T) {
	c := closedWorld(t)
	o := c.order()
	c.calls, c.noLimit = nil, nil
	c.deploying.runs(o)
	if len(c.calls) == 0 || len(c.noLimit) > 0 {
		t.Errorf("%d programs, without an end: %q", len(c.calls), slices.Compact(c.noLimit))
	}
}

// Orders still end before anything is stopped.
func TestNoOrderStopsOdooYet(t *testing.T) {
	c := closedWorld(t)
	o := c.order()
	c.calls = nil
	if said := c.deploying.runs(o); said != "refused:"+notBuilt {
		t.Errorf("%q", said)
	}
	if c.calledOdoo("stop") != 0 || c.marked() {
		t.Errorf("Odoo was closed: %q", c.calls)
	}
	if _, err := os.Lstat(c.s.at(copies41)); !errors.Is(err, fs.ErrNotExist) {
		t.Error("a file of copies was written")
	}
}

// The setup waits for the unit that puts a change back. That unit ends with 75 until it can, so the wait has an end.
func TestPuttingBackALostUnitDoesNotWaitForever(t *testing.T) {
	c := closedWorld(t)
	c.cut(deploy.RunClosed, false)
	c.closedDown()
	if err := os.Remove(c.s.at(unit41)); err != nil {
		t.Fatal(err)
	}
	c.calls, c.noLimit = nil, nil
	c.allow("yes", changed())
	started := slices.ContainsFunc(c.calls, func(call string) bool {
		return strings.HasPrefix(call, "systemctl start") && strings.Contains(call, deployUnit41)
	})
	endless := slices.ContainsFunc(c.noLimit, func(call string) bool { return strings.Contains(call, "--wait") })
	if !started || endless {
		t.Errorf("started %v, without an end: %q", started, c.noLimit)
	}
}
