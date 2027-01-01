package jobs

// How a run closes and opens Odoo, and how a start of the job ends a run that was cut off while Odoo was closed. Each
// step can be done twice: it looks at what is there, not at what it remembers.

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/discover"
	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/try"
)

// tryAgain is the exit code with which systemd starts the job again a minute later.
const tryAgain = 75

const (
	unitStopLimit = 2 * time.Minute // for one unit of the job's own
	stopLimit     = 5 * time.Minute // for Odoo to stop
	startLimit    = 5 * time.Minute // for systemctl start
	answerLimit   = 5 * time.Minute // for Odoo to answer after it started
	answerPause   = 2 * time.Second
	steadyFor     = 30 * time.Second // an Odoo without a web server: the same main process this long
)

// wait is how the job lets time pass.
func (s server) wait(ctx context.Context, d time.Duration) error {
	if s.pause != nil {
		return s.pause(ctx, d)
	}
	select {
	case <-time.After(d):
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// writeStep replaces the record of the run.
func writeStep(e *deploy.Environment, run deploy.Run) error {
	runStep()
	err := e.WriteRun(run)
	runStep()
	return err
}

// mark makes or removes the file that keeps Odoo from starting, and makes that outlast a power cut.
func (s server) mark(l List, closed bool) error {
	path := s.at(helper.ClosedMark(l.Service))
	runStep()
	defer runStep()
	var err error
	if closed {
		err = os.WriteFile(path, nil, 0o644)
	} else {
		err = gone(os.Remove(path))
	}
	if err != nil {
		return err
	}
	folder, err := os.Open(filepath.Dir(path))
	if err != nil {
		return err
	}
	return errors.Join(folder.Sync(), folder.Close())
}

// shut makes the mark, stops Odoo and sees that nothing of it runs any more.
func (s server) shut(ctx context.Context, l List) error {
	ctx, stop := context.WithTimeout(ctx, stopLimit)
	defer stop()
	unit := l.systemd()
	before, err := s.units(ctx, unit) // where its processes are, which systemd forgets after the stop
	if err != nil {
		return err
	}
	if err := s.mark(l, true); err != nil {
		return err
	}
	_, stopped := s.systemctl(ctx, "stop", "--", unit)
	state, err := s.activeState(ctx, unit)
	if err != nil || state != "inactive" && state != "failed" {
		return errors.Join(fmt.Errorf("%s does not stop: see journalctl -u %s", unit, unit), err, stopped)
	}
	left, err := s.running(properties{"ControlGroup": before[0]["ControlGroup"]})
	if err != nil || len(left) > 0 {
		return errors.Join(fmt.Errorf("%s is stopped and %d of its processes still run", unit, len(left)), err)
	}
	return nil
}

// stopOurs ends the job's own units. They run as Odoo's user in groups of their own, and live on when the job is killed.
func (s server) stopOurs(l List) error {
	environment := strconv.FormatInt(l.Environment, 10)
	for _, name := range []string{tryName(l.Environment), "shiso-job-try-copy-e" + environment, "shiso-job-try-update-e" + environment, pendingName(l.Environment)} {
		unit := name + ".service"
		ctx, stop := context.WithTimeout(context.Background(), unitStopLimit)
		_, _ = s.systemctl(ctx, "stop", "--", unit) // a unit that is not there cannot be stopped: its state says the rest
		state, err := s.activeState(ctx, unit)
		stop()
		if err != nil || state != "inactive" && state != "failed" {
			return errors.Join(fmt.Errorf("%s does not end: nothing is put back while it can still write. See systemctl status %s", unit, unit), err)
		}
	}
	return nil
}

// reopen removes the mark, starts Odoo and says whether it answers. The error is that it is still closed.
func (s server) reopen(ctx context.Context, l List) (answered bool, err error) {
	if err := s.mark(l, false); err != nil {
		return false, err
	}
	starting, stop := context.WithTimeout(ctx, startLimit)
	// A start that fails is one that does not answer.
	_, _ = s.systemctl(starting, "start", "--", l.systemd())
	stop()
	return s.answers(ctx, l), nil
}

// answers waits until Odoo is up: systemd says little, so the process, its port and /web/health are looked at. This
// does not say that a database works.
func (s server) answers(ctx context.Context, l List) bool {
	ctx, stop := context.WithTimeout(ctx, answerLimit+time.Minute)
	defer stop()
	end := s.now().Add(answerLimit)
	var steady string
	var since time.Time
	for {
		up, main := s.answersNow(ctx, l)
		switch {
		case up && main == "":
			return true
		case !up:
			steady = ""
		case main != steady:
			steady, since = main, s.now()
		case s.now().Sub(since) >= steadyFor:
			return true
		}
		if !s.now().Before(end) || s.wait(ctx, answerPause) != nil {
			return false
		}
	}
}

// answersNow is one look. main is the main process of an Odoo without a web server, which has to stay the same.
func (s server) answersNow(ctx context.Context, l List) (up bool, main string) {
	units, err := s.units(ctx, l.systemd())
	if err != nil || units[0].one("ActiveState") != "active" {
		return false, ""
	}
	processes, err := s.running(units[0])
	pid := units[0].one("MainPID")
	at := slices.IndexFunc(processes, func(p process) bool { return p.pid == pid })
	if err != nil || at < 0 {
		return false, ""
	}
	conf, err := s.readConf(l.Conf)
	if err != nil {
		return false, ""
	}
	web := webServer(processes[at].argv, discover.ParseOptions(conf))
	if !web.enabled {
		return true, pid
	}
	pids := make([]string, len(processes))
	for i, p := range processes {
		pids[i] = p.pid
	}
	if mine, _ := try.Listening(s.at("/"), pids, web.port, web.serves); !mine {
		return false, ""
	}
	// Elsewhere than on this server itself the job reaches nothing, so the listening socket has to do.
	return web.local == "" || healthy(ctx, net.JoinHostPort(web.local, strconv.Itoa(web.port))), ""
}

type webSettings struct {
	enabled bool
	port    int
	local   string     // the address of the loopback device that reaches it; "": none does
	bound   netip.Addr // what it listens on; not valid: a name that only the system resolves
}

// serves says whether a socket on this address is one through which Odoo is reached.
func (w webSettings) serves(socket netip.Addr) bool {
	return !w.bound.IsValid() || w.bound.IsUnspecified() || socket.IsUnspecified() || socket.Unmap() == w.bound.Unmap()
}

// webServer is where Odoo takes requests: the command line first, then odoo.conf, then Odoo's defaults.
func webServer(argv []string, conf map[string]string) webSettings {
	first := func(values ...string) string {
		for _, v := range values {
			if v != "" && !strings.EqualFold(v, "false") {
				return v
			}
		}
		return ""
	}
	w := webSettings{enabled: !slices.Contains(argv, "--no-http") && !slices.Contains([]string{"false", "0"}, strings.ToLower(conf["http_enable"]))}
	w.port, _ = strconv.Atoi(first(option(argv, "-p", "--http-port"), conf["http_port"], conf["xmlrpc_port"], "8069"))
	address := first(option(argv, "", "--http-interface"), conf["http_interface"], conf["xmlrpc_interface"], "0.0.0.0")
	if address == "localhost" {
		address = "127.0.0.1"
	}
	ip, err := netip.ParseAddr(address)
	w.bound = ip
	switch {
	case err == nil && ip.IsUnspecified() && ip.Is4():
		w.local = "127.0.0.1"
	case err == nil && ip.IsUnspecified():
		w.local = "::1"
	case err == nil && ip.IsLoopback():
		w.local = address
	}
	return w
}

// healthy asks /web/health of the Odoo on this server, without a proxy and without following it elsewhere.
func healthy(ctx context.Context, address string) bool {
	client := &http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{DisableKeepAlives: true},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://"+address+"/web/health", nil)
	if err != nil {
		return false
	}
	response, err := client.Do(request)
	if err != nil {
		return false
	}
	response.Body.Close()
	return response.StatusCode == http.StatusOK
}

// closeOdoo writes that Odoo is closed, and then closes it.
func (s server) closeOdoo(ctx context.Context, l List, e *deploy.Environment, run *deploy.Run) error {
	run.Phase, run.ClosedAt = deploy.RunClosed, s.stamp()
	if err := writeStep(e, *run); err != nil {
		return err
	}
	return s.shut(ctx, l)
}

// openOdoo writes that Odoo is opened, and then opens it. It is an error when Odoo does not answer.
func (s server) openOdoo(ctx context.Context, l List, e *deploy.Environment, run *deploy.Run) error {
	run.Phase, run.OpenedAt = deploy.RunOpened, s.stamp()
	if err := writeStep(e, *run); err != nil {
		return err
	}
	answered, err := s.reopen(ctx, l)
	if err == nil && !answered {
		err = fmt.Errorf("%s does not answer: see journalctl -u %s", l.systemd(), l.systemd())
	}
	return err
}

func (s server) stamp() string { return s.now().UTC().Format(time.RFC3339) }

// settleRun ends a run that was cut off after Odoo was to be closed. broken says why it cannot end yet, and why is more
// for the journal: the run stays as it is, and the job comes again.
func (s server) settleRun(l List, e *deploy.Environment, run deploy.Run) (broken, why string) {
	if run.Phase == deploy.RunOpened {
		return s.goOn(l, e, run)
	}
	// A database that was being updated has to be put back before anything opens, which this version cannot. After
	// going back began, no file of copies means that they are back.
	if _, err := e.Records.Lstat(copiesFile); run.UpdatingAt != "" && (run.Phase == deploy.RunClosed || !errors.Is(err, fs.ErrNotExist)) {
		if err := errors.Join(s.stopOurs(l), s.shut(context.Background(), l)); err != nil {
			return "not_repaired", said(err)
		}
		return "not_repaired", "a database was being updated and cannot be put back by this version of the agent: Odoo stays closed"
	}
	return s.goBack(l, e, run)
}

// copiesFile names the databases that have a copy.
const copiesFile = "copies.json"

// goBack puts back what ran before and opens Odoo. A record that cannot be written never keeps Odoo closed: the run
// stays unfinished then, and the next start writes it.
func (s server) goBack(l List, e *deploy.Environment, run deploy.Run) (broken, why string) {
	// While run.json says "opened", only the change in the state says that there is something to go back from: it stays
	// until the way back is written down.
	restore := e.Restore
	var unwritten error
	if run.Phase != deploy.RunGoingBack {
		opened := run.Phase == deploy.RunOpened
		run.Phase = deploy.RunGoingBack
		if run.Reason == "" {
			run.Reason = "interrupted"
		}
		err := writeStep(e, run)
		toJournal(err)
		if opened && err != nil {
			restore, unwritten = e.PutBack, err
		}
	}
	if !e.Restored() { // only then is Odoo closed again
		if err := s.shut(context.Background(), l); err != nil {
			return "not_repaired", said(err)
		}
	}
	if err := s.stopOurs(l); err != nil {
		return "not_repaired", said(err)
	}
	unsaved := restore()
	if unsaved != nil && !e.Restored() {
		return "not_repaired", said(unsaved)
	}
	answered, err := s.reopen(context.Background(), l)
	if err != nil {
		return "not_repaired", said(err)
	}
	if unsaved = errors.Join(unsaved, unwritten); unsaved != nil {
		return recordWord(unsaved), said(unsaved)
	}
	run.Outcome, run.Site = "went_back", "answers"
	if !answered {
		run.Outcome, run.Site = "went_back_down", "silent"
		toJournal(fmt.Errorf("Went back, but %s does not answer: journalctl -u %s", l.systemd(), l.systemd())) //lint:ignore ST1005 a sentence for a person
	}
	return s.ended(l, e, run)
}

// goOn finishes a run of which "opened" is written. Without an update, a new release that does not answer goes back.
func (s server) goOn(l List, e *deploy.Environment, run deploy.Run) (broken, why string) {
	updated, unfinished := run.UpdatingAt != "", e.State.Change != nil
	back := func() (string, string) {
		run.FailedStep, run.Reason = "opening", "not_answering"
		return s.goBack(l, e, run)
	}
	// An earlier way back that could not be written down has moved the link already.
	if !updated && unfinished && e.LeadsBack() {
		return back()
	}
	if err := s.stopOurs(l); err != nil {
		return "not_repaired", said(err)
	}
	answered, err := s.reopen(context.Background(), l)
	if err != nil {
		return "not_repaired", said(err)
	}
	if !answered && !updated && unfinished {
		return back()
	}
	// A silent site after an update is written down before the change is finished: a person is asked then, also when a
	// cut comes before the end and the site answers at the next start.
	silent := updated && (!answered || run.Site == "silent")
	if silent {
		run.Site = "silent"
		if err := writeStep(e, run); err != nil {
			return recordWord(err), said(err)
		}
	}
	if unfinished {
		// The way back to the old release is written down before the change lets go of its name.
		if err := s.saveBack(l, e); err != nil {
			return recordWord(err), said(err)
		}
		if err := e.Finish(); err != nil {
			return recordWord(err), said(err)
		}
	}
	run.Outcome, run.Site = "succeeded", "answers"
	if silent { // what was written since the opening would be lost: a person chooses, and the copies stay
		run.Outcome = "needs_attention"
	}
	if !answered {
		run.Site = "silent"
		toJournal(fmt.Errorf("%s was opened with the new release and does not answer: journalctl -u %s", l.systemd(), l.systemd()))
	}
	return s.ended(l, e, run)
}

// ended writes the end of a run that was settled.
func (s server) ended(l List, e *deploy.Environment, run deploy.Run) (broken, why string) {
	if err := s.saveInUse(l, e); err != nil {
		return recordWord(err), said(err)
	}
	run.Phase, run.EndedAt = deploy.RunDone, s.stamp()
	if err := writeStep(e, run); err != nil {
		return recordWord(err), said(err)
	}
	return "", ""
}
