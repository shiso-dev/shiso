package transfer

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestTheLoginIsInNoOutputArgumentOrFile(t *testing.T) {
	r := newRig(t)
	r.wants("tested", "", "")
	seen, err := os.ReadFile(r.restic)
	if err != nil {
		t.Fatal(err)
	}
	args, env, _ := strings.Cut(string(seen), "---")
	for _, planted := range []string{keyID, secretKey} {
		if strings.Contains(args, planted) {
			t.Fatalf("the login is an argument of restic: %s", args)
		}
		if !strings.Contains(env, planted) {
			t.Fatalf("restic did not get the login")
		}
	}
	files, _ := filepath.Glob(filepath.Join(r.job.Requests, "*"))
	for _, f := range files {
		if text, _ := os.ReadFile(f); strings.Contains(string(text), secretKey) || strings.Contains(string(text), keyID) {
			t.Fatalf("the login is in %s", f)
		}
	}
}

func TestResticsEnvironmentIsMadeFromNothing(t *testing.T) {
	t.Setenv("PLANTED_PARENT", "x")
	t.Setenv("NO_PROXY", "example.com")
	r := newRig(t)
	r.wants("tested", "", "")
	seen, _ := os.ReadFile(r.restic)
	for _, not := range []string{"PLANTED_PARENT", "NO_PROXY"} {
		if strings.Contains(string(seen), not) {
			t.Fatalf("restic got %s", not)
		}
	}
	for _, want := range []string{"HTTPS_PROXY=http://127.0.0.1:", "s3:https://example.com/backups/odoo/shiso-test-", "s3.bucket-lookup=path", "--no-cache", "cat config"} {
		if !strings.Contains(string(seen), want) {
			t.Fatalf("restic did not get %q: %s", want, seen)
		}
	}
}

// A storage can put the login where its error word belongs, or into any other part of its answer.
func TestWhatAStorageEchoesStaysOnTheServer(t *testing.T) {
	for _, echo := range []string{keyID, secretKey, "SomethingNew"} {
		r := newRig(t)
		r.store.answer = func(w http.ResponseWriter, _ *http.Request) bool {
			w.Header().Set("x-amz-version-id", echo)
			w.WriteHeader(403)
			io.WriteString(w, "<Error><Code>"+echo+"</Code><Message>"+secretKey+"</Message></Error>")
			return true
		}
		r.wants("failed", "storage", "http_403")
	}
}

func TestTheStoragesKnownCodesAreSaid(t *testing.T) {
	for code, said := range map[string]string{"AccessDenied": "login_refused", "InvalidAccessKeyId": "login_refused", "NoSuchBucket": "no_bucket", "QuotaExceeded": "full", "RequestTimeTooSkewed": "clock"} {
		r := newRig(t)
		r.store.answer = func(w http.ResponseWriter, _ *http.Request) bool {
			w.WriteHeader(403)
			io.WriteString(w, "<Error><Code>"+code+"</Code></Error>")
			return true
		}
		r.wants("failed", "storage", said)
	}
}

func TestARedirectIsNotFollowed(t *testing.T) {
	r := newRig(t)
	r.store.answer = func(w http.ResponseWriter, _ *http.Request) bool {
		w.Header().Set("Location", "https://169.254.169.254/latest")
		w.WriteHeader(307)
		return true
	}
	r.wants("failed", "redirect", "")
	for _, a := range r.dialed {
		if a != public+":443" {
			t.Fatalf("dialed %s", a)
		}
	}
}

func TestOnlyTheCheckedAddressIsConnectedAndTheNameIsAskedOnce(t *testing.T) {
	r := newRig(t)
	answers := []string{public, "127.0.0.1", "10.0.0.1"}
	r.job.Lookup = func(context.Context, string) ([]netip.Addr, error) {
		r.lookups++
		return []netip.Addr{netip.MustParseAddr(answers[min(r.lookups-1, 2)])}, nil
	}
	r.wants("tested", "", "")
	if r.lookups != 1 || len(r.dialed) == 0 {
		t.Fatalf("%d lookups, %d connections", r.lookups, len(r.dialed))
	}
	for _, a := range r.dialed {
		if a != public+":443" {
			t.Fatalf("dialed %s", a)
		}
	}
}

func TestAnAddressThatMayNotBeConnected(t *testing.T) {
	for _, c := range []struct {
		addresses []string
		allowed   bool
		word      string
	}{
		{[]string{"127.0.0.1"}, true, "address_refused"},
		{[]string{"169.254.169.254"}, true, "address_refused"},
		{[]string{"::ffff:127.0.0.1"}, true, "address_refused"},
		{[]string{public, "::1"}, true, "address_refused"},
		{[]string{"10.0.0.1"}, false, "private_address"},
		{[]string{public, "192.168.1.1"}, false, "private_address"},
		{[]string{"100.64.0.1"}, false, "private_address"},
		{[]string{}, false, "not_found"},
	} {
		r := newRig(t)
		r.place["allow_private"] = c.allowed
		r.job.Lookup = func(context.Context, string) (found []netip.Addr, err error) {
			for _, a := range c.addresses {
				found = append(found, netip.MustParseAddr(a))
			}
			return found, nil
		}
		r.wants("failed", c.word, "")
		if len(r.dialed) != 0 {
			t.Fatalf("%v: connected to %v", c.addresses, r.dialed)
		}
	}
}

func TestAPrivateAddressThatIsAllowedWorks(t *testing.T) {
	r := newRig(t)
	r.place["allow_private"] = true
	r.job.Lookup = func(context.Context, string) ([]netip.Addr, error) {
		return []netip.Addr{netip.MustParseAddr("10.0.0.5")}, nil
	}
	r.wants("tested", "", "")
}

func TestAPlaceInAnyOtherFormIsRefused(t *testing.T) {
	for name, value := range map[string]string{
		"endpoint": "http://example.com", "bucket": "a/../b", "folder": "a/../../b", "region": "a\nb",
	} {
		r := newRig(t)
		r.place[name] = value
		r.wants("failed", "bad_request", "")
	}
	for _, endpoint := range []string{"https://user@example.com", "https://example.com/path", "https://2130706433", "https://127.1", "https://example.com?x", "https://[::1]"} {
		r := newRig(t)
		r.place["endpoint"] = endpoint
		r.wants("failed", "bad_request", "")
		if r.lookups != 0 {
			t.Fatalf("%s was looked up", endpoint)
		}
	}
}

func TestAnAnswerLongerThan64KBIsRefused(t *testing.T) {
	r := newRig(t)
	r.store.answer = func(w http.ResponseWriter, q *http.Request) bool {
		if q.Method != "GET" {
			return false
		}
		w.Write(make([]byte, 64<<10+1))
		return true
	}
	r.wants("failed", "answer_too_long", "")
}

func TestTheForwarderLeadsToOneHostOnly(t *testing.T) {
	r := newRig(t)
	way, stop, err := r.job.forward(context.Background(), "example.com:443", public+":443")
	if err != nil {
		t.Fatal(err)
	}
	defer stop()
	for asked, status := range map[string]string{"example.com:443": "200", "example.com:8443": "403", "169.254.169.254:443": "403", "example.com.evil.test:443": "403"} {
		c, err := net.Dial("tcp", way)
		if err != nil {
			t.Fatal(err)
		}
		io.WriteString(c, "CONNECT "+asked+" HTTP/1.1\r\nHost: "+asked+"\r\n\r\n")
		head := make([]byte, 12)
		io.ReadFull(c, head)
		c.Close()
		if string(head[9:]) != status {
			t.Fatalf("%s: %q", asked, head)
		}
	}
	for _, a := range r.dialed {
		if a != public+":443" {
			t.Fatalf("dialed %s", a)
		}
	}
}

// folder makes the request and the list of a folder test, all below a base that stands for "/".
func folder(t *testing.T, r *rig) string {
	r.job.Base, r.job.Owner = t.TempDir(), uint32(os.Getuid())
	if err := os.MkdirAll(filepath.Join(r.job.Base, "srv/backups/e7"), 0o755); err != nil {
		t.Fatal(err)
	}
	r.job.List = fixedList{7: {"/srv/backups"}, 8: {"/srv/theirs"}}
	r.job.Secrets = func(...string) (map[string]string, error) {
		t.Fatal("a folder has no secrets")
		return nil, nil
	}
	r.request(Request{ID: requestID, Environment: 7, Kind: "local", Folder: "/srv/backups"})
	return r.job.Base
}

func empty(t *testing.T, dir string) {
	t.Helper()
	if found, err := os.ReadDir(dir); err != nil || len(found) != 0 {
		t.Fatalf("%s: %v %v", dir, found, err)
	}
}

func TestAFolderOfTheListIsTestedAndLeftEmpty(t *testing.T) {
	r := newRig(t)
	base := folder(t, r)
	r.wants("tested", "", "")
	empty(t, filepath.Join(base, "srv/backups/e7"))
}

func TestAFolderThatIsNotOnTheListIsRefused(t *testing.T) {
	for asked, word := range map[string]string{
		"/srv/backups/../backups": "bad_request", "/srv//backups": "bad_request", "srv/backups": "bad_request", "/srv/backups/": "bad_request",
		"/": "bad_request", "/srv": "not_allowed_folder", "/srv/theirs": "not_allowed_folder", "/srv/backups/inner": "not_allowed_folder",
	} {
		r := newRig(t)
		base := folder(t, r)
		os.MkdirAll(filepath.Join(base, "srv/theirs"), 0o755)
		os.MkdirAll(filepath.Join(base, "srv/backups/inner"), 0o755)
		r.request(Request{ID: requestID, Environment: 7, Kind: "local", Folder: asked})
		r.wants("failed", word, "")
		empty(t, filepath.Join(base, "srv/theirs"))
	}
}

func TestALinkThatLeadsOutIsRefused(t *testing.T) {
	for _, at := range []string{"srv", "srv/backups"} {
		r := newRig(t)
		base, outside := folder(t, r), t.TempDir()
		os.MkdirAll(filepath.Join(outside, "backups"), 0o755)
		os.RemoveAll(filepath.Join(base, at))
		target := outside
		if at == "srv/backups" {
			target = filepath.Join(outside, "backups")
		}
		if err := os.Symlink(target, filepath.Join(base, at)); err != nil {
			t.Fatal(err)
		}
		r.wants("failed", "folder_unsafe", "")
		empty(t, filepath.Join(outside, "backups"))
	}
}

func TestAParentThatOthersCanWriteIsRefused(t *testing.T) {
	r := newRig(t)
	base := folder(t, r)
	os.Chmod(filepath.Join(base, "srv"), 0o777)
	r.wants("failed", "folder_unsafe", "")
	r = newRig(t)
	folder(t, r)
	r.job.Owner++ // the parents belong to somebody who is not root
	r.wants("failed", "folder_unsafe", "")
}

// The folder is swapped for a link after it was checked: what follows still happens in the checked one.
func TestASwapBetweenTheCheckAndTheUseLeadsNowhere(t *testing.T) {
	r := newRig(t)
	base, theirs := folder(t, r), t.TempDir()
	path, moved := filepath.Join(base, "srv/backups"), filepath.Join(base, "srv/moved")
	swapped := false
	r.job.opened = func() {
		swapped = true
		if err := os.Rename(path, moved); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(theirs, path); err != nil {
			t.Fatal(err)
		}
	}
	r.wants("tested", "", "")
	if !swapped {
		t.Fatal("not swapped")
	}
	empty(t, theirs)
	empty(t, filepath.Join(moved, "e7"))
}

func TestARequestInAnyOtherFormIsRefused(t *testing.T) {
	good := Request{ID: requestID, Environment: 7, Kind: "s3"}.Text()
	for _, text := range []string{
		"", "{}", good + " ", strings.Replace(good, "}", `,"more":1}`, 1), strings.Replace(good, `"s3"`, `"ftp"`, 1),
		strings.Replace(good, `:7,`, `:0,`, 1), strings.Replace(good, `"kind":"s3"`, `"kind":"s3","folder":"/srv"`, 1), strings.Repeat("x", 8<<10),
	} {
		r := newRig(t)
		os.WriteFile(filepath.Join(r.job.Requests, RequestFile), []byte(text), 0o644)
		r.wants("failed", "bad_request", "")
		if len(r.dialed) != 0 {
			t.Fatal("connected")
		}
	}
	r := newRig(t)
	path := filepath.Join(r.job.Requests, RequestFile)
	os.Rename(path, path+".real")
	os.Symlink(path+".real", path)
	r.wants("failed", "bad_request", "")
}

func TestTheAddressRulesAreThoseOfSHISO(t *testing.T) {
	var cases []struct {
		Address    string
		Public     bool
		OwnMachine bool `json:"own_machine"`
	}
	text, err := os.ReadFile("testdata/addresses.json")
	if err != nil || json.Unmarshal(text, &cases) != nil || len(cases) < 40 {
		t.Fatal("no cases", err)
	}
	for _, c := range cases {
		a := netip.MustParseAddr(c.Address)
		if isPublic(a) != c.Public || isOwnMachine(a) != c.OwnMachine {
			t.Errorf("%s: public %v want %v, own machine %v want %v", c.Address, isPublic(a), c.Public, isOwnMachine(a), c.OwnMachine)
		}
	}
}

// The request is the agent's word. The environment is the unit's, so a taken-over agent cannot point the job at the
// folders of another one.
func TestARequestForAnotherEnvironmentIsRefused(t *testing.T) {
	r := newRig(t)
	base := folder(t, r)
	os.MkdirAll(filepath.Join(base, "srv/theirs"), 0o755)
	r.request(Request{ID: requestID, Environment: 8, Kind: "local", Folder: "/srv/theirs"})
	r.wants("failed", "other_environment", "")
	empty(t, filepath.Join(base, "srv/theirs"))
}

// A version that cannot be read must not count as none: a delete without it only hides the file.
func TestAVersionThatCannotBeReadIsNotARemovedFile(t *testing.T) {
	r := newRig(t)
	r.store.answer = func(w http.ResponseWriter, _ *http.Request) bool {
		w.Header().Set("x-amz-version-id", strings.Repeat("v", 1025))
		return false
	}
	if l := r.run(); l.Event != "failed" || l.Error != "not_removed" {
		t.Fatalf("%+v", l)
	}
}

func TestALongVersionWorks(t *testing.T) {
	r := newRig(t)
	long := strings.Repeat("v", 300)
	r.store.answer = func(w http.ResponseWriter, q *http.Request) bool {
		if q.Method == "DELETE" && q.URL.Query().Get("versionId") == long {
			delete(r.store.objects, q.URL.Path)
			w.WriteHeader(204)
			return true
		}
		if q.Method == "PUT" {
			w.Header().Set("x-amz-version-id", long)
		}
		return false
	}
	if l := r.run(); l.Event != "tested" {
		t.Fatalf("%+v %v", l, r.store.asked)
	}
}
