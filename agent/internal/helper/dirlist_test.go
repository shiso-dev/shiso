package helper

import (
	"context"
	"fmt"
	"os"
	"strings"
	"testing"
)

func (tr *tree) lister() *dirLister { return &dirLister{patterns: dirPatterns(tr.reader.patterns)} }

func (tr *tree) mkdir(rel string) {
	tr.t.Helper()
	if err := os.MkdirAll(tr.p(rel), 0o755); err != nil {
		tr.t.Fatal(err)
	}
}

func names(es []DirEntry) string {
	var n []string
	for _, e := range es {
		n = append(n, e.Name+":"+e.Type)
	}
	return strings.Join(n, " ")
}

func TestListAllowedDirectoryReturnsMetadataOnly(t *testing.T) {
	tr := newTree(t)
	tr.write("etc/odoo/a.conf", "0123456789")
	tr.mkdir("etc/odoo/addons")
	tr.link("a.conf", "etc/odoo/alias.conf")
	tr.link(tr.p("secret"), "etc/odoo/escape")
	es, count, err := tr.lister().list(tr.p("etc/odoo"))
	wantCode(t, "allowed", nil, err, "")
	if got := names(es); got != "a.conf:file addons:dir alias.conf:symlink escape:symlink odoo.conf:file" || count != 5 {
		t.Fatalf("got %q count %d", got, count)
	}
	if es[0].Size != 10 || es[0].Mtime == 0 || es[1].Size != 0 {
		t.Errorf("metadata: %+v", es[:2])
	}
	// a symlink in the listing is a name, never a way in
	if _, _, err := tr.lister().list(tr.p("etc/odoo/escape")); err == nil {
		t.Error("a symlink to a directory outside the list was followed")
	}
}

func TestListRefusals(t *testing.T) {
	tr := newTree(t)
	tr.link(tr.p("secret"), "etc/odoo-link") // matches etc/odoo* lexically, resolves outside
	cases := []struct{ name, path, code string }{
		{"outside the allow-list", tr.p("secret"), CodeRefused},
		{"a sibling directory", tr.p("etc/other"), CodeRefused},
		{"the parent of an allowed directory", tr.p("etc"), CodeRefused},
		{"the root", "/", CodeRefused},
		{"symlink escape", tr.p("etc/odoo-link"), CodeRefused},
		{"traversal", tr.u("etc/odoo/../other"), CodeRefused},
		{"traversal toward an allowed directory", tr.u("etc/odoo/../odoo"), CodeRefused},
		{"dot component", tr.u("etc/odoo/."), CodeRefused},
		{"double slash", tr.u("etc//odoo"), CodeRefused},
		{"trailing slash", tr.u("etc/odoo/"), CodeRefused},
		{"relative", "etc/odoo", CodeRefused},
		{"empty", "", CodeRefused},
		{"NUL byte", tr.p("etc/odoo") + "\x00", CodeRefused},
		{"too long", "/" + strings.Repeat("a", 5000), CodeRefused},
		{"a file", tr.p("etc/odoo/odoo.conf"), CodeRefused},
		{"missing, outside", tr.p("secret/none"), CodeRefused},
		{"missing, allowed", tr.p("etc/odoo-none"), CodeNotFound},
	}
	for _, c := range cases {
		es, _, err := tr.lister().list(c.path)
		if err == nil || err.Code != c.code || len(es) != 0 {
			t.Errorf("%s: %v %v", c.name, err, es)
		}
	}
	// outside the list, an existing and a missing directory get the same words
	_, _, a := tr.lister().list(tr.p("secret"))
	_, _, b := tr.lister().list(tr.p("secret-missing"))
	if a == nil || b == nil || *a != *b {
		t.Errorf("existence leaks: %v / %v", a, b)
	}
}

func TestOnlyFamiliesOfFilesMakeADirectoryListable(t *testing.T) {
	got := strings.Join(dirPatterns([]string{
		"/etc/odoo*/*.conf", "/etc/crontab", "/etc/caddy/Caddyfile", "/etc/nginx/sites-enabled/*",
		"/etc/letsencrypt/live/*/cert.pem", "/opt/acme/odoo/odoo/release.py",
	}), " ")
	if want := "/etc/odoo* /etc/nginx/sites-enabled /etc/letsencrypt/live/*"; got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
}

func TestOversizeListingIsCutAndCounted(t *testing.T) {
	tr := newTree(t)
	for i := 0; i < MaxListEntries+5; i++ {
		tr.write(fmt.Sprintf("etc/odoo/big/f%05d", i), "")
	}
	tr.reader.patterns = append(tr.reader.patterns, tr.p("etc/odoo/big/*"))
	es, count, err := tr.lister().list(tr.p("etc/odoo/big"))
	if err != nil || len(es) != MaxListEntries || count != MaxListEntries+5 || es[0].Name != "f00000" || es[MaxListEntries-1].Name != "f04095" {
		t.Fatalf("%d entries, count %d, %v", len(es), count, err)
	}
}

func TestListSwapAfterTheChecksIsRefused(t *testing.T) {
	cases := []struct{ name, stage, dir string }{
		{"directory swapped after resolving", "resolved", "etc/odoo"},
		{"directory swapped after the type check", "checked", "etc/odoo"},
		{"a parent swapped after the type check", "checked", "etc/systemd/system"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			tr := newTree(t)
			tr.write("etc/systemd/system/a.service", "")
			tr.write("secret/system/THE-SECRET-NAME", "")
			tr.write("secret/odoo/THE-SECRET-NAME", "")
			l := tr.lister()
			l.hook = func(stage string) {
				if stage != c.stage {
					return
				}
				if c.dir == "etc/odoo" {
					os.Rename(tr.p("etc/odoo"), tr.p("etc/odoo-moved"))
					os.Symlink(tr.p("secret/odoo"), tr.p("etc/odoo"))
				} else {
					os.Rename(tr.p("etc/systemd"), tr.p("etc/systemd-moved"))
					os.Symlink(tr.p("secret"), tr.p("etc/systemd"))
				}
			}
			es, _, err := l.list(tr.p(c.dir))
			if err == nil || len(es) != 0 {
				t.Fatalf("listed %s after the swap", names(es))
			}
		})
	}
}

func TestListDirThroughTheServerAndClient(t *testing.T) {
	tr := newTree(t)
	sock, _ := serve(t, tr, agentUID, nil)
	c, ctx := Client{Socket: sock}, context.Background()
	l, err := c.ListDir(ctx, tr.p("etc/odoo"))
	if err != nil || l.Count != 1 || l.Truncated || names(l.Entries) != "odoo.conf:file" {
		t.Fatalf("%+v %v", l, err)
	}
	for _, p := range []string{tr.p("secret"), tr.p("etc")} {
		if l, err = c.ListDir(ctx, p); err == nil || len(l.Entries) != 0 {
			t.Errorf("%s: %+v %v", p, l, err)
		}
	}
	if r := raw(t, sock, []byte(`{"type":"dir.list","unit":"x.service"}`)); r.OK {
		t.Errorf("no path: %+v", r)
	}
}
