package backup

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

const sha = "da39a3ee5e6b4b0d3255bfef95601890afd80709" // SHA-1 of nothing

func code(err error) string {
	var e *copydb.Error
	if errors.As(err, &e) {
		return e.Code
	}
	if err != nil {
		return "untyped: " + err.Error()
	}
	return ""
}

func write(t *testing.T, path, data string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(data), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestArgumentsAreChecked(t *testing.T) {
	good := []string{"--database", "prod", "--socket", "/run/postgresql", "--port", "5432", "--role", "odoo"}
	env := map[string]string{"INVOCATION_ID": strings.Repeat("a", 32), "SHISO_JOB_TEMPLATE": Template}
	getenv := func(k string) string { return env[k] }
	j, err := New(good, getenv, &bytes.Buffer{})
	if err != nil || j.Filestore != "filestore" || j.DB.Name != "prod" || j.DB.Host != "/run/postgresql" || j.DB.Role != "odoo" {
		t.Fatalf("%+v %v", j, err)
	}
	if _, err := New(good, func(string) string { return "" }, &bytes.Buffer{}); code(err) != "no_invocation_id" { // cancel would not work
		t.Errorf("without INVOCATION_ID: %v", err)
	}
	for _, below := range []string{".", "filestore", ".local/share/Odoo/filestore"} {
		if j, err := New(append(append([]string{}, good...), "--filestore", below), getenv, &bytes.Buffer{}); err != nil || j.Filestore != below {
			t.Errorf("--filestore %s: %v", below, err)
		}
	}
	other := func(k string) string { return strings.Replace(env[k], Template, "0", 1) }
	if _, err := New(good, other, &bytes.Buffer{}); code(err) != "template_outdated" { // the unit was made for another job
		t.Errorf("another template: %v", err)
	}
	for name, args := range map[string][]string{
		"absolute filestore": append(append([]string{}, good...), "--filestore", "/etc"),
		"filestore above":    append(append([]string{}, good...), "--filestore", "../x"),
		"no filestore":       append(append([]string{}, good...), "--filestore", ""),
		"option that loads":  append(append([]string{}, good...), "--restore-check"),
		"slash":              {"--database", "a/b", "--role", "odoo"},
		"parent":             {"--database", "..", "--role", "odoo"},
		"no database":        {"--socket", "/run/postgresql", "--role", "odoo"},
		"connection string":  {"--database", "host=evil dbname=x", "--socket", "/run/postgresql", "--role", "odoo"},
		"option as name":     {"--database=--help", "--socket", "/run/postgresql", "--role", "odoo"},
		"role with space":    {"--database", "prod", "--socket", "/run/postgresql", "--role", "o x"},
		"two sockets":        {"--database", "prod", "--socket", "/nowhere,/run/postgresql", "--role", "odoo"},
		"relative socket":    {"--database", "prod", "--socket", "run", "--role", "odoo"},
		"extra argument":     append(append([]string{}, good...), "more"),
		"unknown flag":       append(append([]string{}, good...), "--files", "/etc"),
		"bad port":           {"--database", "prod", "--socket", "/run/postgresql", "--role", "odoo", "--port", "0"},
	} {
		if _, err := New(args, getenv, &bytes.Buffer{}); code(err) != "bad_arguments" {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// Root could read every client's files. A container starts as root unless it is told otherwise.
func TestRootIsRefused(t *testing.T) {
	env := map[string]string{"INVOCATION_ID": strings.Repeat("a", 32), "SHISO_JOB_TEMPLATE": Template}
	args := []string{"--database", "prod", "--role", "odoo"}
	if _, err := newJob(args, func(k string) string { return env[k] }, &bytes.Buffer{}, 0); code(err) != "runs_as_root" {
		t.Error(err)
	}
}

// Names from ir_attachment are untrusted.
func TestHostileNamesAreRefused(t *testing.T) {
	base := t.TempDir()
	store := filepath.Join(base, "store")
	write(t, filepath.Join(base, "secret"), "secret")
	write(t, filepath.Join(base, "outside", sha), "secret")
	write(t, filepath.Join(store, "aa", sha), "ok")
	for _, dir := range []string{"bb", "cc", "dd/" + sha} {
		os.MkdirAll(filepath.Join(store, dir), 0o755)
	}
	os.Symlink(filepath.Join(base, "secret"), filepath.Join(store, "bb", sha))
	if err := syscall.Mkfifo(filepath.Join(store, "cc", sha), 0o600); err != nil {
		t.Fatal(err)
	}
	os.Symlink(filepath.Join(base, "outside"), filepath.Join(store, "ee"))
	os.Symlink("aa", filepath.Join(store, "ff"))
	root, err := os.OpenRoot(store)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	f, _, err := openStored(root, "aa/"+sha)
	if err != nil {
		t.Fatal(err)
	}
	f.Close()
	for _, name := range []string{
		"../secret", "/etc/passwd", filepath.Join(base, "secret"), "", ".", "aa", "aa/../../secret",
		"aa/" + sha + "\n", "aa/" + sha + `\n`, "aa/" + sha + "/x", "s3://bucket/aa/" + sha, "aa//" + sha,
		"bb/" + sha, "cc/" + sha, "dd/" + sha, "ee/" + sha, "ff/" + sha,
	} {
		done := make(chan error, 1)
		go func() {
			f, _, err := openStored(root, name)
			if f != nil {
				f.Close()
			}
			done <- err
		}()
		select {
		case err := <-done:
			if !errors.Is(err, copydb.ErrNotPlain) {
				t.Errorf("%q: %v", name, err)
			}
		case <-time.After(2 * time.Second):
			t.Fatalf("%q: blocked", name)
		}
	}
	if _, _, err := openStored(root, "a1/"+sha); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("missing: %v", err)
	}
}

// Odoo 20 renames a file to <name>.gc before it deletes it.
func TestFileBeingCleanedUpIsFound(t *testing.T) {
	store := t.TempDir()
	write(t, filepath.Join(store, "aa", sha+".gc"), "still here")
	root, _ := os.OpenRoot(store)
	defer root.Close()
	f, gc, err := openStored(root, "aa/"+sha)
	if err != nil || !gc {
		t.Fatalf("%v %v", gc, err)
	}
	f.Close()
}

// The output lines, the parts that need no database.
func TestOutputLines(t *testing.T) {
	var buf bytes.Buffer
	now := time.Unix(1000, 0)
	o := &output{w: &buf, now: func() time.Time { return now }}
	for i := range 50 {
		o.progress(Line{Phase: "copy", Files: i})
		now = now.Add(time.Second)
	}
	if n := strings.Count(buf.String(), "\n"); n != 10 {
		t.Errorf("%d progress lines in 50 s, want one per 5 s", n)
	}
	buf.Reset()
	o.final(Line{Event: "failed", Error: "dump_failed"})
	o.progress(Line{Phase: "late"})
	if strings.Count(buf.String(), "\n") != 1 {
		t.Errorf("a line after the final one: %s", buf.String())
	}
	var l Line
	d := json.NewDecoder(&buf)
	d.DisallowUnknownFields()
	if err := d.Decode(&l); err != nil || l.V != 1 || l.Event != "failed" {
		t.Errorf("%+v %v", l, err)
	}
}

func TestCancelFile(t *testing.T) {
	dir := t.TempDir()
	id := strings.Repeat("ab", 16)
	run := func(id, file string) error {
		os.WriteFile(filepath.Join(dir, file), nil, 0o600)
		defer os.Remove(filepath.Join(dir, file))
		ctx, stop := watchCancel(t.Context(), dir, id, 5*time.Millisecond)
		defer stop()
		select {
		case <-ctx.Done():
			return context.Cause(ctx)
		case <-time.After(80 * time.Millisecond):
			return nil
		}
	}
	if err := run(id, "cancel-"+id); code(err) != "cancelled" {
		t.Error(err)
	}
	for _, c := range [][2]string{{id, "cancel-" + strings.Repeat("cd", 16)}, {id, "cancel-"}, {"", "cancel-"}, {"../x", "cancel-x"}} {
		if err := run(c[0], c[1]); err != nil {
			t.Errorf("%v: %v", c, err)
		}
	}
}

func TestSpace(t *testing.T) {
	for _, c := range []struct {
		need, free, total uint64
		ok                bool
	}{{50, 100, 400, true}, {60, 100, 400, true}, {61, 100, 400, false}, {1, 30, 400, false}, {1 << 63, 100, 400, false}} {
		if got := fits(c.need, c.free, c.total); got != c.ok {
			t.Errorf("%+v: %v", c, got)
		}
	}
}

func TestRoom(t *testing.T) {
	total := room{bytes: 1000, files: 1000}
	for _, c := range []struct {
		need, free, total room
		ok                bool
	}{
		{room{800, 800}, room{900, 900}, total, true},
		{room{801, 1}, room{900, 900}, total, false},
		{room{1, 801}, room{900, 900}, total, false},
		{room{1, 801}, room{900, 0}, room{1000, 0}, true}, // a disk that does not count them
		{room{1 << 63, 1}.plus(room{1 << 63, 1}).plus(room{5, 1}), room{900, 900}, total, false},
	} {
		if got := c.need.fits(c.free, c.total); got != c.ok {
			t.Errorf("%+v: %v", c, got)
		}
	}
}

func TestCopyOfAGrowingFileIsCut(t *testing.T) {
	store := t.TempDir()
	path := filepath.Join(store, "aa", sha)
	write(t, path, "1234")
	root, _ := os.OpenRoot(store)
	defer root.Close()
	to := t.TempDir()
	dir, _ := os.OpenRoot(to)
	defer dir.Close()
	got, err := copyFile(t.Context(), root, "aa/"+sha, dir, "copy", func(size int64) error {
		write(t, path, strings.Repeat("x", 100000)) // the same file, now larger
		return nil
	})
	if b, _ := os.ReadFile(filepath.Join(to, "copy")); err != nil || got.Size != 5 || len(b) != 5 {
		t.Errorf("%d bytes copied, %d said, %v", len(b), got.Size, err)
	}
}

// A data folder below the home of Odoo's user, which is the usual case: every folder on the way is that
// user's to swap for a link, so none may be one.
func TestFilestoreBelowFoldersOfOdoosUser(t *testing.T) {
	data := t.TempDir()
	write(t, filepath.Join(data, ".local/share/Odoo/filestore/prod/a1/x"), "ours")
	write(t, filepath.Join(data, "other/Odoo/filestore/prod/a1/x"), "another client's")
	root, err := openFilestore(data, ".local/share/Odoo/filestore/prod")
	if err != nil {
		t.Fatal(err)
	}
	if b, err := root.ReadFile("a1/x"); string(b) != "ours" {
		t.Errorf("%q %v", b, err)
	}
	root.Close()
	share := filepath.Join(data, ".local/share")
	os.Rename(share, share+".old")
	os.Symlink("../other", share)
	if root, err := openFilestore(data, ".local/share/Odoo/filestore/prod"); !errors.Is(err, copydb.ErrNotPlain) {
		t.Errorf("a link on the way was followed: %v %v", root, err)
	}
}
