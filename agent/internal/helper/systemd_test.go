package helper

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestSystemdArgsValidation(t *testing.T) {
	good := []struct {
		unit  string
		props []string
	}{
		{"ssh.service", []string{"ActiveState"}},
		{"odoo@17.service", []string{"ActiveState", "SubState", "MainPID"}},
		{"Foo_bar-baz.1.service", []string{"Id"}},
	}
	for _, g := range good {
		args, ok := systemdArgs(g.unit, g.props)
		if !ok {
			t.Errorf("%q should be allowed", g.unit)
			continue
		}
		want := []string{"--no-pager", "--no-ask-password", "show", "--property=" + strings.Join(g.props, ","), "--", g.unit}
		if strings.Join(args, "\x00") != strings.Join(want, "\x00") {
			t.Errorf("argv %q", args)
		}
	}
	badUnits := []string{
		"", ".service", "ssh", "ssh.socket", "ssh.service ", " ssh.service", "ssh.service\n", "a b.service",
		"-h.service", "--user.service", "../x.service", "a/b.service", "a;b.service", "a$(id).service",
		"a`id`.service", "a|b.service", "ssh.service.d", "SSH.SERVICE", strings.Repeat("a", 250) + ".service",
		"é.service", "a\x00.service", "*.service", "a&b.service",
	}
	for _, u := range badUnits {
		if _, ok := systemdArgs(u, []string{"ActiveState"}); ok {
			t.Errorf("unit %q should be refused", u)
		}
	}
	badProps := [][]string{
		nil, {}, {"ExecStart"}, {"Environment"}, {"EnvironmentFile"}, {"ActiveState", "ExecStart"},
		{"activestate"}, {"ActiveState,ExecStart"}, {"--all"}, {"ActiveState "}, {""},
		{"Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id", "Id"},
	}
	for _, p := range badProps {
		if _, ok := systemdArgs("ssh.service", p); ok {
			t.Errorf("properties %q should be refused", p)
		}
	}
}

// fakeSystemctl is a script that prints its arguments one per line, so the test sees the exact
// argv the helper used and that no shell reinterpreted anything.
func fakeSystemctl(t *testing.T, body string) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "systemctl")
	if err := os.WriteFile(p, []byte("#!/bin/sh\n"+body+"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestSystemdShowRunsOneArgvAndNoShell(t *testing.T) {
	sc := fakeSystemctl(t, `for a in "$@"; do echo "arg:$a"; done; echo "pwd-env:${HOME:-unset}"`)
	t.Setenv("HOME", "/should/not/leak")
	resp := systemdShow(context.Background(), sc, Request{Unit: "ssh.service", Properties: []string{"ActiveState", "SubState"}})
	if !resp.OK {
		t.Fatalf("%+v", resp)
	}
	want := "arg:--no-pager\narg:--no-ask-password\narg:show\narg:--property=ActiveState,SubState\narg:--\narg:ssh.service\npwd-env:unset\n"
	if string(resp.Data) != want {
		t.Fatalf("got %q", resp.Data)
	}
}

func TestSystemdShowRefusalNeverRunsTheProgram(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	sc := fakeSystemctl(t, "touch "+marker)
	for _, req := range []Request{
		{Unit: "x.service; touch " + marker, Properties: []string{"Id"}},
		{Unit: "ssh.service", Properties: []string{"ExecStart"}},
		{Unit: "-h.service", Properties: []string{"Id"}},
	} {
		if resp := systemdShow(context.Background(), sc, req); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%+v: %+v", req, resp)
		}
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("systemctl ran for a refused request")
	}
}

func TestSystemdShowOutputCapFailureAndTimeout(t *testing.T) {
	req := Request{Unit: "ssh.service", Properties: []string{"Id"}}
	big := fakeSystemctl(t, `head -c 100000 /dev/zero | tr '\0' x`)
	if resp := systemdShow(context.Background(), big, req); resp.OK || resp.Error != CodeTooLarge {
		t.Errorf("big: %+v", resp)
	}
	failing := fakeSystemctl(t, `echo secret-on-stderr >&2; exit 3`)
	resp := systemdShow(context.Background(), failing, req)
	if resp.OK || resp.Error != CodeUnavailable || strings.Contains(resp.Message, "secret") {
		t.Errorf("failing: %+v", resp)
	}
	slow := fakeSystemctl(t, `exec sleep 5`)
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	start := time.Now()
	if resp := systemdShow(ctx, slow, req); resp.OK || time.Since(start) > 3*time.Second {
		t.Errorf("slow: %+v after %v", resp, time.Since(start))
	}
}

const unitListing = `ssh.service                loaded    active   running OpenBSD Secure Shell server
odoo@17.service            loaded    failed   failed  Odoo 17
gone.service               not-found inactive dead    gone.service
ssh.socket                 loaded    active   running not a service
-h.service                 loaded    active   running a dash is no unit name
bad unit.service           loaded    active   running spaces make fields
evil.service               loaded    ACTIVE   running states are lower case
short.service              loaded    active
`

func TestSystemdListParsesOnlyServiceUnits(t *testing.T) {
	sc := fakeSystemctl(t, "cat <<'UNITS'\n"+unitListing+"UNITS")
	resp := systemdList(context.Background(), sc, Request{})
	if !resp.OK || resp.Count != 3 || resp.Truncated {
		t.Fatalf("%+v", resp)
	}
	var got []string
	for _, u := range resp.Units {
		got = append(got, u.Name+"/"+u.Load+"/"+u.Active+"/"+u.Sub)
	}
	if want := "ssh.service/loaded/active/running odoo@17.service/loaded/failed/failed gone.service/not-found/inactive/dead"; strings.Join(got, " ") != want {
		t.Fatalf("got %q", got)
	}
	if resp.Units[0].Description != "OpenBSD Secure Shell server" {
		t.Errorf("description %q", resp.Units[0].Description)
	}
}

func TestSystemdListTakesNoArgumentsAndRunsOneFixedArgv(t *testing.T) {
	marker := filepath.Join(t.TempDir(), "ran")
	sc := fakeSystemctl(t, "touch "+marker)
	for _, req := range []Request{
		{Unit: "ssh.socket"}, {Unit: "ssh.service"}, {Unit: "-h.service"}, {Path: "/etc"},
		{Properties: []string{"Id"}}, {Method: "GET"},
	} {
		if resp := systemdList(context.Background(), sc, req); resp.OK || resp.Error != CodeRefused {
			t.Errorf("%+v: %+v", req, resp)
		}
	}
	if _, err := os.Stat(marker); err == nil {
		t.Fatal("systemctl ran for a refused request")
	}
	if got := strings.Join(listArgs, " "); got != "--no-pager --no-ask-password --plain --no-legend --full --all --type=service list-units" {
		t.Errorf("argv %q", got)
	}
}

func TestSystemdListCapsCountAndOutput(t *testing.T) {
	many := fakeSystemctl(t, `i=0; while [ $i -lt 4100 ]; do echo "u$i.service loaded active running d"; i=$((i+1)); done`)
	resp := systemdList(context.Background(), many, Request{})
	if !resp.OK || len(resp.Units) != MaxListEntries || resp.Count != 4100 || !resp.Truncated {
		t.Fatalf("%d units, count %d, truncated %v", len(resp.Units), resp.Count, resp.Truncated)
	}
	big := fakeSystemctl(t, `head -c 2000000 /dev/zero | tr '\0' x`)
	if resp := systemdList(context.Background(), big, Request{}); resp.OK || resp.Error != CodeTooLarge {
		t.Errorf("big: %+v", resp)
	}
	failing := fakeSystemctl(t, `echo secret-on-stderr >&2; exit 3`)
	if resp := systemdList(context.Background(), failing, Request{}); resp.OK || resp.Error != CodeUnavailable || strings.Contains(resp.Message, "secret") {
		t.Errorf("failing: %+v", resp)
	}
}
