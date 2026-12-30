package jobs

// Tests 40 and 41: the exception that only root on the server makes.

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"strings"
	"testing"
)

func (w *world) databases(answer, verb string, args ...string) (string, error) {
	var out bytes.Buffer
	err := w.s.databasesCommand(context.Background(), verb, args, strings.NewReader(answer+"\n"), &out)
	return out.String(), err
}

// excuse allows what is in the way of environment 41.
func (w *world) excuse() string {
	w.t.Helper()
	out, err := w.databases("yes", "allow", "--environment", "41", "--unit", odoo)
	if err != nil {
		w.t.Fatalf("%v\n%s", err, out)
	}
	return out
}

func accounting(w *world) {
	w.pg = `{"found":true,"strong":false,"databases":[["accounting",true,true],["prod",true,true]]}`
	w.about = map[string]string{"accounting": aboutOther}
}

func TestAnExceptionForDatabases(t *testing.T) {
	w := newWorld(t)
	accounting(w)
	w.refuses("no exception", "job allow databases --environment 41", argsOf())
	before := w.tree()
	if out, err := w.databases("no", "allow", "--environment", "41", "--unit", odoo); err == nil || w.tree() != before || !strings.Contains(out, `"accounting"`) {
		t.Fatalf("%v\n%s", err, out)
	}
	out := w.excuse()
	for _, want := range []string{`"accounting"`, "Whoever takes over SHISO can then read and change", "Type yes"} {
		if !strings.Contains(out, want) {
			t.Errorf("%q is not said:\n%s", want, out)
		}
	}
	if info, err := os.Lstat(w.s.at(reachPath(41))); err != nil || info.Mode().Perm() != 0o644 {
		t.Fatal(info, err)
	}
	if out := w.mustAllow(argsOf()); !strings.Contains(out, "SHARED") || !strings.Contains(out, `"accounting"`) {
		t.Errorf("an allowed database still needs a person with the code:\n%s", out)
	}
	w.refuses("without a person", "always needs a person", append(staging(), "--accept-rules"))
	if got := w.checked(); got["result"][0] != "checked" {
		t.Fatal(got)
	}
	// A new Odoo database needs nothing.
	w.pg = strings.Replace(w.pg, `["prod",true,true]`, `["prod",true,true],["zz",true,true]`, 1)
	if got := w.checked(); got["result"][0] != "checked" {
		t.Error("another Odoo's database:", got)
	}
	refused := func(what string, change func()) {
		t.Helper()
		saved := *w
		change()
		if got := w.checked(); got["result"][0] != "refused" {
			t.Errorf("%s: %v", what, got)
		}
		w.pg, w.about, w.logins, w.roles, w.units[odoo]["User"] = saved.pg, saved.about, saved.logins, saved.roles, "odoo"
	}
	refused("one more database", func() {
		w.pg = `{"found":true,"strong":false,"databases":[["accounting",true,true],["payroll",true,true],["prod",true,true]]}`
		w.about = map[string]string{"accounting": aboutOther, "payroll": aboutOther}
	})
	refused("another role", func() {
		w.logins = map[string]string{"/run/postgresql": loginsOf(trustForAll)}
		w.roles = map[string]string{"/run/postgresql clientb": reachesElse, "/run/postgresql acme": noDatabases, "/run/postgresql postgres": noDatabases}
		w.about = map[string]string{"accounting": aboutOther, "else": aboutOther}
	})
	refused("became a superuser", func() { w.pg = strings.Replace(w.pg, `"strong":false`, `"strong":true,"super":true`, 1) })
}

// The yes for a superuser covers that whole PostgreSQL, now and later, and says so. Another PostgreSQL is not covered.
func TestAnExceptionForASuperuser(t *testing.T) {
	w := newWorld(t)
	w.pg = superuser
	if out := w.excuse(); !strings.Contains(out, "that whole PostgreSQL, now and later") || !strings.Contains(out, "superuser") {
		t.Error(out)
	}
	w.mustAllow(argsOf())
	w.pg = `{"found":true,"strong":true,"super":true,"databases":[["new",true,false],["prod",true,true]]}`
	w.about = map[string]string{"new": aboutOther}
	if got := w.checked(); got["result"][0] != "checked" {
		t.Error(got)
	}
	w.second(peerForAll)
	w.logins["/run/postgresql"] = loginsOf(peerForAll)
	w.roles = map[string]string{pg5433 + " odoo": superuser}
	if got := w.checked(); got["result"][0] != "refused" {
		t.Error("a second PostgreSQL:", got)
	}
}

// The file counts for one environment, one service and its user, and only as the command writes it.
func TestAnExceptionThatDoesNotCount(t *testing.T) {
	for what, change := range map[string]func(*world, string) string{
		"another environment": func(_ *world, s string) string { return strings.Replace(s, `"environment":41`, `"environment":42`, 1) },
		"another service":     func(_ *world, s string) string { return strings.Replace(s, odoo, "odoo-18.service", 1) },
		"another user":        func(_ *world, s string) string { return strings.Replace(s, `"user":"odoo"`, `"user":"other"`, 1) },
		"another version":     func(_ *world, s string) string { return strings.Replace(s, `"version":1`, `"version":2`, 1) },
		"one field more":      func(_ *world, s string) string { return strings.Replace(s, `{`, `{"all":true,`, 1) },
	} {
		w := newWorld(t)
		accounting(w)
		w.excuse()
		w.write(reachPath(41), change(w, w.read(reachPath(41))))
		if _, err := w.allow("yes", argsOf()); err == nil {
			t.Error(what)
		}
		if _, err := w.databases("yes", "remove", "--environment", "41"); err != nil {
			t.Error(what, err)
		}
		if _, err := os.Lstat(w.s.at(reachPath(41))); err == nil {
			t.Error(what, "the file stayed")
		}
	}
	w := newWorld(t)
	accounting(w)
	w.excuse()
	os.Chmod(w.s.at(reachPath(41)), 0o666)
	w.refuses("others can write it", "reach-41.json", argsOf())
}

func TestTheCommandForAnException(t *testing.T) {
	w := newWorld(t)
	if out, err := w.databases("yes", "allow", "--environment", "41", "--unit", odoo); err != nil || !strings.Contains(out, "Nothing is in the way") {
		t.Errorf("%v\n%s", err, out)
	}
	for _, args := range [][]string{{}, {"--environment", "0"}, {"--environment", "41"}, {"--environment", "41", "--unit", "../x.service"}, {"--environment", "41", "x"}} {
		if _, err := w.databases("yes", "allow", args...); err == nil {
			t.Error(args)
		}
	}
	// An environment that is set up needs no --unit, and its removal keeps the exception.
	w.mustAllow(argsOf())
	accounting(w)
	if out, err := w.databases("yes", "allow", "--environment", "41"); err != nil || !strings.Contains(out, "accounting") {
		t.Fatalf("%v\n%s", err, out)
	}
	var out bytes.Buffer
	if err := w.s.removeDeploy(context.Background(), []string{"--name", "acme-prod"}, strings.NewReader("yes\n"), &out); err != nil {
		t.Fatal(err, out.String())
	}
	if _, err := os.Lstat(w.s.at(reachPath(41))); err != nil {
		t.Error(err)
	}
	// The line that keeps Odoo closed does not stay because of an exception.
	if strings.Contains(w.read(dropIn17), "Condition") {
		t.Error(w.read(dropIn17))
	}
	// No yes for the server, no exception.
	w = newWorld(t)
	accounting(w)
	os.Remove(w.s.at(yesPath))
	if _, err := w.databases("yes", "allow", "--environment", "41", "--unit", odoo); err == nil || !strings.Contains(err.Error(), "job allow server") {
		t.Error(err)
	}
}

// Deploys are allowed from SHISO only; removing them is still typed.
func TestAllowDeployIsNotTyped(t *testing.T) {
	err := Command(context.Background(), append([]string{"allow", "deploy"}, argsOf()...), strings.NewReader("yes\n"), &bytes.Buffer{})
	if err == nil || err.Error() != usage || strings.Contains(usage, "allow deploy") || !strings.Contains(usage, "remove backup|deploy") {
		t.Error(err)
	}
}

// More than can be named cannot be read by anybody before he says yes, so no exception covers it.
func TestNoExceptionForMoreThanCanBeNamed(t *testing.T) {
	var doors []string
	for i := range openMax + 2 {
		doors = append(doors, fmt.Sprintf(`["x%02d",true,true]`, i))
	}
	w := newWorld(t)
	w.doors(strings.Join(doors, ","))
	w.rest = open
	before := w.tree()
	out, err := w.databases("yes", "allow", "--environment", "41", "--unit", odoo)
	if err == nil || !strings.Contains(err.Error(), "more databases than") || strings.Contains(out, "Type yes") || w.tree() != before {
		t.Errorf("%v\n%s", err, out)
	}
}

// Test 41: the exception ends with the yes for the server.
func TestAnExceptionEndsWithTheYesForTheServer(t *testing.T) {
	w := newWorld(t)
	accounting(w)
	w.excuse()
	var out bytes.Buffer
	if err := w.s.removeServer(context.Background(), strings.NewReader("yes\n"), &out); err != nil {
		t.Fatal(err, out.String())
	}
	if _, err := os.Lstat(w.s.at(reachPath(41))); err == nil {
		t.Error("the file stayed")
	}
}
