package helper

import (
	"context"
	"os"
	"strings"
	"syscall"
	"testing"
)

// dropInTree has systemd name `listed` for odoo.service; the drop-in folders are not on allow_paths.
func dropInTree(t *testing.T, listed ...string) (*tree, *Server) {
	tr := newTree(t)
	paths := make([]string, len(listed))
	for i, rel := range listed {
		paths[i] = tr.p(rel)
	}
	tr.write("units/odoo.service.d/pg.conf", "[Service]\nEnvironment=PGHOST=pg\n")
	tr.write("units/other.service.d/pg.conf", "[Service]\nEnvironment=OTHER=1\n")
	script := `[ "$6" = odoo.service ] || exit 3; echo 'DropInPaths=` + strings.Join(paths, " ") + `'`
	return tr, &Server{systemctl: fakeSystemctl(t, script)}
}

func readDropIn(s *Server, unit, path string) Response {
	return s.dispatch(context.Background(), Request{Type: TypeFileRead, Unit: unit, Path: path})
}

const named = "units/odoo.service.d/pg.conf"

func TestADropInThatSystemdNamesForTheUnitIsRead(t *testing.T) {
	for _, rel := range []string{named, "units/service.d/all.conf", "units/odoo.service.d/[1].conf"} {
		tr, s := dropInTree(t, "units/other.conf.d/first.conf", rel)
		if rel != named {
			tr.write(rel, "[Service]\nEnvironment=PGHOST=pg\n")
		}
		resp := readDropIn(s, "odoo.service", tr.p(rel))
		if !resp.OK || string(resp.Data) != "[Service]\nEnvironment=PGHOST=pg\n" {
			t.Errorf("%s: %+v", rel, resp)
		}
	}
}

func TestOnlyWhatSystemdNamesForTheUnitIsRead(t *testing.T) {
	tr, s := dropInTree(t, named)
	tr.write("units/odoo.service.d/unlisted.conf", "x")
	for what, c := range map[string]struct{ unit, path string }{
		"not named":                {"odoo.service", tr.p("units/odoo.service.d/unlisted.conf")},
		"another unit's":           {"odoo.service", tr.p("units/other.service.d/pg.conf")},
		"a secret":                 {"odoo.service", tr.p("secret/shadow.conf")},
		"named, but not this unit": {"other.service", tr.p(named)},
		"not a unit":               {"odoo.timer", tr.p(named)},
		"an option":                {"--all.service", tr.p(named)},
		"written in another way":   {"odoo.service", tr.u("units/odoo.service.d/../odoo.service.d/pg.conf")},
	} {
		if resp := readDropIn(s, c.unit, c.path); resp.OK || len(resp.Data) != 0 {
			t.Errorf("%s was read: %+v", what, resp)
		}
	}
}

// Named by systemd is not enough: the file itself must be what is read.
func TestADropInThatLeadsElsewhereOrIsNoSmallFileIsRefused(t *testing.T) {
	for what, c := range map[string]struct {
		rel, code string
		make      func(*tree, string)
	}{
		"a link out":            {"units/odoo.service.d/x.conf", CodeRefused, func(tr *tree, rel string) { tr.link(tr.p("secret/shadow.conf"), rel) }},
		"a link to another":     {"units/odoo.service.d/x.conf", CodeRefused, func(tr *tree, rel string) { tr.link(tr.p("units/other.service.d/pg.conf"), rel) }},
		"a linked folder":       {"units/linked.service.d/pg.conf", CodeRefused, func(tr *tree, _ string) { tr.link(tr.p("units/other.service.d"), "units/linked.service.d") }},
		"not a .conf":           {"units/odoo.service.d/notes", CodeRefused, func(tr *tree, rel string) { tr.write(rel, "x") }},
		"not in a .d folder":    {"secret/shadow.conf", CodeRefused, func(*tree, string) {}},
		"a FIFO":                {"units/odoo.service.d/f.conf", CodeRefused, func(tr *tree, rel string) { syscall.Mkfifo(tr.p(rel), 0o644) }},
		"a folder":              {"units/odoo.service.d/dir.conf", CodeRefused, func(tr *tree, rel string) { os.Mkdir(tr.p(rel), 0o755) }},
		"too large":             {"units/odoo.service.d/big.conf", CodeTooLarge, func(tr *tree, rel string) { tr.write(rel, strings.Repeat("a", MaxFileBytes+1)) }},
		"gone since the reload": {"units/odoo.service.d/gone.conf", CodeNotFound, func(*tree, string) {}},
	} {
		tr, s := dropInTree(t, c.rel)
		c.make(tr, c.rel)
		if resp := readDropIn(s, "odoo.service", tr.p(c.rel)); resp.OK || resp.Error != c.code {
			t.Errorf("%s: %+v, wanted %s", what, resp, c.code)
		}
	}
}

func TestADropInIsNotReadWhenSystemdCannotBeAsked(t *testing.T) {
	tr, s := dropInTree(t, named)
	s.systemctl = fakeSystemctl(t, "exit 1")
	if resp := readDropIn(s, "odoo.service", tr.p(named)); resp.OK || resp.Error != CodeUnavailable {
		t.Errorf("%+v", resp)
	}
}

// systemd names a package's drop-in below /lib, and on a merged system the file lies below /usr/lib.
func TestADropInBelowTheLinkedLibFolderIsRead(t *testing.T) {
	tr, s := dropInTree(t, "lib/odoo.service.d/pg.conf")
	tr.write("usr/lib/odoo.service.d/pg.conf", "[Service]\n")
	tr.link(tr.p("usr/lib"), "lib")
	s.libDir = tr.p("lib")
	if resp := readDropIn(s, "odoo.service", tr.p("lib/odoo.service.d/pg.conf")); !resp.OK {
		t.Errorf("%+v", resp)
	}
}
