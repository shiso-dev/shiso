package jobs

// The fetch job of an environment: what `job allow deploy` makes for it, what takes it away, and which list it reads.

import (
	"bytes"
	"context"
	"io"
	"os"
	"slices"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
)

const (
	fetchUnit41  = "shiso-job-fetch-e41.service"
	fetchFile41  = "/etc/systemd/system/" + fetchUnit41
	fetchStore41 = "/var/lib/shiso-jobs/fetch/e41"
	fetchAsked41 = "/var/lib/shiso-jobs/shiso-job-fetch-e41"
	fetchUser41  = "shiso-fetch-41"
)

func allowedWorld(t *testing.T) *world {
	t.Helper()
	w := readyWorld(t)
	if out, err := w.allow("yes", argsOf()); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	return w
}

func (w *world) mode(path string) os.FileMode {
	info, err := os.Lstat(w.s.at(path))
	if err != nil {
		return 0
	}
	return info.Mode().Perm()
}

func TestAllowDeployMakesTheFetchJob(t *testing.T) {
	w := allowedWorld(t)
	if _, there := w.users[fetchUser41]; !there {
		t.Fatalf("no user: %v", w.users)
	}
	if store, asked := w.mode(fetchStore41), w.mode(fetchAsked41); store != 0o700 || asked != 0o750 {
		t.Errorf("modes %o %o", store, asked)
	}
	unit := w.read(fetchFile41)
	for _, line := range []string{"User=" + fetchUser41, "ExecStart=/usr/local/bin/shiso-agent job run fetch --environment 41 --name acme-prod --agent shiso-agent",
		"KillMode=control-group", "RuntimeMaxSec=2h", "TimeoutStopSec=60", "LimitCORE=0", "MemoryMax=2G", "MemorySwapMax=0", "NoNewPrivileges=yes",
		"NoExecPaths=/ /usr/local /var/tmp " + fetchStore41, "ProtectHome=yes", "TemporaryFileSystem=/run:ro /var:ro", "BindPaths=" + fetchStore41, "BindReadOnlyPaths=" + fetchAsked41,
		"BindReadOnlyPaths=-/run/systemd/resolve -/run/resolvconf -/run/NetworkManager", "-/etc/odoo/odoo.conf", "SystemCallFilter=~io_uring_setup io_uring_enter io_uring_register"} {
		if !strings.Contains(unit, line) {
			t.Errorf("the unit lacks %q", line)
		}
	}
	for _, line := range []string{"PrivateNetwork", "IPAddressDeny", "[Install]", "Slice="} {
		if strings.Contains(unit, line) {
			t.Errorf("the unit has %q", line)
		}
	}
	conf := w.read("/etc/shiso-agent/helper.toml")
	if strings.Count(conf, `"`+fetchUnit41+`"`) != 2 { // to start, and to read its journal
		t.Errorf("helper.toml: %s", conf)
	}
	if slices.ContainsFunc(w.calls, func(c string) bool {
		return strings.HasPrefix(c, "systemctl enable") && strings.Contains(c, fetchUnit41)
	}) {
		t.Error("the fetch unit starts with the server")
	}
	// A second run changes nothing.
	out, err := w.allow("", argsOf())
	if err != nil || !strings.Contains(out, "nothing changes") {
		t.Errorf("%v\n%s", err, out)
	}
}

func TestAStoreThatIsNotAsItShouldBeIsPutRight(t *testing.T) {
	for _, folder := range []string{fetchStore41, fetchAsked41} {
		w := allowedWorld(t)
		was := w.mode(folder)
		if was == 0 {
			t.Fatal("not there:", folder)
		}
		os.Chmod(w.s.at(folder), 0o755)
		if out, err := w.allow("yes", argsOf()); err != nil || w.mode(folder) != was {
			t.Errorf("%s: %v, mode %o\n%s", folder, err, w.mode(folder), out)
		}
	}
}

func TestAUserThatSHISODidNotMakeIsNotTaken(t *testing.T) {
	w := readyWorld(t)
	w.users[fetchUser41] = "4050 " + fetchUser41
	out, err := w.allow("yes", argsOf())
	if err == nil || !strings.Contains(err.Error(), fetchUser41) || w.read(fetchFile41) != "" {
		t.Errorf("%v\n%s", err, out)
	}
}

func TestNothingIsChangedWhileAFetchRuns(t *testing.T) {
	w := allowedWorld(t)
	w.service(fetchUnit41, fetchUser41, "/usr/local/bin/shiso-agent job run fetch")
	os.Chmod(w.s.at(fetchStore41), 0o755)
	for _, verb := range []func() (string, error){func() (string, error) { return w.allow("yes", argsOf()) }, w.removes} {
		if _, err := verb(); err == nil || !strings.Contains(err.Error(), "shiso-job-fetch-e41") {
			t.Errorf("%v", err)
		}
	}
}

func (w *world) removes() (string, error) {
	var out bytes.Buffer
	err := w.s.removeDeploy(context.Background(), []string{"--name", "acme-prod"}, strings.NewReader("yes\n"), &out)
	return out.String(), err
}

func TestWithoutItsProgramsNothingIsAllowed(t *testing.T) {
	w := readyWorld(t)
	w.s.missing = func() []string { return []string{"git", "ssh"} }
	out, err := w.allow("yes", argsOf())
	if err == nil || !strings.Contains(err.Error(), "git, ssh") || !strings.Contains(onTerminal(err), "apt-get install -y git openssh-client ca-certificates") || w.read(fetchFile41) != "" {
		t.Errorf("%v\n%s", err, out)
	}
	seen := w.looks(deploys())
	if said := result(seen); !strings.HasPrefix(said, "refused") || strings.Contains(said, "apt-get") {
		t.Errorf("a line to paste in the answer: %s", said)
	}
}

func (w *world) fetchGone(t *testing.T) {
	t.Helper()
	for _, path := range []string{fetchFile41, fetchStore41, fetchAsked41} {
		if _, err := os.Lstat(w.s.at(path)); err == nil {
			t.Errorf("%s is still there", path)
		}
	}
	if _, there := w.users[fetchUser41]; there {
		t.Error("the user is still there")
	}
	if strings.Contains(w.read("/etc/shiso-agent/helper.toml"), fetchUnit41) {
		t.Error("helper.toml still names the unit")
	}
}

func TestRemovingDeploysTakesTheFetchJobAway(t *testing.T) {
	w := allowedWorld(t)
	w.write(fetchStore41+"/copies/x", "code")
	w.write("/opt/shiso/envs/41/releases/r1/release.json", "{}")
	if out, err := w.removes(); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	w.fetchGone(t)
	if w.read("/opt/shiso/envs/41/releases/r1/release.json") == "" {
		t.Error("a release went too")
	}
}

func TestTheRemovalOfTheServerTakesAFetchJobWithoutADeploy(t *testing.T) {
	w := allowedWorld(t)
	if w.read(fetchFile41) == "" {
		t.Fatal("there is no fetch unit to take away")
	}
	for _, path := range []string{unit41, list41} {
		os.Remove(w.s.at(path))
	}
	var out bytes.Buffer
	if err := w.s.removeServer(context.Background(), strings.NewReader("yes\n"), &out); err != nil {
		t.Fatalf("%v\n%s", err, out.String())
	}
	if !strings.Contains(out.String(), "The fetch jobs, their users and the code that they fetched are removed; other users and groups stay.") {
		t.Errorf("the administrator is not told what goes:\n%s", out.String())
	}
	w.fetchGone(t)
}

// checkFolder asks `here`, so this test does too.
func TestAJobWithoutABackupFolderHoldsNone(t *testing.T) {
	w := allowedWorld(t)
	defer func(was server) { here = was }(here)
	here = w.s
	u := backupUnit{Name: "acme", Folder: "/var/backups/shiso/acme", FilesRoot: "/var/lib/odoo", Filestore: "filestore"}
	if err := checkFolder(u, "1", "1"); err != nil {
		t.Error(err)
	}
}

func TestTheFetchJobReadsTheListOfItsEnvironment(t *testing.T) {
	w := allowedWorld(t)
	got, err := serverList{w.s, "acme-prod", 41}.Allowed()
	want := fetch.Allowed{Environment: 41, Repository: "git@git.example.com:acme/odoo.git", HostKeys: []string{hostKey}}
	if err != nil || got.Repository == "" || got.Environment != want.Environment || !slices.Equal(got.HostKeys, want.HostKeys) {
		t.Errorf("%v: %+v", err, got)
	}
	if _, err := (serverList{w.s, "acme-prod", 42}).Allowed(); err == nil {
		t.Error("the list of another environment")
	}
	if _, err := (serverList{w.s, "none", 41}).Allowed(); err == nil {
		t.Error("no list")
	}
	os.Chmod(w.s.at(list41), 0o666)
	if _, err := (serverList{w.s, "acme-prod", 41}).Allowed(); err == nil {
		t.Error("a list that others can write")
	}
}

func TestAddressesOfTheListAreAsTheFetchJobReadsThem(t *testing.T) {
	for what, change := range map[string]func(*List){
		"ssh without a user":           func(l *List) { l.Repository = "ssh://git.example.com/acme/odoo.git" },
		"a port that is none":          func(l *List) { l.Repository = "ssh://git@git.example.com:0/acme/odoo.git" },
		"one repository written twice": func(l *List) { l.Submodules = []string{"ssh://git@git.example.com/acme/odoo"} },
	} {
		l := List{Version: 1, Name: "a", Environment: 41, Kind: "staging", Service: "systemd:odoo.service", Also: []string{}, HostKeys: []string{},
			Repository: "git@git.example.com:acme/odoo.git", Submodules: []string{}}
		if err := l.checkArguments(); err != nil {
			t.Fatal(err)
		}
		change(&l)
		if l.checkArguments() == nil {
			t.Error(what, "was taken")
		}
	}
}

func TestNoFetchIsAllowedByItsOwnCommand(t *testing.T) {
	t.Setenv("PATH", os.Getenv("PATH")) // Command sets it
	for _, verb := range []string{"allow", "remove"} {
		if err := Command(context.Background(), []string{verb, "fetch"}, strings.NewReader(""), io.Discard); err == nil || err.Error() != usage {
			t.Errorf("job %s fetch: %v", verb, err)
		}
	}
}
