package jobs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"regexp"
	"strconv"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

// What somebody is told to paste holds printable ASCII only, and a name in it is spelled in plain letters.
func TestWhatIsPastedIsPlainASCII(t *testing.T) {
	w := newWorld(t)
	w.doors(`["else",true,true]`)
	w.inside = map[string]string{"else": `{"create":true,"tables":0,"owner":"a\"; é","lines":"REVOKE CREATE ON SCHEMA \"é\" FROM PUBLIC;","names":["é"]}`}
	out := w.mustAllow(argsOf())
	if strings.Contains(out, "REVOKE") || strings.Contains(out, `a\"`) || strings.Contains(out, `a";`) || !strings.Contains(out, "No lines are given") ||
		!strings.Contains(out, `is called "a\u0022\u003b \u00e9"`) {
		t.Errorf("%s", out)
	}
	for _, call := range w.calls {
		if strings.HasPrefix(call, "psql ") && !strings.Contains(call, "-c client_encoding=UTF8") {
			t.Errorf("asked without it: %s", call)
		}
	}
	for _, lines := range []string{"REVOKE é;", "REVOKE a;\tb", "-- x\nREVOKE é;", "x\u202ey"} {
		if got := linesFor([]reached{{lines: lines}, {lines: "REVOKE b;"}}); got != "REVOKE b;" {
			t.Errorf("%q", got)
		}
	}
	if u := good(); u.check() != nil || !pasteable(strings.ReplaceAll(u.loginHint(), "\n", "")) {
		t.Errorf("%q", u.loginHint())
	}
	u := good()
	u.Database = "é"
	if u.check() == nil {
		t.Error("a name that no line may hold")
	}
}

// The groups that only the unit of an Odoo gives count when asking who can write units.
func TestAGroupThatOnlyTheUnitGives(t *testing.T) {
	gid := strconv.Itoa(os.Getgid())
	for what, c := range map[string][2]string{
		"by name": {"SupplementaryGroups", "video staff"}, "by number": {"SupplementaryGroups", gid},
		"as main group": {"Group", "staff"}, "main group by number": {"Group", gid},
	} {
		w := newWorld(t)
		w.groups = map[string]string{"staff": gid, "video": "44", gid: gid}
		w.units[odoo][c[0]] = c[1]
		w.write("/etc/systemd/system/other.service", "[Service]\n")
		os.Chmod(w.s.at("/etc/systemd/system/other.service"), 0o664)
		w.refuses(what, "other.service", argsOf())
	}
}

// A PostgreSQL that listens but whose socket is not to be found is said, once, without a path.
func TestASocketThatCannotBeFound(t *testing.T) {
	w := newWorld(t)
	all := "x\n" + unixSocket("/run/postgresql/.s.PGSQL.5432")
	for port := 5900; port < 5950; port++ {
		all += unixSocket(fmt.Sprintf("/run/gone/.s.PGSQL.%d", port))
	}
	w.write("/proc/net/unix", all)
	out := w.mustAllow(argsOf())
	if strings.Count(out, "cannot be found here") != 1 || !strings.Contains(out, "port 5900, 5901") || !strings.Contains(out, "5909 and others whose") || strings.Contains(out, "5949") || strings.Contains(out, "/run/gone") {
		t.Errorf("%s", out)
	}
	w.refuses("without a person", "cannot be found here", staging())
}

// What a yes covers where nobody can look is more than what stands there, and the sentence says so.
func TestWhatTheYesCoversWhereNobodyCanLook(t *testing.T) {
	w := newWorld(t)
	w.rules(peerForAll, rule("/^c", "trust"))
	out, _ := w.databases("no", "allow", "--environment", "41", "--unit", odoo)
	if !strings.Contains(out, "your yes covers whatever") || strings.Contains(out, "one more database") {
		t.Errorf("%s", out)
	}
}

// A new yes for the server ends a setup that holds the lock.
func TestAllowServerEndsTheSetupThatRuns(t *testing.T) {
	w := newWorld(t)
	if out, err := w.allowServer("yes\n", "--approval-key", signerA, "--backup-folder", "/srv/backups"); err != nil {
		t.Fatal(err, out)
	}
	w.s.patience = 500 * time.Millisecond
	held, err := w.s.openLock()
	if err != nil {
		t.Fatal(err)
	}
	defer held.Close()
	if err := unix.Flock(int(held.Fd()), unix.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	run := w.s.run
	w.s.run = func(ctx context.Context, uid int, name string, args ...string) (string, error) {
		if name == "systemctl" && args[0] == "stop" && args[len(args)-1] == setupName+".service" {
			unix.Flock(int(held.Fd()), unix.LOCK_UN)
		}
		return run(ctx, uid, name, args...)
	}
	if out, err := w.allowServer("yes\n", "--approval-key", signerB); err != nil {
		t.Errorf("%v\n%s", err, out)
	}
}

// The name of an Odoo's user and its number belong together.
func TestTwoNamesWithOneNumber(t *testing.T) {
	w := newWorld(t)
	w.users["alias"] = "4041 alias"
	w.refuses("shares its number", "alias", argsOf())
}

// A link to a release has to be of a deploy that this agent made.
func TestAReleaseThatNoDeployOfOursMade(t *testing.T) {
	w := newWorld(t)
	w.write("/opt/shiso/envs/41/releases/old/x", "")
	if err := os.Symlink("releases/old", w.s.at("/opt/shiso/envs/41/current")); err != nil {
		t.Fatal(err)
	}
	w.refuses("a link of an earlier SHISO", "sudo rm /opt/shiso/envs/41/current", argsOf())
	os.Remove(w.s.at("/opt/shiso/envs/41/current"))
	os.RemoveAll(w.s.at("/opt/shiso/envs/41/releases")) // without a state they are an earlier SHISO's too
	w.mustAllow(argsOf())
}

func TestNoFolderAboveThoseOfSHISO(t *testing.T) {
	if checkBackups("/") == nil {
		t.Error("/ as the folder of all backups")
	}
	for _, at := range []string{"/var", "/var/lib", "/etc", "/usr/local", "/run"} {
		if outsideOurs("--backup-folder", at) == nil {
			t.Errorf("%s as the folder of all backups", at)
		}
	}
	for _, at := range []string{"/var/backups/shiso", "/var/lib/shiso-backups", "/srv/backups", "/mnt/b"} {
		if err := outsideOurs("--backup-folder", at); err != nil {
			t.Error(err)
		}
	}
}

// The code of a restore test is never a folder that holds one of SHISO's.
func TestTheCodeOfARestoreTestHoldsNothingOfSHISO(t *testing.T) {
	var u restoreUnit
	u.Environment = "41"
	if err := here.checkCode(u, "/usr/local/bin", nil); err == nil || !strings.Contains(err.Error(), "shiso") {
		t.Errorf("%v", err)
	}
}

func TestAnExceptionThatStaysIsSaid(t *testing.T) {
	w := newWorld(t)
	w.mustAllow(argsOf())
	accounting(w)
	w.excuse()
	const back = "sudo shiso-agent job remove databases --environment 41"
	was := here
	defer func() { here = was }()
	here = w.s
	var listed, removed bytes.Buffer
	if err := list(&listed); err != nil || !strings.Contains(listed.String(), back) {
		t.Errorf("%v\n%s", err, listed.String())
	}
	if err := w.s.removeDeploy(t.Context(), []string{"--name", "acme-prod"}, strings.NewReader("yes\n"), &removed); err != nil || !strings.Contains(removed.String(), back) {
		t.Errorf("%v\n%s", err, removed.String())
	}
}

// SHISO knows a refusal by its words, so the same file holds them for its tests.
func TestTheRefusalThatSHISOKnows(t *testing.T) {
	raw, err := os.ReadFile("../../../docs/protocol/vectors/beyond-odoo.json")
	if err != nil {
		t.Fatal(err)
	}
	var v struct{ Refusal string }
	if err := json.Unmarshal(raw, &v); err != nil || v.Refusal == "" {
		t.Fatal(err)
	}
	want := strings.NewReplacer("{found}", "a; b", "{environment}", "41").Replace(v.Refusal)
	if got := (unreachable{List{Environment: 41}, []reached{{text: "a"}, {text: "b"}}}).Error(); got != want {
		t.Errorf("%q, the vector says %q", got, want)
	}
}

// The two databases that PostgreSQL makes, empty and open to all, are shown with what that means and the lines that
// close them. With something in one it is refused.
func TestTheWarningForAnOpenPostgresAndTemplate1(t *testing.T) {
	const means = "Code that is deployed here could leave objects in it, and what is in template1 is copied into every new database."
	w := newWorld(t)
	w.doors(`["postgres",true,true],["template1",true,true]`)
	open := `{"create":true,"tables":0,"lines":"REVOKE CREATE ON SCHEMA public FROM PUBLIC;"}`
	w.inside = map[string]string{"postgres": open, "template1": open}
	w.about = map[string]string{"postgres": aboutEmpty, "template1": aboutEmpty}
	out := w.mustAllow(argsOf())
	if strings.Count(out, means) != 2 || strings.Count(out, "REVOKE CREATE ON SCHEMA public FROM PUBLIC;") != 2 ||
		!strings.Contains(out, `database "postgres"`) || !strings.Contains(out, `database "template1"`) {
		t.Errorf("%s", out)
	}
	for _, name := range []string{"postgres", "template1"} {
		w.about = map[string]string{"postgres": aboutEmpty, "template1": aboutEmpty, name: aboutOther}
		w.refuses(name+" is not empty", "no database of an Odoo's", argsOf())
	}
}

// Whoever pastes the whole printed block gets every command: what is no command is a comment, and each database is
// connected to before its lines.
func TestTheCommandsStandOnLinesOfTheirOwn(t *testing.T) {
	line := regexp.MustCompile(`^    (-- .*|\\(connect "dbname='.*'"|set here false|if :here|else|endif|echo not connected to this database, nothing changed) \\\\|SELECT .* AS here \\gset \\\\|BEGIN;|COMMIT;|(REVOKE|GRANT) .*;)$`)
	w := newWorld(t)
	w.doors(`["else",true,true],["postgres",true,true],["template1",true,true],["o d.b",true,true]`)
	open := `{"create":true,"tables":2,"owner":"a b","lines":"REVOKE CREATE ON SCHEMA public FROM PUBLIC;"}`
	w.inside = map[string]string{"else": open, "postgres": open, "template1": open, "o d.b": open}
	w.about = map[string]string{"else": aboutOther, "postgres": aboutEmpty, "template1": aboutEmpty, "o d.b": aboutOdoo}
	refusal, _ := w.databases("no", "allow", "--environment", "41", "--unit", odoo)
	w.about["else"] = aboutOdoo
	for what, out := range map[string]string{"allow databases": refusal, "allow deploy": w.mustAllow(argsOf())} {
		printed := 0
		for _, l := range strings.Split(out, "\n") {
			if strings.HasPrefix(l, "    ") {
				printed++
				if !line.MatchString(l) {
					t.Errorf("%s: %q", what, l)
				}
			}
		}
		names := []string{"else", "postgres", "template1"}
		if what == "allow databases" { // only what refuses is listed there
			names = names[:1]
		}
		for _, name := range names {
			if !strings.Contains(out, "    \\connect \"dbname='"+name+"' ") {
				t.Errorf("%s: %s\n%s", what, name, out)
			}
		}
		if what == "allow deploy" && !strings.Contains(out, `    \connect "dbname='o d.b' `) {
			t.Errorf("%s:\n%s", what, out)
		}
		if printed == 0 || !strings.Contains(out, `    -- number-`) {
			t.Errorf("%s:\n%s", what, out)
		}
	}
}

// The groups of every service of this user count, not those of the Odoo alone.
func TestAGroupThatAnotherServiceOfTheUserGives(t *testing.T) {
	gid := strconv.Itoa(os.Getgid())
	for _, args := range [][]string{argsOf(), argsOf("--also", "helper.service")} {
		w := newWorld(t)
		w.groups = map[string]string{gid: gid}
		w.service("helper.service", "odoo", "/usr/bin/x")
		w.units["helper.service"]["SupplementaryGroups"] = gid
		w.write("/etc/systemd/system/other.service", "[Service]\n")
		os.Chmod(w.s.at("/etc/systemd/system/other.service"), 0o664)
		w.refuses("a group of another service", "other.service", args)
	}
}

// The line that connects holds the name too: a name that is no single plain line gives no lines at all, whatever the
// commands say.
func TestANameThatIsNoLineGivesNoLines(t *testing.T) {
	const name = "a\nb"
	w := newWorld(t)
	w.doors(`["a\nb",true,true]`)
	w.inside = map[string]string{name: `{"create":true,"tables":0,"owner":"c","lines":"REVOKE CREATE ON SCHEMA public FROM PUBLIC;"}`}
	w.about = map[string]string{name: aboutOdoo}
	out := w.mustAllow(argsOf())
	if strings.Contains(out, `\connect`) || !strings.Contains(out, "No lines are given for it") {
		t.Errorf("%s", out)
	}
}
