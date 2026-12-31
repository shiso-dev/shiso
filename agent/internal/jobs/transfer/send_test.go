package transfer

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

const (
	password = "planted-store-password"
	snapshot = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	storeAt  = "shiso-1/k3f9a2c1/e7/9b0c1d2e3f405162/all"
	finished = "20261223T101634Z-cgkwdxpx"
)

// fake is a restic that answers from files beside it: <command>.code, backup.out, dump.<file name>.
// It writes down every call with its environment.
const fake = `#!/bin/sh
here=$(dirname "$(readlink /proc/$$/fd/3)") # the job runs the file it opened, not its name
all="$*"
while [ $# -gt 0 ]; do case "$1" in -r|-o) shift 2;; --*) shift;; *) break;; esac; done
cmd=$1
echo "$all" >> "$here/calls"
env >> "$here/env"
code=0
[ -f "$here/$cmd.code" ] && code=$(cat "$here/$cmd.code")
case "$cmd" in
backup) cat "$here/backup.out";;
dump) for a; do last=$a; done; cat "$here/dump.$(basename "$last")";;
esac
echo "$RESTIC_PASSWORD $AWS_SECRET_ACCESS_KEY" >&2
exit $code
`

type sendRig struct {
	*rig
	bin, capture, copies string
	q                    Request
}

func sum(b []byte) string { s := sha256.Sum256(b); return hex.EncodeToString(s[:]) }

func put(t *testing.T, path, text string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o644); err != nil {
		t.Fatal(err)
	}
}

// newSendRig is a finished backup of environment 7 and a folder destination that has its store.
func newSendRig(t *testing.T) *sendRig {
	r := &sendRig{rig: newRig(t), capture: filepath.Join(t.TempDir(), finished)}
	r.bin = filepath.Dir(r.restic)
	put(t, r.job.Restic, fake)
	if err := os.Chmod(r.job.Restic, 0o755); err != nil {
		t.Fatal(err)
	}
	dump, attachment := []byte("the dump"), []byte("an attachment")
	m, _ := json.Marshal(copydb.Manifest{Complete: true, Dump: copydb.File{Name: copydb.DumpFile, Size: int64(len(dump)), SHA256: sum(dump)},
		Files: []copydb.File{{Name: "ab/abc", Size: int64(len(attachment)), SHA256: sum(attachment)}}})
	if err := os.MkdirAll(filepath.Join(r.capture, copydb.FilesDir, "ab"), 0o755); err != nil {
		t.Fatal(err)
	}
	put(t, filepath.Join(r.capture, copydb.DumpFile), string(dump))
	put(t, filepath.Join(r.capture, copydb.FilesDir, "ab", "abc"), string(attachment))
	put(t, filepath.Join(r.capture, copydb.ManifestFile), string(m))
	put(t, filepath.Join(r.bin, "dump."+copydb.DumpFile), string(dump))
	put(t, filepath.Join(r.bin, "dump."+copydb.ManifestFile), string(m))
	r.summary(3, int64(len(dump)+len(attachment)+len(m)))

	r.job.Base, r.job.Owner = t.TempDir(), uint32(os.Getuid())
	r.copies = filepath.Join(r.job.Base, "copies")
	if err := os.MkdirAll(r.store1(), 0o755); err != nil {
		t.Fatal(err)
	}
	r.job.List = fixedList{7: {"/copies"}}
	r.job.Backups = []string{filepath.Join(r.job.Base, "none"), filepath.Dir(r.capture)}
	r.job.Secrets = func(names ...string) (map[string]string, error) {
		all := map[string]string{"STORE_PASSWORD": password, "STORAGE_KEY_ID": keyID, "STORAGE_SECRET": secretKey}
		place, _ := json.Marshal(r.place)
		all["STORAGE_PLACE"] = string(place)
		out := map[string]string{}
		for _, n := range names {
			out[n] = all[n]
		}
		return out, nil
	}
	r.q = Request{ID: requestID, Environment: 7, Kind: "local", Folder: "/copies",
		Send: &Send{Backup: finished, Manifest: sum(m), Store: storeAt}}
	return r
}

func (r *sendRig) summary(files int, bytes int64) {
	put(r.t, filepath.Join(r.bin, "backup.out"), fmt.Sprintf(`{"message_type":"status"}
{"message_type":"summary","snapshot_id":"%s","total_files_processed":%d,"total_bytes_processed":%d}
`, snapshot, files, bytes))
}

func (r *sendRig) code(command string, code int) {
	put(r.t, filepath.Join(r.bin, command+".code"), fmt.Sprint(code))
}

func (r *sendRig) calls() string {
	b, _ := os.ReadFile(filepath.Join(r.bin, "calls"))
	return string(b)
}

func (r *sendRig) send() Line {
	r.request(r.q)
	l := r.run()
	for _, planted := range []string{password, r.capture, r.copies} {
		if strings.Contains(r.out.String(), planted) {
			r.t.Fatalf("%q is in the output:\n%s", planted, r.out)
		}
	}
	return l
}

func (r *sendRig) fails(word string) {
	r.t.Helper()
	if l := r.send(); l.Event != "failed" || l.Error != word || l.Snapshot != "" {
		r.t.Fatalf("got %+v, want %q\n%s", l, word, r.calls())
	}
}

func TestABackupIsStoredOnlyAfterItWasReadBack(t *testing.T) {
	r := newSendRig(t)
	if l := r.send(); l.Event != "stored" || l.Snapshot != snapshot {
		t.Fatalf("got %+v\n%s", l, r.calls())
	}
	calls := r.calls()
	at := 0
	for _, want := range []string{"unlock", "cat config", "backup --json", "dump " + snapshot, "dump " + snapshot, "check"} {
		i := strings.Index(calls[at:], want)
		if i < 0 {
			t.Fatalf("no %q in order:\n%s", want, calls)
		}
		at += i + len(want)
	}
	for _, want := range []string{"-r " + filepath.Join(r.copies, "e7", storeAt), "--no-cache", "--host e7", "--tag " + finished} {
		if !strings.Contains(calls, want) {
			t.Fatalf("no %q:\n%s", want, calls)
		}
	}
	for _, not := range []string{password, "init", "forget", "--remove-all", "prune", "--limit-upload"} {
		if strings.Contains(calls, not) {
			t.Fatalf("restic was called with %q:\n%s", not, calls)
		}
	}
}

func TestTheUploadSpeedIsLimited(t *testing.T) {
	r := newSendRig(t)
	r.q.Send.Limit = 500
	r.send()
	if !strings.Contains(r.calls(), "--limit-upload 500") {
		t.Fatal(r.calls())
	}
}

func TestACaptureThatChangedIsNotSent(t *testing.T) {
	for _, file := range []string{copydb.DumpFile, copydb.ManifestFile} {
		r := newSendRig(t)
		path := filepath.Join(r.capture, file)
		b, _ := os.ReadFile(path)
		b[0] ^= 1
		put(t, path, string(b))
		r.fails("changed")
		if r.calls() != "" {
			t.Fatalf("restic was called:\n%s", r.calls())
		}
	}
}

func TestACaptureThatIsALinkIsNotSent(t *testing.T) {
	r := newSendRig(t)
	folder := t.TempDir()
	if err := os.Symlink(r.capture, filepath.Join(folder, finished)); err != nil {
		t.Fatal(err)
	}
	r.job.Backups = []string{folder}
	r.fails("changed")
}

func TestAStoreOfAnotherEnvironmentIsRefused(t *testing.T) {
	r := newSendRig(t)
	r.q.Send.Store = strings.Replace(storeAt, "/e7/", "/e8/", 1)
	r.request(r.q)
	r.wants("failed", "bad_request", "")
	if r.calls() != "" {
		t.Fatal(r.calls())
	}
}

func TestAStoreIsMadeOnlyWhenItIsNew(t *testing.T) {
	gone := newSendRig(t)
	gone.code("cat", 10)
	gone.fails("store_gone")
	if strings.Contains(gone.calls(), " init") || strings.Contains(gone.calls(), "backup") {
		t.Fatal(gone.calls())
	}
	fresh := newSendRig(t)
	fresh.q.Send.New = true
	fresh.code("cat", 10)
	if l := fresh.send(); l.Event != "stored" || !strings.Contains(fresh.calls(), " init") {
		t.Fatalf("got %+v\n%s", l, fresh.calls())
	}
}

func TestAWrongKeyAndALockedStoreAreSaidSo(t *testing.T) {
	for code, word := range map[int]string{12: "wrong_key", 11: "store_locked", 1: "upload_failed"} {
		r := newSendRig(t)
		r.q.Send.New = true
		r.code("cat", code)
		r.fails(word)
		if strings.Contains(r.calls(), "init") || strings.Contains(r.calls(), "backup") {
			t.Fatal(r.calls())
		}
	}
}

func TestEveryCodeButZeroFailsAndThatSnapshotGoes(t *testing.T) {
	for _, code := range []int{1, 3, 77} {
		r := newSendRig(t)
		r.code("backup", code)
		r.fails("upload_failed")
		if !strings.Contains(r.calls(), "forget "+snapshot) {
			t.Fatal(r.calls())
		}
	}
}

func TestWhatDoesNotReadBackAsSentIsNotStored(t *testing.T) {
	spoil := map[string]func(r *sendRig){
		"other dump":     func(r *sendRig) { put(r.t, filepath.Join(r.bin, "dump."+copydb.DumpFile), "old data") },
		"short manifest": func(r *sendRig) { put(r.t, filepath.Join(r.bin, "dump."+copydb.ManifestFile), "{") },
		"nothing kept":   func(r *sendRig) { r.code("dump", 1) },
		"a pack missing": func(r *sendRig) { r.code("check", 1) },
		"fewer files":    func(r *sendRig) { r.summary(2, 1) },
	}
	for name, do := range spoil {
		t.Run(name, func(t *testing.T) {
			r := newSendRig(t)
			do(r)
			r.fails("read_back")
			if !strings.Contains(r.calls(), "forget "+snapshot) {
				t.Fatal(r.calls())
			}
		})
	}
}

func TestAnS3SendGivesResticLoginAndPasswordInItsEnvironmentOnly(t *testing.T) {
	r := newSendRig(t)
	r.q.Kind, r.q.Folder = "s3", ""
	if l := r.send(); l.Event != "stored" {
		t.Fatalf("got %+v\n%s", l, r.calls())
	}
	env, _ := os.ReadFile(filepath.Join(r.bin, "env"))
	for _, secret := range []string{keyID, secretKey, password} {
		if strings.Contains(r.calls(), secret) || !strings.Contains(string(env), secret) {
			t.Fatalf("%q: in an argument, or not given\n%s", secret, r.calls())
		}
	}
	if !strings.Contains(r.calls(), "s3:https://example.com/backups/odoo/"+storeAt) {
		t.Fatal(r.calls())
	}
}

// The agent hands the values over only for a short time, so they are taken before the long reading of the capture.
func TestTheValuesAreTakenBeforeTheCaptureIsRead(t *testing.T) {
	r := newSendRig(t)
	take := r.job.Secrets
	r.job.Secrets = func(names ...string) (map[string]string, error) {
		put(t, filepath.Join(r.capture, copydb.DumpFile), "changed by now")
		return take(names...)
	}
	r.fails("changed")
}

func TestAStoreThatIsLockedDuringTheUploadIsSaidSo(t *testing.T) {
	r := newSendRig(t)
	r.code("backup", 11)
	r.fails("store_locked")
}

// restic that is killed leaves its lock behind, so it is asked to stop.
func TestResticIsAskedToStopAndNotKilled(t *testing.T) {
	r := newSendRig(t)
	put(t, r.job.Restic, "#!/bin/sh\ntrap 'echo asked > \"$(dirname \"$0\")/asked\"; exit 130' INT\ntouch \"$(dirname \"$0\")/up\"\nwhile :; do sleep 0.05; done\n")
	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		for !exists(filepath.Join(r.bin, "up")) {
			time.Sleep(10 * time.Millisecond)
		}
		cancel()
	}()
	repository{restic: r.job.Restic}.command(ctx, "backup").Run()
	if !exists(filepath.Join(r.bin, "asked")) {
		t.Fatal("killed")
	}
}

// A dump is read back through the forwarder, so a send has no end to what comes down.
func TestTheForwarderDoesNotCutADownload(t *testing.T) {
	big := strings.Repeat("x", mostToRead+1<<20)
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { io.WriteString(w, big) }))
	defer s.Close()
	j := Job{Dial: func(ctx context.Context, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "tcp", s.Listener.Addr().String())
	}, most: unlimited}
	way, stop, err := j.forward(context.Background(), "x:443", "ignored")
	if err != nil {
		t.Fatal(err)
	}
	defer stop()
	c, err := net.Dial("tcp", way)
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	fmt.Fprint(c, "CONNECT x:443 HTTP/1.1\r\nHost: x:443\r\n\r\nGET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
	if n, _ := io.Copy(io.Discard, c); n < int64(len(big)) {
		t.Fatalf("cut after %d of %d", n, len(big))
	}
}

func TestASendThatIsCancelledSaysSoAndSendsNothing(t *testing.T) {
	r := newSendRig(t)
	r.job.Invocation = strings.Repeat("d", 32)
	put(t, filepath.Join(r.job.Requests, "cancel-"+r.job.Invocation), "")
	put(t, r.job.Restic, "#!/bin/sh\nsleep 30 & wait\n")
	r.fails(cancelled)
}

// store1 is the folder that the job writes into for a folder destination.
func (r *sendRig) store1() string { return filepath.Join(r.copies, "e7") }

func TestEachEnvironmentHasItsOwnFolderInADestination(t *testing.T) {
	r := newSendRig(t)
	if l := r.send(); l.Event != "stored" {
		t.Fatal(l, r.calls())
	}
	if !strings.Contains(r.calls(), "-r "+filepath.Join(r.copies, "e7", storeAt)+" ") {
		t.Error(r.calls())
	}
}
