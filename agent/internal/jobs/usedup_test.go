package jobs

import (
	"context"
	"go/ast"
	"go/parser"
	"go/token"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

// typedRemovals are the two ways of a typed removal that use up a number: of a part, and of the deploys.
var typedRemovals = map[string]struct {
	allow  statement.Setup
	remove func(w *world) error
}{
	"a backup": {backupOf("prod"), func(w *world) error {
		return w.s.removeBackup(context.Background(), backupUnit{Name: "e41-d7"}, strings.NewReader("yes\n"), io.Discard)
	}},
	"the deploys": {deploys(), func(w *world) error {
		lists, err := w.s.lists()
		if err != nil {
			return err
		}
		return w.s.removeDeploy(context.Background(), []string{"--name", lists[0].Name}, strings.NewReader("yes\n"), io.Discard)
	}},
}

func TestATypedRemovalCountsAlsoWithANumberFarAhead(t *testing.T) {
	for name, c := range typedRemovals {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			o := c.allow
			o.Seen = setup.Sum(w.looks(o)[deploy.Text])
			if r := w.orders(w.orderFor(o)); result(r) != "done" {
				t.Fatal(result(r))
			}
			w.nextNumber()
			spare := w.orderFor(o)
			w.nextNumber()
			l := List{Environment: 41}
			state, err := w.s.readState(l)
			if err != nil {
				t.Fatal(err)
			}
			state.LastNumber = w.s.now().Add(10 * time.Hour).UnixMilli()
			if err := w.s.writeState(l, state); err != nil {
				t.Fatal(err)
			}
			if err := c.remove(w); err != nil {
				t.Fatal(err)
			}
			if r := w.orders(spare); !strings.Contains(result(r), statement.ErrOldNumber.Code) {
				t.Error("the spare order:", result(r))
			}
		})
	}
}

func TestAnAcceptedOrderNeverRunsAgainAfterATypedRemoval(t *testing.T) {
	for name, c := range typedRemovals {
		t.Run(name, func(t *testing.T) {
			w := backupWorld(t)
			o := c.allow
			o.Seen = setup.Sum(w.looks(o)[deploy.Text])
			accepted, then := w.orderFor(o), w.s.now()
			if r := w.orders(accepted); result(r) != "done" {
				t.Fatal(result(r))
			}
			w.s.now = func() time.Time { return then.Add(2 * time.Hour) }
			if err := c.remove(w); err != nil {
				t.Fatal(err)
			}
			w.s.now = func() time.Time { return then.Add(time.Minute) }
			if r := w.orders(accepted); !strings.Contains(result(r), statement.ErrOldNumber.Code) {
				t.Error("the order again:", result(r))
			}
		})
	}
}

// Whoever writes the number of an order comes through deploy.State.Use.
func TestOnlyStateGoWritesTheLastNumber(t *testing.T) {
	files := token.NewFileSet()
	writes := func(e ast.Expr) bool {
		at, ok := e.(*ast.SelectorExpr)
		if !ok || at.Sel.Name != "LastNumber" {
			return false
		}
		from, ok := at.X.(*ast.Ident)
		// facts of runorder.go are a statement.Server, what an order is compared with.
		return !ok || from.Name != "facts" || filepath.Base(files.Position(e.Pos()).Filename) != "runorder.go"
	}
	err := filepath.WalkDir("..", func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") ||
			path == filepath.Join("..", "jobs", "deploy", "state.go") {
			return err
		}
		f, err := parser.ParseFile(files, path, nil, 0)
		if err != nil {
			return err
		}
		ast.Inspect(f, func(n ast.Node) bool {
			var written []ast.Expr
			switch n := n.(type) {
			case *ast.AssignStmt:
				written = n.Lhs
			case *ast.IncDecStmt:
				written = []ast.Expr{n.X}
			case *ast.CompositeLit:
				kind := ""
				switch t := n.Type.(type) {
				case *ast.SelectorExpr:
					kind = t.Sel.Name
				case *ast.Ident:
					kind = t.Name
				}
				for _, e := range n.Elts {
					if kv, is := e.(*ast.KeyValueExpr); is && kind == "State" {
						if key, is := kv.Key.(*ast.Ident); is && key.Name == "LastNumber" {
							t.Errorf("%s writes LastNumber", files.Position(e.Pos()))
						}
					}
				}
			}
			for _, e := range written {
				if writes(e) {
					t.Errorf("%s writes LastNumber", files.Position(e.Pos()))
				}
			}
			return true
		})
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

func TestANumberFarAheadDoesNotLetAnOlderOrderCount(t *testing.T) {
	d := deployable(t)
	state := deploy.NoState()
	state.LastNumber, state.Used = d.number()+8*3600_000, []int64{d.number() + 1000}
	d.write(state41, state.Text())
	d.refusedAtOnce(d.order(), statement.ErrOldNumber.Code)
}

func TestAStateWithABadListEndsTheRun(t *testing.T) {
	for name, used := range map[string][]int64{"not ascending": {2, 1}, "negative": {-1}, "too long": ascending(65)} {
		t.Run(name, func(t *testing.T) {
			d := deployable(t)
			state := deploy.NoState()
			state.Used = used
			d.write(state41, state.Text())
			if said := d.runs(d.order()); !strings.HasSuffix(said, ":bad_state") {
				t.Errorf("%q, want bad_state", said)
			}
		})
	}
}

// A backup folder on a disk that does not answer: also the way to it is looked at no longer than the looks take.
func TestALookAtTheWayToABackupHasAnEnd(t *testing.T) {
	const id = "20270115T000000Z-abcdefgh"
	d := deployable(t)
	b := d.holds(d.backupsOf("e41-d7", "prod"), id, "prod", manifestOf("prod", true))
	o := d.order(ofDeploy("backups", []any{b}))
	release, held := make(chan struct{}), atomic.Bool{}
	t.Cleanup(func() { close(release) })
	d.s.onTheWay = func(path string) {
		if path == "/var/backups/shiso" {
			select {
			case <-release:
			case <-time.After(20 * time.Second):
				held.Store(true)
			}
		}
	}
	d.s.looks = func(ctx context.Context) (context.Context, context.CancelFunc) {
		return context.WithTimeout(ctx, 3*time.Second)
	}
	if said := d.runs(o); said != "refused:"+timeLimit {
		t.Errorf("%q, want refused:%s", said, timeLimit)
	}
	if held.Load() {
		t.Error("the run waited for the look")
	}
}

func TestAnAnswerThatIsNoAnswerNeverPasses(t *testing.T) {
	t.Run("systemd says nothing of the drop-in", func(t *testing.T) {
		d := deployable(t)
		o := d.order()
		d.units[odoo]["NeedDaemonReload"] = ""
		if said := d.runs(o); said != "refused:set_up_again" {
			t.Errorf("%q, want refused:set_up_again", said)
		}
	})
	t.Run("the folder of the units cannot be listed", func(t *testing.T) {
		d := deployable(t)
		if err := os.RemoveAll(d.s.at(unitDir)); err != nil {
			t.Fatal(err)
		}
		d.write(unitDir, "")
		if word, err := d.s.busy(t.Context(), List{Environment: 41, Service: "systemd:" + odoo}); word != "cannot_judge" {
			t.Errorf("%q %v, want cannot_judge", word, err)
		}
	})
	t.Run("the cancel file cannot be looked at", func(t *testing.T) {
		d := deployable(t)
		t.Setenv("INVOCATION_ID", strings.Repeat("a", 32))
		l := List{Environment: 41, Name: "acme-prod", Service: "systemd:" + odoo}
		requests := RequestFolder(l.unitName() + ".service")
		if err := os.RemoveAll(d.s.at(requests)); err != nil {
			t.Fatal(err)
		}
		d.write(requests, "")
		if !d.s.cancelAsked(l, deploy.Run{Version: 1, Phase: deploy.RunAccepted}) {
			t.Error("a look that failed counts as no cancel")
		}
	})
}

func ascending(n int) (numbers []int64) {
	for i := range n {
		numbers = append(numbers, int64(i+1))
	}
	return numbers
}
