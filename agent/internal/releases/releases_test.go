package releases

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const commit = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

func write(t *testing.T, path, text string, mode os.FileMode) {
	t.Helper()
	os.MkdirAll(filepath.Dir(path), 0o755)
	if err := os.WriteFile(path, []byte(text), mode); err != nil {
		t.Fatal(err)
	}
	os.Chmod(path, mode)
}

func numberOf(t *testing.T, files ...statement.File) string {
	t.Helper()
	for i := range files {
		sum := sha256.Sum256([]byte(files[i].SHA256)) // the tests give the content in its place
		files[i].SHA256 = hex.EncodeToString(sum[:])
	}
	n, err := statement.ContentNumber(files)
	if err != nil {
		t.Fatal(err)
	}
	return n
}

// place makes a finished release as the place job will.
func place(t *testing.T) (env, name string, r Record) {
	t.Helper()
	env, name = t.TempDir(), "aaaaaaaaaaaa-0001"
	at := env + "/releases/" + name
	write(t, at+"/code/sale_acme/__manifest__.py", "{}", 0o644)
	write(t, at+"/code/run.sh", "#!/bin/sh\n", 0o755)
	os.Symlink("sale_acme", at+"/code/link")
	os.Mkdir(at+"/python", 0o755)
	r = Record{Version: 1, Name: name, Commit: commit, Packages: []statement.Package{}, ContentNumber: numberOf(t,
		statement.File{Path: "sale_acme/__manifest__.py", Type: "file", SHA256: "{}"},
		statement.File{Path: "run.sh", Type: "program", SHA256: "#!/bin/sh\n"},
		statement.File{Path: "link", Type: "link", SHA256: "sale_acme"})}
	write(t, at+"/release.json", r.Text(), 0o600)
	return env, name, r
}

func check(t *testing.T, env, name string) (Record, error) {
	t.Helper()
	root, err := os.OpenRoot(env)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	return Check(context.Background(), root, name, os.Getuid())
}

func TestAFinishedReleaseIsReadAndItsNumberIsCalculatedAgain(t *testing.T) {
	env, name, want := place(t)
	got, err := check(t, env, name)
	if err != nil || got.Text() != want.Text() {
		t.Fatalf("%v %s", err, got.Text())
	}
	// With packages, the folder beside the code has a number of its own.
	at := env + "/releases/" + name
	write(t, at+"/python/requests/__init__.py", "x", 0o644)
	if _, err := check(t, env, name); err == nil {
		t.Error("files beside the code that the record does not know")
	}
	n := numberOf(t, statement.File{Path: "requests/__init__.py", Type: "file", SHA256: "x"})
	want.Packages, want.PythonNumber = []statement.Package{{File: "requests-2.0-py3-none-any.whl", SHA256: strings.Repeat("a", 64)}}, &n
	write(t, at+"/release.json", want.Text(), 0o600)
	if _, err := check(t, env, name); err != nil {
		t.Error(err)
	}
	write(t, at+"/python/requests/__init__.py", "y", 0o644)
	if _, err := check(t, env, name); err == nil {
		t.Error("a changed package")
	}
}

// Rule 5, and what the content number cannot see.
func TestAReleaseThatIsNotAsItWasPlacedIsRefused(t *testing.T) {
	for what, change := range map[string]func(at string){
		"no release":              func(at string) { os.Rename(at, at+"x") },
		"no record: not finished": func(at string) { os.Rename(at+"/release.json", at+"/x") },
		"other content":           func(at string) { os.WriteFile(at+"/code/run.sh", []byte("evil"), 0o755) },
		"one file more":           func(at string) { os.WriteFile(at+"/code/more", nil, 0o644) },
		"one file less":           func(at string) { os.Remove(at + "/code/run.sh") },
		"a link elsewhere":        func(at string) { os.Remove(at + "/code/link"); os.Symlink("/etc", at+"/code/link") },
		"not a program any more":  func(at string) { os.Chmod(at+"/code/run.sh", 0o644) },
		"others write a file":     func(at string) { os.Chmod(at+"/code/run.sh", 0o757) },
		"the group writes":        func(at string) { os.Chmod(at+"/code/run.sh", 0o775) },
		"others write a folder":   func(at string) { os.Chmod(at+"/code/sale_acme", 0o777) },
		"others write the code":   func(at string) { os.Chmod(at+"/code", 0o777) },
		"others write it all":     func(at string) { os.Chmod(at, 0o777) },
		"others write above":      func(at string) { os.Chmod(filepath.Dir(at), 0o777) },
		"setuid":                  func(at string) { os.Chmod(at+"/code/run.sh", 0o755|os.ModeSetuid) },
		"setgid folder":           func(at string) { os.Chmod(at+"/code/sale_acme", 0o755|os.ModeSetgid) },
		"a pipe":                  func(at string) { unix.Mkfifo(at+"/code/pipe", 0o644) },
		"a socket":                func(at string) { unix.Mknod(at+"/code/s", unix.S_IFSOCK|0o644, 0) },
		"a second hard link":      func(at string) { os.Link(at+"/code/run.sh", filepath.Dir(filepath.Dir(at))+"/second") },
		"an empty folder":         func(at string) { os.Mkdir(at+"/code/empty", 0o755) },
		"no code":                 func(at string) { os.Rename(at+"/code", at+"/x") },
		"no python":               func(at string) { os.Remove(at + "/python") },
		"the code is a link":      func(at string) { os.Rename(at+"/code", at+"/x"); os.Symlink("x", at+"/code") },
		"the release is a link":   func(at string) { os.Rename(at, at+"x"); os.Symlink(filepath.Base(at)+"x", at) },
		"releases is a link": func(at string) {
			dir := filepath.Dir(at)
			os.Rename(dir, dir+"x")
			os.Symlink("releasesx", dir)
		},
		"others read the record": func(at string) { os.Chmod(at+"/release.json", 0o666) },
		"the record is a link":   func(at string) { os.Rename(at+"/release.json", at+"/x"); os.Symlink("x", at+"/release.json") },
	} {
		env, name, _ := place(t)
		change(env + "/releases/" + name)
		if _, err := check(t, env, name); err == nil {
			t.Errorf("%s: accepted", what)
		}
	}
	env, _, _ := place(t)
	for _, name := range []string{"", ".", "..", "../releases/aaaaaaaaaaaa-0001", "/etc", "a/b", "aaaaaaaaaaaa-0001/", "aaaaaaaaaaaa-0001\n"} {
		if _, err := check(t, env, name); err == nil {
			t.Errorf("the name %q: accepted", name)
		}
	}
	env, name, _ := place(t)
	root, _ := os.OpenRoot(env)
	defer root.Close()
	if _, err := Check(context.Background(), root, name, os.Getuid()+1); err == nil {
		t.Error("a release of another user")
	}
}

func TestARecordHasOneForm(t *testing.T) {
	env, name, r := place(t)
	text := r.Text()
	for what, change := range map[string][2]string{
		"unknown field":           {`{"version"`, `{"x":1,"version"`},
		"field twice":             {`{"version":1`, `{"version":1,"version":1`},
		"no packages":             {`"packages":[],`, ``},
		"packages null":           {`"packages":[]`, `"packages":null`},
		"no enterprise":           {`,"enterprise":null`, ``},
		"no python":               {`"python_number":null,`, ``},
		"python without packages": {`"python_number":null`, `"python_number":"` + r.ContentNumber + `"`},
		"another name":            {name, "aaaaaaaaaaaa-0002"},
		"a short commit":          {commit, "aaaa"},
		"a space":                 {`{"version"`, `{ "version"`},
		"version 2":               {`"version":1`, `"version":2`},
	} {
		changed := strings.Replace(text, change[0], change[1], 1)
		if changed == text {
			t.Fatalf("%s: the record has no %s", what, change[0])
		}
		write(t, env+"/releases/"+name+"/release.json", changed, 0o600)
		if _, err := check(t, env, name); err == nil {
			t.Errorf("%s: accepted", what)
		}
	}
}
