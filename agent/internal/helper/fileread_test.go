package helper

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// tree builds a temporary root with an allow-listed /etc/odoo and a secret outside the list. The
// allow-list patterns mirror the defaults, rebased on the root.
type tree struct {
	t      *testing.T
	root   string
	reader *fileReader
}

func newTree(t *testing.T) *tree {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	tr := &tree{t: t, root: root}
	tr.write("etc/odoo/odoo.conf", "admin_passwd = fake\n")
	tr.write("secret/shadow.conf", "root:secret\n")
	tr.write("etc/other/other.conf", "not allow-listed\n")
	tr.reader = &fileReader{patterns: []string{
		filepath.Join(root, "etc", "odoo*", "*.conf"),
		filepath.Join(root, "etc", "systemd", "system", "*.service"),
	}}
	return tr
}

func (tr *tree) p(rel string) string { return filepath.Join(tr.root, rel) }

// u is a path exactly as written: p cleans, and the lexical tests need the dirt.
func (tr *tree) u(rel string) string { return tr.root + "/" + rel }

func (tr *tree) write(rel, content string) {
	tr.t.Helper()
	if err := os.MkdirAll(filepath.Dir(tr.p(rel)), 0o755); err != nil {
		tr.t.Fatal(err)
	}
	if err := os.WriteFile(tr.p(rel), []byte(content), 0o644); err != nil {
		tr.t.Fatal(err)
	}
}

func (tr *tree) link(target, rel string) {
	tr.t.Helper()
	if err := os.MkdirAll(filepath.Dir(tr.p(rel)), 0o755); err != nil {
		tr.t.Fatal(err)
	}
	if err := os.Symlink(target, tr.p(rel)); err != nil {
		tr.t.Fatal(err)
	}
}

func wantCode(t *testing.T, what string, data []byte, err *Error, code string) {
	t.Helper()
	switch {
	case code == "" && err != nil:
		t.Errorf("%s: unexpected refusal %v", what, err)
	case code != "" && err == nil:
		t.Errorf("%s: read %d bytes, wanted %s", what, len(data), code)
	case code != "" && err.Code != code:
		t.Errorf("%s: code %s (%s), wanted %s", what, err.Code, err.Message, code)
	}
}

func TestReadAllowedFile(t *testing.T) {
	tr := newTree(t)
	data, err := tr.reader.read(tr.p("etc/odoo/odoo.conf"))
	wantCode(t, "allowed", data, err, "")
	if string(data) != "admin_passwd = fake\n" {
		t.Errorf("content %q", data)
	}
	tr.write("etc/odoo17/odoo.conf", "x") // the pattern is /etc/odoo*/*.conf
	_, err = tr.reader.read(tr.p("etc/odoo17/odoo.conf"))
	wantCode(t, "odoo17", nil, err, "")
}

func TestPathsAreRefused(t *testing.T) {
	tr := newTree(t)
	tr.link(tr.p("secret/shadow.conf"), "etc/odoo/escape.conf")          // file symlink out of the allow-list
	tr.link(tr.p("secret"), "etc/odoo2")                                 // directory symlink out of it
	tr.link(tr.p("etc/odoo/odoo.conf"), "elsewhere.conf")                // outside link to an allowed file: fine, tested below
	tr.link("../../secret/shadow.conf", "etc/odoo/relative-escape.conf") // relative link out
	tr.link(tr.p("etc/odoo/escape.conf"), "etc/odoo/chain.conf")         // chain ending outside
	tr.write("etc/odoo/odoo.conf.bak", "wrong suffix")
	tr.write("etc/odoo/sub/deep.conf", "too deep") // * does not match /
	cases := []struct{ what, path string }{
		{"traversal", tr.u("etc/odoo/../../secret/shadow.conf")},
		{"traversal to a real file inside", tr.u("etc/odoo/../odoo/odoo.conf")},
		{"relative path", "etc/odoo/odoo.conf"},
		{"dot component", tr.u("etc/odoo/./odoo.conf")},
		{"double slash", tr.root + "//etc/odoo/odoo.conf"},
		{"trailing slash", tr.p("etc/odoo/odoo.conf") + "/"},
		{"NUL byte", tr.p("etc/odoo/odoo.conf") + "\x00.conf"},
		{"empty", ""},
		{"file symlink out of the allow-list", tr.p("etc/odoo/escape.conf")},
		{"relative symlink out", tr.p("etc/odoo/relative-escape.conf")},
		{"symlink chain out", tr.p("etc/odoo/chain.conf")},
		{"directory symlink out", tr.p("etc/odoo2/shadow.conf")},
		{"not allow-listed", tr.p("etc/other/other.conf")},
		{"wrong suffix", tr.p("etc/odoo/odoo.conf.bak")},
		{"deeper than the pattern", tr.p("etc/odoo/sub/deep.conf")},
		{"a directory", tr.p("etc/odoo")},
		{"missing and not allow-listed", tr.p("etc/other/missing.conf")},
	}
	for _, c := range cases {
		data, err := tr.reader.read(c.path)
		wantCode(t, c.what, data, err, CodeRefused)
		if err != nil && err.Message != notAllowed {
			t.Errorf("%s: message %q leaks more than %q", c.what, err.Message, notAllowed)
		}
	}
	// A missing file is "not found" only where the allow-list would have allowed it.
	_, err := tr.reader.read(tr.p("etc/odoo/missing.conf"))
	wantCode(t, "missing but allow-listed", nil, err, CodeNotFound)
	// A symlink outside the list that resolves to an allowed file is the allowed file.
	data, err := tr.reader.read(tr.p("elsewhere.conf"))
	wantCode(t, "link to an allowed file", data, err, "")
}

func TestSymlinkInsideTheAllowListToAnotherAllowedFile(t *testing.T) {
	tr := newTree(t)
	tr.link(tr.p("etc/odoo/odoo.conf"), "etc/odoo/alias.conf")
	data, err := tr.reader.read(tr.p("etc/odoo/alias.conf"))
	wantCode(t, "alias inside", data, err, "")
}

func TestDeviceAndFIFOAreRefused(t *testing.T) {
	tr := newTree(t)
	fifo := tr.p("etc/odoo/pipe.conf")
	if err := syscall.Mkfifo(fifo, 0o644); err != nil {
		t.Skip("no mkfifo:", err)
	}
	r := &fileReader{patterns: []string{fifo, "/dev/nul*"}}
	done := make(chan *Error, 2)
	go func() { _, err := r.read(fifo); done <- err }()
	go func() { _, err := r.read("/dev/null"); done <- err }()
	for range 2 {
		select {
		case err := <-done:
			wantCode(t, "fifo/device", nil, err, CodeRefused)
		case <-time.After(5 * time.Second):
			t.Fatal("reading a FIFO blocked the helper")
		}
	}
}

func TestOversizeFileIsRefused(t *testing.T) {
	tr := newTree(t)
	tr.write("etc/odoo/exact.conf", strings.Repeat("a", MaxFileBytes))
	tr.write("etc/odoo/big.conf", strings.Repeat("a", MaxFileBytes+1))
	data, err := tr.reader.read(tr.p("etc/odoo/exact.conf"))
	wantCode(t, "exactly the cap", data, err, "")
	if len(data) != MaxFileBytes {
		t.Errorf("read %d bytes", len(data))
	}
	data, err = tr.reader.read(tr.p("etc/odoo/big.conf"))
	wantCode(t, "one byte over", data, err, CodeTooLarge)
}

// A file that grows while it is read is caught by the bounded read, not only by the size check.
func TestFileGrowingPastTheCapIsStillCapped(t *testing.T) {
	tr := newTree(t)
	tr.write("etc/odoo/grow.conf", "small")
	tr.reader.hook = func(stage string) {
		if stage == "checked" {
			os.WriteFile(tr.p("etc/odoo/grow.conf"), []byte(strings.Repeat("b", MaxFileBytes+10)), 0o644)
		}
	}
	data, err := tr.reader.read(tr.p("etc/odoo/grow.conf"))
	wantCode(t, "grown", data, err, CodeTooLarge)
}

// The TOCTOU attempts: a path component is swapped for a symlink between the checks and the open.
func TestSwapBetweenCheckAndOpenIsRefused(t *testing.T) {
	swapDir := func(tr *tree) {
		os.Rename(tr.p("etc/odoo"), tr.p("etc/odoo-moved"))
		os.Symlink(tr.p("secret"), tr.p("etc/odoo")) // /etc/odoo/ now lists the secret's directory
	}
	swapFile := func(tr *tree) {
		os.Remove(tr.p("etc/odoo/odoo.conf"))
		os.Symlink(tr.p("secret/shadow.conf"), tr.p("etc/odoo/odoo.conf"))
	}
	cases := []struct {
		name, stage string
		swap        func(*tree)
	}{
		{"directory swapped after resolving", "resolved", swapDir},
		{"directory swapped after the type check", "checked", swapDir},
		{"file swapped after resolving", "resolved", swapFile},
		{"file swapped after the type check", "checked", swapFile},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			tr := newTree(t)
			tr.write("secret/odoo.conf", "THE SECRET") // what /etc/odoo/odoo.conf becomes after a directory swap
			tr.reader.hook = func(stage string) {
				if stage == c.stage {
					c.swap(tr)
				}
			}
			data, err := tr.reader.read(tr.p("etc/odoo/odoo.conf"))
			if err == nil {
				t.Fatalf("read %q after the swap", data)
			}
			if strings.Contains(string(data), "SECRET") || strings.Contains(string(data), "root:") {
				t.Fatalf("leaked %q", data)
			}
		})
	}
}

// Swapping the checked regular file for a FIFO must not block the helper in open(2).
func TestSwapToFIFOAfterTheTypeCheckDoesNotBlock(t *testing.T) {
	tr := newTree(t)
	tr.reader.hook = func(stage string) {
		if stage == "checked" {
			os.Remove(tr.p("etc/odoo/odoo.conf"))
			syscall.Mkfifo(tr.p("etc/odoo/odoo.conf"), 0o644)
		}
	}
	done := make(chan *Error, 1)
	go func() { _, err := tr.reader.read(tr.p("etc/odoo/odoo.conf")); done <- err }()
	select {
	case err := <-done:
		wantCode(t, "fifo swap", nil, err, CodeRefused)
	case <-time.After(5 * time.Second):
		t.Fatal("open blocked on a FIFO")
	}
}

// On a merged-/usr system /lib is a link to usr/lib: the canonical path of a vendor unit file is
// under /usr/lib, which the default patterns do not name.
func TestLinkedLeadingDirectoriesOfAPatternAreResolvedOnce(t *testing.T) {
	tr := newTree(t)
	tr.write("usr/lib/systemd/system/vendor.service", "[Unit]\n")
	tr.link("usr/lib", "lib")
	tr.link(tr.p("lib/systemd/system/vendor.service"), "etc/systemd/system/enabled.service") // an alias made by `systemctl enable`
	patterns := []string{tr.p("lib/systemd/system/*.service"), tr.p("etc/systemd/system/*.service"), tr.p("etc/odoo*/*.conf")}
	r := &fileReader{patterns: expandPatterns(patterns)}
	for _, p := range []string{"lib/systemd/system/vendor.service", "usr/lib/systemd/system/vendor.service", "etc/systemd/system/enabled.service"} {
		if _, err := r.read(tr.p(p)); err != nil {
			t.Errorf("%s: %v", p, err)
		}
	}
	if _, err := (&fileReader{patterns: patterns}).read(tr.p("lib/systemd/system/vendor.service")); err == nil {
		t.Error("without the expansion the vendor unit would be refused; the test no longer shows why it exists")
	}
	if _, err := r.read(tr.p("usr/lib/os-release")); err == nil {
		t.Error("the expansion allowed a file the pattern does not name")
	}
	if got := expandPatterns([]string{"/etc/odoo*/*.conf", "/nonexistent-dir/x/*.conf"}); len(got) != 2 {
		t.Errorf("patterns without a link to resolve must stay as they are: %q", got)
	}
}

func TestAMissingFileIsNotFoundOnlyWhereTheAllowListAllowsIt(t *testing.T) {
	tr := newTree(t)
	tr.link(tr.p("secret"), "etc/odoo2")
	_, err := tr.reader.read(tr.p("etc/odoo2/missing.conf")) // lexically allowed, resolves outside
	wantCode(t, "missing under a link that leaves the allow-list", nil, err, CodeRefused)
	_, err = tr.reader.read(tr.p("etc/odoo/missing.conf"))
	wantCode(t, "missing inside", nil, err, CodeNotFound)
	_, err = tr.reader.read(tr.p("nowhere/at/all.conf"))
	wantCode(t, "missing parent, outside", nil, err, CodeRefused)
	// A host without the directory at all (Caddy not installed) is "not found", not a denial.
	_, err = tr.reader.read(tr.p("etc/odoo-new/odoo.conf"))
	wantCode(t, "missing parent, inside", nil, err, CodeNotFound)
	// A dangling link must not reveal whether its target exists: refused, as if it pointed outside.
	tr.link(tr.p("secret/none"), "etc/odoo3")
	_, err = tr.reader.read(tr.p("etc/odoo3/odoo.conf"))
	wantCode(t, "missing under a dangling link", nil, err, CodeRefused)
	_, _, err = tr.lister().list(tr.p("etc/odoo-new"))
	wantCode(t, "missing directory, inside", nil, err, CodeNotFound)
}
