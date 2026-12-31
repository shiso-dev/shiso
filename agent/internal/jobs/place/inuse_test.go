package place

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io/fs"
	"os"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/releases"
)

// inUse is the record of the releases in use, as it lies beside the state. back "" is none.
func inUse(saved []string, back ...string) string {
	list, _ := json.Marshal(append([]string{}, saved...))
	last := "null"
	if len(back) > 0 {
		last = `"` + back[0] + `"`
	}
	return fmt.Sprintf(`{"version":1,"saved":%s,"back":%s}`+"\n", list, last)
}

// three places three releases, each of which holds the ones before it.
func three(t *testing.T) (*rig, []string) {
	t.Helper()
	g := newRig(t)
	var names []string
	for n := range 3 {
		c, a := g.place(n+1, names...)
		want(t, a, Placed, "")
		names = append(names, c)
	}
	return g, names
}

func TestAReleaseThatOdooConfOrTheWayBackNamesStaysWhenTheRequestHoldsNothing(t *testing.T) {
	for what, record := range map[string]func(name string) string{
		"odoo.conf":  func(name string) string { return inUse([]string{name}) },
		"to go back": func(name string) string { return inUse(nil, name) },
		"a gone name": func(name string) string {
			return inUse([]string{strings.Repeat("9", 40), name}, strings.Repeat("8", 40))
		},
	} {
		t.Run(what, func(t *testing.T) {
			g, names := three(t)
			held, running, free := names[0], names[1], names[2]
			ok(t, os.Symlink("releases/"+running, g.root+"/env/current"))
			g.write("records/inuse.json", record(held))
			before := tree(t, g.root+"/env/releases/"+held)
			c, a := g.place(4)
			want(t, a, Placed, "")
			wanted := []string{held, running, c}
			slices.Sort(wanted)
			if there := g.there(); !slices.Equal(there, wanted) {
				t.Fatalf("there %v, want %v (not %s)", there, wanted, free)
			}
			if after := tree(t, g.root+"/env/releases/"+held); after != before {
				t.Error("the release that is in use changed")
			}
			// Nothing names it any more: it goes.
			g.write("records/inuse.json", inUse(nil))
			_, a = g.place(5)
			want(t, a, Placed, "")
			if slices.Contains(g.there(), held) {
				t.Error("a release that nothing names stays", g.there())
			}
		})
	}
}

// tree is every file below a folder: name, mode and content.
func tree(t *testing.T, at string) string {
	t.Helper()
	var b strings.Builder
	ok(t, fs.WalkDir(os.DirFS(at), ".", func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		var text []byte
		if info.Mode().IsRegular() {
			text, err = fs.ReadFile(os.DirFS(at), p)
		}
		fmt.Fprintf(&b, "%s %v %q\n", p, info.Mode(), text)
		return err
	}))
	return b.String()
}

func TestARecordOfTheReleasesInUseThatCannotBeReadRemovesNothing(t *testing.T) {
	var many []string
	for n := range 10_000 {
		many = append(many, fmt.Sprintf("r%05d", n))
	}
	const file = "records/inuse.json"
	text := func(s string) func(*rig) { return func(g *rig) { g.write(file, s) } }
	for what, damage := range map[string]func(*rig){
		"missing":      func(g *rig) { os.Remove(g.root + "/" + file) },
		"empty":        text(""),
		"half written": text(`{"version":1,"saved":["a`),
		"a link": func(g *rig) {
			g.write("records/other", inUse(nil))
			os.Remove(g.root + "/" + file)
			ok(t, os.Symlink("other", g.root+"/"+file))
		},
		"others can write it": func(g *rig) { ok(t, os.Chmod(g.root+"/"+file, 0o666)) },
		"a name with a slash": text(inUse([]string{"a/b"})),
		"a name with ..":      text(inUse([]string{".."})),
		"the way back with /": text(inUse(nil, "../x")),
		"10000 names":         text(inUse(many)),
		"another version":     text(`{"version":2,"saved":[],"back":null}` + "\n"),
		"a field is missing":  text(`{"version":1,"saved":[]}` + "\n"),
		"a field is unknown":  text(`{"version":1,"saved":[],"back":null,"x":1}` + "\n"),
		"other bytes":         text(`{"version": 1, "saved": [], "back": null}` + "\n"),
	} {
		t.Run(what, func(t *testing.T) {
			g, _ := three(t)
			g.write("env/releases/.placing/left", "")
			damage(g)
			number := g.fetched(commit, plain)
			before := g.state()
			want(t, g.ask(request(commit, commit, number)), Refused, badState)
			if g.state() != before {
				t.Error("something changed:", g.there())
			}
		})
	}
}

func TestARunThatIsStoppedWhileItRemovesTheFirstReleaseKeepsTheOthers(t *testing.T) {
	g, names := three(t)
	number := g.fetched(commit, plain)
	g.write("request/request.json", request(commit, commit, number).Text())
	ctx, stop := context.WithCancel(context.Background())
	defer stop()
	var out bytes.Buffer
	job := g.job
	job.Out = &out
	removed := 0
	job.step = func(at string) {
		if at == "removing" {
			removed++
			stop()
		}
	}
	if exit := job.Run(ctx); exit != 1 || removed != 1 {
		t.Errorf("exit %d, %d releases removed: %s", exit, removed, out.String())
	}
	left := slices.DeleteFunc(g.there(), func(name string) bool { return strings.HasPrefix(name, ".") })
	if len(left) != len(names)-1 {
		t.Errorf("left %v", left)
	}
}

// The reserve is looked at again while one large file is copied, not only before and after it.
func TestTheSpaceThatGoesWhileOneFileIsCopiedStopsTheCopy(t *testing.T) {
	const size = 200 << 20
	g := newRig(t)
	for _, dir := range []string{"from", "to"} {
		ok(t, os.Mkdir(g.root+"/"+dir, 0o700))
	}
	big, err := os.Create(g.root + "/from/big")
	ok(t, err)
	ok(t, big.Truncate(size))
	ok(t, big.Close())
	from, err := os.OpenRoot(g.root + "/from")
	ok(t, err)
	defer from.Close()
	to, err := os.OpenRoot(g.root + "/to")
	ok(t, err)
	defer to.Close()
	info, err := from.Lstat("big")
	ok(t, err)
	c := &copier{j: g.job, ctx: context.Background(), uid: os.Getuid(), all: to, left: releases.MostBytes}
	c.j.step = func(string) { c.j.free = 100 } // the reserve is looked at, then the disk fills
	err = c.file(from, to, "big", "big", info)
	if err == nil || err.Error() != diskFull {
		t.Errorf("got %v, want %s", err, diskFull)
	}
	copied, err := to.Lstat("big")
	ok(t, err)
	if copied.Size() > 65<<20 {
		t.Errorf("%d MB of %d were written after the space was gone", copied.Size()>>20, size>>20)
	}
}

func TestNothingIsPlacedOrRemovedWhileADeployIsNotFinished(t *testing.T) {
	run := func(phase string) string {
		return deploy.Run{Version: 1, Order: strings.Repeat("a", 64), Operation: id, Phase: phase, AcceptedAt: "2027-01-03T10:00:00Z"}.Text()
	}
	for what, text := range map[string]string{
		deploy.RunAccepted: run(deploy.RunAccepted), deploy.RunClosed: run(deploy.RunClosed), deploy.RunOpened: run(deploy.RunOpened),
		deploy.RunGoingBack: run(deploy.RunGoingBack), "an unknown phase": run("waiting"), "rubbish": "{", "empty": "",
		"done with a space": strings.Replace(run(deploy.RunDone), ":", ": ", 1), "done with an unknown field": strings.Replace(run(deploy.RunDone), "{", `{"x":1,`, 1),
		"done with a field missing": strings.Replace(run(deploy.RunDone), `,"was_running":false`, "", 1), "done of another version": strings.Replace(run(deploy.RunDone), `"version":1`, `"version":2`, 1),
	} {
		t.Run(what, func(t *testing.T) {
			g, _ := three(t)
			g.write("env/releases/.placing/left", "")
			g.write("records/"+deploy.RunFile, text)
			number := g.fetched(commit, plain)
			before := g.state()
			a := g.ask(request(commit, commit, number))
			want(t, a, Refused, unfinished)
			if g.state() != before {
				t.Error("something changed:", g.there())
			}
		})
	}
	t.Run("done behind a link", func(t *testing.T) {
		g, _ := three(t)
		g.write("records/other", run(deploy.RunDone))
		ok(t, os.Symlink("other", g.root+"/records/"+deploy.RunFile))
		number := g.fetched(commit, plain)
		before := g.state()
		want(t, g.ask(request(commit, commit, number)), Refused, unfinished)
		if g.state() != before {
			t.Error("something changed:", g.there())
		}
	})
	t.Run("done", func(t *testing.T) {
		g := newRig(t)
		g.write("records/"+deploy.RunFile, run(deploy.RunDone))
		_, a := g.place(1)
		want(t, a, Placed, "")
	})
}
