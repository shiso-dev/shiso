// Package restoretest is the job that restores a backup in a closed place and tests it there. The place is made by its
// unit (see jobs/restoretest.go) and has no way out: no network, no socket of the server, no file but the code of Odoo,
// the programs of the system and the test's own folder. The job looks for ways out itself before it does anything.
//
// It takes one request so far, a check: it proves the place, starts and stops a PostgreSQL of its own, and cleans up.
package restoretest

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
	"strings"
	"unicode"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// Where the job's unit puts its two folders.
const (
	requestPath = "/run/shiso-job/request"
	folderPath  = "/run/shiso-job/folder"
)

type job struct {
	environment string
	port        int         // of the live PostgreSQL, which must not answer
	closed      []string    // odoo.conf and the live files
	code        [][2]string // folders of code, and what was there when the administrator said yes
	clean       bool

	request, folder string
	waysOut         func(port int, closed []string) []string
}

type each func(string) error

func (e each) String() string     { return "" }
func (e each) Set(v string) error { return e(v) }

// arguments come from the unit, which belongs to root.
func arguments(args []string) (job, error) {
	j := job{request: requestPath, folder: folderPath, waysOut: waysOut}
	f := flag.NewFlagSet("restoretest", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	f.BoolVar(&j.clean, "clean", false, "")
	f.StringVar(&j.environment, "environment", "", "")
	f.IntVar(&j.port, "port", 0, "")
	f.Var(each(func(v string) error { j.closed = append(j.closed, v); return nil }), "closed", "")
	f.Var(each(func(v string) error {
		path, from, ok := strings.Cut(v, ":")
		if !ok || !filepath.IsAbs(path) || !filepath.IsAbs(from) {
			return errors.New("not FOLDER:SOURCE")
		}
		j.code = append(j.code, [2]string{path, from})
		return nil
	}), "code", "")
	if err := f.Parse(args); err != nil {
		return j, err
	}
	if f.NArg() > 0 || !j.clean && (j.environment == "" || j.port == 0 || len(j.closed) == 0 || len(j.code) == 0) {
		return j, errors.New("arguments are missing")
	}
	return j, nil
}

// Run is `job run restoretest`, the body of the unit. With --clean it is the unit's last command, which systemd runs
// however the job ended.
func Run(ctx context.Context, args []string, w io.Writer) int {
	j, err := arguments(args)
	if err != nil {
		deploy.Output{W: w}.Fail("bad_arguments")
		return 1
	}
	if j.clean {
		if clear(j.folder) != nil {
			return 1 // the next run tries again before it does anything
		}
		return 0
	}
	return j.run(ctx, w)
}

func (j job) run(ctx context.Context, w io.Writer) int {
	out := deploy.Output{W: w}
	request, asked, refused := takeRequest(j.request)
	if request.ID != "" {
		out.Start(request.ID)
	}
	switch {
	case refused != nil:
		out.Fail("bad_request")
		return 1
	case !asked:
		out.Done(nil)
		return 0
	}
	r := deploy.Result{"result": {"checked"}, "environment": {j.environment}}
	err := j.check(ctx)
	if gone := clear(j.folder); gone != nil {
		out.Fail("not_cleaned")
		return 1
	}
	if err != nil {
		r["result"][0], r["reason"] = "refused", []string{plain(err.Error())}
	}
	out.Done(r)
	return 0
}

func takeRequest(path string) (deploy.Request, bool, error) {
	folder, err := os.OpenRoot(path)
	if err != nil {
		return deploy.Request{}, false, err
	}
	defer folder.Close()
	return deploy.Take(folder)
}

// check is the whole way of a test without a backup. The fence comes first: a PostgreSQL that lets everybody in may
// only start where nobody else is.
func (j job) check(ctx context.Context) error {
	if open := j.waysOut(j.port, j.closed); len(open) > 0 {
		return fmt.Errorf("this server does not close the place of the test: %s", strings.Join(open, "; "))
	}
	for _, c := range j.code {
		if err := readable(c[0], c[1], j.closed); err != nil {
			return fmt.Errorf("%w. Set up the restore test of this environment in SHISO again", err)
		}
	}
	if err := clear(j.folder); err != nil {
		return fmt.Errorf("what an earlier test left cannot be deleted: %w", err)
	}
	bin, err := copydb.ServerDir(0)
	if err != nil {
		return explained(err)
	}
	cluster, err := copydb.StartCluster(ctx, bin, filepath.Join(j.folder, "postgresql"), copydb.Loopback)
	if err != nil {
		return explained(err)
	}
	return cluster.Stop()
}

func explained(err error) error {
	if e, ok := errors.AsType[*copydb.Error](err); ok {
		return fmt.Errorf("the PostgreSQL of the test does not start: %s", e.Detail)
	}
	return err
}

// NotCode names the folders in a folder of code that a test does not need: the history, whose settings can hold a login,
// and what Python writes beside the code while Odoo runs.
func NotCode(name string) bool { return name == ".git" || name == "__pycache__" }

// readable is an error when the test cannot use a folder of code as the administrator allowed it.
func readable(folder, source string, closed []string) error {
	if now, err := Source(folder); err != nil || now != source {
		return fmt.Errorf("%s is not the folder that was there when the test was allowed", folder)
	}
	return filepath.WalkDir(folder, func(path string, d fs.DirEntry, err error) error {
		if slices.Contains(closed, path) {
			return nil
		}
		if err == nil && d.IsDir() && NotCode(d.Name()) {
			return fs.SkipDir
		}
		if err == nil && d.Type().IsRegular() {
			var f *os.File
			if f, err = os.Open(path); err == nil {
				f.Close()
			}
		}
		if err != nil {
			return fmt.Errorf("the test cannot read %s", path)
		}
		return nil
	})
}

// clear empties the test's folder. Code of the client may have put anything there: a link is removed and never
// followed, and a folder without rights gets them back.
func clear(path string) error {
	folder, err := os.OpenRoot(path)
	if err != nil {
		return err
	}
	defer folder.Close()
	entries, err := fs.ReadDir(folder.FS(), ".")
	for _, e := range entries {
		if folder.RemoveAll(e.Name()) != nil {
			unlock(folder, e.Name())
			err = errors.Join(err, folder.RemoveAll(e.Name()))
		}
	}
	return err
}

func unlock(parent *os.Root, name string) {
	if info, err := parent.Lstat(name); err != nil || !info.IsDir() {
		return
	}
	parent.Chmod(name, 0o700)
	folder, err := copydb.OpenFolder(parent, name)
	if err != nil {
		return
	}
	defer folder.Close()
	entries, _ := fs.ReadDir(folder.FS(), ".")
	for _, e := range entries {
		unlock(folder, e.Name())
	}
}

// plain is one line without control characters, short enough for an answer.
func plain(s string) string {
	s = strings.Map(func(r rune) rune {
		if unicode.IsPrint(r) {
			return r
		}
		return ' '
	}, s)
	return s[:min(len(s), 4000)]
}
