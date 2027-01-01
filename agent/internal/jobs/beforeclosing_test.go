package jobs

// What has to hold before Odoo is ever closed: the mark keeps it closed, a removal typed by root ends older orders,
// nothing of an earlier SHISO is taken over, and the agent is not changed under a run.

import (
	"io"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// Any later empty Condition line clears all conditions of a unit, ours too: then the mark keeps nothing closed.
func TestALaterDropInThatEmptiesTheConditionRefusesTheRun(t *testing.T) {
	const ours = dropIn17
	folder := "/etc/systemd/system/" + odoo + ".d/"
	for name, c := range map[string]struct {
		file, text, want string
	}{
		"a later file empties the condition":      {folder + "zz.conf", "[Unit]\nConditionPathExists=\n", "set_up_again"},
		"a later file empties another condition":  {folder + "zz.conf", "[Unit]\n ConditionFirstBoot = \n", "set_up_again"},
		"one of another folder":                   {"/run/systemd/system/" + odoo + ".d/zz.conf", "[Unit]\nConditionPathExists=\n", "set_up_again"},
		"a later file adds a condition":           {folder + "zz.conf", "[Unit]\nConditionPathExists=/etc\n", notBuilt},
		"an earlier one empties before ours adds": {folder + "aa.conf", "[Unit]\nConditionPathExists=\n", notBuilt},
	} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			o := d.order()
			d.write(c.file, c.text)
			paths := []string{ours, c.file}
			if strings.HasSuffix(c.file, "aa.conf") {
				paths = []string{c.file, ours}
			}
			d.units[odoo]["DropInPaths"] = strings.Join(paths, " ")
			if said := d.runs(o); said != "refused:"+c.want {
				t.Errorf("%q, want refused:%s", said, c.want)
			}
		})
	}
}

// Root's own record of an update that is under way. The one in the agent's folder is not believed: the agent writes it.
func TestARunIsRefusedWhileTheAgentIsBeingUpdated(t *testing.T) {
	d := deployable(t)
	o := d.order()
	d.write("/var/lib/shiso-agent-update/pending.json", `{"phase":"probation","from":"0.1.0","to":"0.2.0","helper":false,"swapped":[],"journal_before":"absent"}`)
	same := d.asItWas()
	if said := d.runs(o); said != "refused:agent_updating" {
		t.Errorf("%q", said)
	}
	same()
	d.neverClosed(0)
}

// Only allowing deploys writes fingerprint.key, and a removal keeps it. A state comes also with a backup.
func TestReleasesBesideAStateWithoutADeployAreOfAnEarlierSHISO(t *testing.T) {
	w := newWorld(t)
	w.write("/opt/shiso/envs/41/releases/r9/code/x", "")
	w.write(state41, deploy.NoState().Text())
	os.Chmod(w.s.at(state41), 0o600)
	if _, err := w.allow("yes", argsOf()); err == nil || !strings.Contains(err.Error(), "releases") {
		t.Errorf("releases of an earlier SHISO were taken over: %v", err)
	}
}

// readTimes counts how often the person was read from.
type readTimes struct {
	io.Reader
	times int
}

func (a *readTimes) Read(b []byte) (int, error) { a.times++; return a.Reader.Read(b) }

func TestAnUnfinishedRunRefusesBeforeThePersonIsAsked(t *testing.T) {
	for name, command := range map[string]func(w *world, in io.Reader, out io.Writer) error{
		"allow": func(w *world, in io.Reader, out io.Writer) error {
			return w.s.allowDeploy(t.Context(), changed(), "shiso-agent", in, out)
		},
		"take away": func(w *world, in io.Reader, out io.Writer) error {
			return w.s.removeDeploy(t.Context(), []string{"--name", "acme-prod"}, in, out)
		},
	} {
		t.Run(name, func(t *testing.T) {
			w := allowed(t)
			w.write(run41, deploy.Run{Version: 1, Order: strings.Repeat("a", 64), Operation: agentID, Phase: deploy.RunClosed, AcceptedAt: "2027-01-15T08:00:00Z"}.Text())
			os.Chmod(w.s.at(run41), 0o600)
			in := &readTimes{Reader: strings.NewReader("yes\n")}
			var out strings.Builder
			err := command(w, in, &out)
			if err == nil || !strings.Contains(err.Error(), deployUnit41) || in.times != 0 || strings.Contains(out.String(), "Type yes") {
				t.Errorf("%v, asked %d times", err, in.times)
			}
		})
	}
}

// An order signed by a SHISO whose clock is a little ahead, and never sent, has a higher number than the clock here.
func TestATypedRemovalEndsAlsoOrdersOfASlightlyFasterClock(t *testing.T) {
	for name, c := range typedRemovals {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			o := c.allow
			o.Seen = setup.Sum(w.looks(o)[deploy.Text])
			if r := w.orders(w.orderFor(o)); result(r) != "done" {
				t.Fatal(result(r))
			}
			then := w.s.now()
			w.s.now = func() time.Time { return then.Add(5 * time.Minute) }
			spare := w.orderFor(o)
			w.s.now = func() time.Time { return then.Add(time.Second) }
			var err error
			said := journalOf(t, func() { err = c.remove(w) })
			if err != nil {
				t.Fatal(err)
			}
			state, err := w.s.readState(List{Environment: 41})
			if want := w.s.now().Add(10 * time.Minute).UnixMilli(); err != nil || state.LastNumber != want {
				t.Errorf("the number of the removal: %d, want the clock and 10 minutes, %d (%v)", state.LastNumber, want, err)
			}
			var r deploy.Result
			said += journalOf(t, func() { r = w.orders(spare) })
			if !strings.Contains(result(r), statement.ErrOldNumber.Code) {
				t.Error("the spare order:", result(r))
			}
			if said += strings.Join(r[deploy.Text], " ") + result(r); !strings.Contains(said, "10 minutes") {
				t.Errorf("nothing says that a new set-up waits up to 10 minutes: %q", said)
			}
		})
	}
}

// The removal's number is below a kept one, so it cannot become the last: it is still kept among the used ones.
func TestATypedRemovalBelowAKeptNumberIsStillRemembered(t *testing.T) {
	for name, c := range typedRemovals {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			o := c.allow
			o.Seen = setup.Sum(w.looks(o)[deploy.Text])
			if r := w.orders(w.orderFor(o)); result(r) != "done" {
				t.Fatal(result(r))
			}
			then := w.s.now().Add(time.Hour)
			w.s.now = func() time.Time { return then.Add(-5 * time.Minute) }
			held := w.orderFor(o) // signed, and held back
			w.s.now = func() time.Time { return then }
			l := List{Environment: 41}
			state, err := w.s.readState(l)
			if err != nil {
				t.Fatal(err)
			}
			state.LastNumber = then.Add(time.Hour).UnixMilli()
			if err := w.s.writeState(l, state); err != nil {
				t.Fatal(err)
			}
			if err := c.remove(w); err != nil {
				t.Fatal(err)
			}
			w.s.now = func() time.Time { return then.Add(-12 * time.Minute) } // the kept number is now far ahead
			if r := w.orders(held); !strings.Contains(result(r), statement.ErrOldNumber.Code) {
				t.Error("the held order:", result(r))
			}
		})
	}
}

// A folder of lists that cannot be read is not a server without environments.
func TestAFolderOfListsThatCannotBeReadIsAnError(t *testing.T) {
	w := allowed(t)
	if err := os.RemoveAll(w.s.at(listDir)); err != nil {
		t.Fatal(err)
	}
	w.write(listDir, "")
	if all, err := w.s.lists(); err == nil {
		t.Errorf("no error, and %d environments", len(all))
	}
}

// The way out that the text gives must not tell anybody to take run.json away while Odoo may be closed.
func TestTheAdminTextSaysWhatToLookAtBeforeARecordIsMoved(t *testing.T) {
	text, err := os.ReadFile("../../../docs/admin/allow-deploys.md")
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"/var/lib/shiso-closed/", "run.json", "state.json", "copies.json"} {
		if !strings.Contains(string(text), want) {
			t.Errorf("the text does not name %s", want)
		}
	}
	lower := strings.ToLower(strings.ReplaceAll(string(text), "`", ""))
	if !strings.Contains(lower, "never move run.json away while") {
		t.Error("the text does not say: never move run.json away while the mark or copies.json is there")
	}
}
