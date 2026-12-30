package fetch

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// gitmodules writes the file of a repository and commits it beside the links.
func (r *repo) gitmodules(text string) {
	ok(r.t, os.WriteFile(r.work+"/.gitmodules", []byte(text), 0o644))
	r.git("add", ".gitmodules")
}

// A submodule inside a submodule is taken when the main repository has that repository itself. Its folder stays empty:
// the main one's own submodule, at its own commit, is what counts. A third level counts like the second.
func TestASubmoduleInASubmoduleThatTheMainRepositoryHasItself(t *testing.T) {
	g := newRig(t)
	main, tools, web, deep := newRepo(t, "main"), newRepo(t, "tools"), newRepo(t, "web"), newRepo(t, "deep")
	low := deep.commit("", map[string]string{"d": "deep"})
	// A relative address begins at the repository that names it.
	fromWeb := "../.." + strings.TrimPrefix(deep.bare, filepath.Dir(filepath.Dir(web.bare)))
	web.gitmodules(section("d", "deep", fromWeb))
	web.link("deep", low)
	middle := web.push("")
	tools.gitmodules(section("w", "lib/web", web.ssh()))
	tools.link("lib/web", strings.Repeat("a", 40)) // never fetched
	high := tools.push("")

	commit := func(with ...string) string {
		text := section("t", "tools", tools.ssh())
		links := map[string]string{"tools": high}
		for _, name := range with {
			of, at := web, middle
			if name == "deep" {
				of, at = deep, low
			}
			text += section(name, name, of.ssh())
			links[name] = at
		}
		main.git("rm", "-r", "-q", "--cached", "--ignore-unmatch", ".")
		main.gitmodules(text)
		for folder, at := range links {
			main.link(folder, at)
		}
		return main.push("")
	}
	g.allow(main.ssh(), tools.ssh(), web.ssh(), deep.ssh())
	if l := g.wantFailed(g.all(commit()), moduleInModule); l.Folder != "tools" || l.Inner != "lib/web" || !strings.HasSuffix(l.InnerName, "/web") {
		t.Errorf("it names %q, %q and %q", l.Folder, l.Inner, l.InnerName)
	}
	if l := g.wantFailed(g.all(commit("web")), moduleInModule); l.Folder != "web" || l.Inner != "deep" {
		t.Errorf("the third level: %q and %q", l.Folder, l.Inner)
	}
	whole := commit("web", "deep")
	g.wantReady(g.all(whole))
	code := g.config.Store + "/ready/" + whole + "/code"
	for _, folder := range []string{"tools/lib/web", "web/deep"} {
		if inside, err := os.ReadDir(code + "/" + folder); err != nil || len(inside) != 0 {
			t.Errorf("%s is not there and empty: %v %v", folder, inside, err)
		}
	}
}

// An address that cannot be read, or two sections for one folder, take nothing.
func TestASubmoduleInASubmoduleWithoutOneAddress(t *testing.T) {
	g := newRig(t)
	main, tools, web := newRepo(t, "main"), newRepo(t, "tools"), newRepo(t, "web")
	at := web.commit("", map[string]string{"a": "1"})
	g.allow(main.ssh(), tools.ssh(), web.ssh())
	two := section("a", "web", web.ssh()) + section("b", "web", web.ssh())
	for _, text := range []string{"", section("a", "web", "ext::sh -c x"), two} {
		tools.gitmodules(text)
		tools.link("web", at)
		inner := tools.push("")
		main.gitmodules(section("t", "tools", tools.ssh()) + section("w", "web", web.ssh()))
		main.link("tools", inner)
		main.link("web", at)
		if l := g.wantFailed(g.all(main.push("")), moduleInModule); l.InnerName != "" {
			t.Errorf("%q: it names %q", text, l.InnerName)
		}
	}
}

// Odoo Enterprise has a job of its own: adding it to the main repository would only be refused there.
func TestOdooEnterpriseInASubmodule(t *testing.T) {
	g := newRig(t)
	main, tools := newRepo(t, "main"), newRepo(t, "tools")
	tools.gitmodules(section("e", "enterprise", "git@github.com:odoo/enterprise.git"))
	tools.link("enterprise", strings.Repeat("a", 40))
	main.gitmodules(section("t", "tools", tools.ssh()))
	main.link("tools", tools.push(""))
	g.allow(main.ssh(), tools.ssh())
	if l := g.wantFailed(g.all(main.push("")), enterprise); l.Folder != "tools" {
		t.Errorf("it names %q", l.Folder)
	}
}
