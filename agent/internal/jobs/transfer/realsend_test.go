package transfer

// A send with the real restic and a real storage server, and into a real small disk: the CI job `storage`. Elsewhere
// these are skipped; where SHISO_NEEDS_STORAGE is set, anything that is missing fails them.

import (
	"bytes"
	"context"
	"crypto/md5"
	"crypto/rand"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"io"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

const (
	realPassword = "the password of this store"
	otherRun     = "SHISO_TEST_KILLED_RUN" // set for the run that is killed: what it has to send
	megabytes    = 1 << 20
)

// realRun is what a send needs here, so that another process can make the same one.
type realRun struct {
	Front, Trust, Bucket, KeyID, Secret, Restic, Requests, Backups string
}

func needs(t *testing.T, names ...string) []string {
	t.Helper()
	values := make([]string, len(names))
	for i, n := range names {
		if values[i] = os.Getenv(n); values[i] == "" {
			if os.Getenv("SHISO_NEEDS_STORAGE") != "" {
				t.Fatal(n, "is needed here")
			}
			t.Skip(n, "is not set")
		}
	}
	return values
}

func newRealRun(t *testing.T, bucket string) realRun {
	v := needs(t, "SHISO_TEST_STORAGE_ADDRESS", "SHISO_TEST_STORAGE_LOGIN", "SHISO_TEST_RESTIC")
	keyID, secret, _ := strings.Cut(v[1], ":")
	front, certificate := tlsFront(t, v[0])
	trust := filepath.Join(t.TempDir(), "storage.pem")
	put(t, trust, string(certificate))
	t.Setenv("SSL_CERT_FILE", trust) // for restic
	return realRun{Front: front, Trust: trust, Bucket: bucket, KeyID: keyID, Secret: secret, Restic: v[2], Requests: t.TempDir(), Backups: t.TempDir()}
}

func (r realRun) job(t *testing.T, environment int64, password string, out io.Writer) Job {
	t.Helper()
	certificate, err := os.ReadFile(r.Trust)
	if err != nil {
		t.Fatal(err)
	}
	roots := x509.NewCertPool()
	roots.AppendCertsFromPEM(certificate)
	job := New(environment, r.Requests, fixedList{}, func(...string) (map[string]string, error) {
		return map[string]string{passwordName: password, keyIDName: r.KeyID, secretName: r.Secret,
			placeName: `{"endpoint":"https://` + realName + `","region":"","bucket":"` + r.Bucket + `","folder":"odoo","allow_private":true}`}, nil
	}, out)
	job.Restic, job.Roots, job.Backups = r.Restic, roots, []string{r.Backups}
	job.Lookup = func(context.Context, string) ([]netip.Addr, error) {
		return []netip.Addr{netip.MustParseAddr("10.255.0.1")}, nil
	}
	job.Dial = func(ctx context.Context, _ string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "tcp", r.Front)
	}
	return job
}

// captureOf is a finished backup whose dump, size bytes of noise, nothing can make smaller.
func captureOf(t *testing.T, backups, name string, size int) (manifest string, dump []byte) {
	t.Helper()
	dump = make([]byte, size)
	rand.Read(dump) // never fails
	attachment := []byte(rand.Text())
	m, _ := json.Marshal(copydb.Manifest{Complete: true, Dump: copydb.File{Name: copydb.DumpFile, Size: int64(size), SHA256: sum(dump)},
		Files: []copydb.File{{Name: "ab/abc", Size: int64(len(attachment)), SHA256: sum(attachment)}}})
	folder := filepath.Join(backups, name)
	if err := os.MkdirAll(filepath.Join(folder, copydb.FilesDir, "ab"), 0o755); err != nil {
		t.Fatal(err)
	}
	put(t, filepath.Join(folder, copydb.DumpFile), string(dump))
	put(t, filepath.Join(folder, copydb.FilesDir, "ab", "abc"), string(attachment))
	put(t, filepath.Join(folder, copydb.ManifestFile), string(m))
	return sum(m), dump
}

func newStorePath() string {
	return "shiso-1/k3f9a2c1/e7/" + strings.TrimPrefix(name(), "shiso-test-") + "/all"
}

func sendOf(backup, manifest, store string, isNew bool) Request {
	return Request{ID: requestID, Environment: 7, Kind: s3Kind, Send: &Send{Backup: backup, Manifest: manifest, Store: store, New: isNew}}
}

// lastLine runs the job on the request and gives what it said last.
func lastLine(t *testing.T, job Job, out *bytes.Buffer, q Request) Line {
	t.Helper()
	out.Reset()
	put(t, filepath.Join(job.Requests, RequestFile), q.Text())
	job.Run(context.Background())
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	last, ok := ParseLine(lines[len(lines)-1])
	if !ok || strings.Contains(out.String(), realPassword) {
		t.Fatalf("not what a job says: %s", out)
	}
	return last
}

func (r realRun) send(t *testing.T, q Request) Line {
	t.Helper()
	out := &bytes.Buffer{}
	return lastLine(t, r.job(t, 7, realPassword, out), out, q)
}

func (r realRun) stored(t *testing.T, q Request) string {
	t.Helper()
	l := r.send(t, q)
	if l.Event != "stored" {
		t.Fatalf("got %+v", l)
	}
	return l.Snapshot
}

// store opens the store of q as the job does, for the test to look into it.
func (r realRun) store(t *testing.T, password string, q Request) repository {
	t.Helper()
	repo, stop, err := r.job(t, 7, password, io.Discard).repository(context.Background(), q)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(stop)
	return repo
}

func look(t *testing.T, repo repository, args ...string) []byte {
	t.Helper()
	found, err := repo.command(context.Background(), args...).Output()
	if err != nil {
		t.Fatalf("restic %s: %v", args[0], err)
	}
	return found
}

// whole: the dump of that snapshot is still what was sent.
func (r realRun) whole(t *testing.T, q Request, snapshot, backup string, dump []byte) {
	t.Helper()
	found := look(t, r.store(t, realPassword, q), "dump", snapshot, path.Join(r.Backups, backup, copydb.DumpFile))
	if !bytes.Equal(found, dump) {
		t.Fatalf("read back %d bytes that are not the dump", len(found))
	}
}

const (
	firstBackup  = "20261223T101634Z-cgkwdxpx"
	secondBackup = "20261224T101634Z-cgkwdxpx"
)

// Above 16 MB, which is all a test of a destination may read; on a plain bucket and on one that locks what it gets.
func TestRealSendIsStoredAndReadBack(t *testing.T) {
	for _, bucket := range []string{"plain", "compliance"} {
		t.Run(bucket, func(t *testing.T) {
			r := newRealRun(t, bucket)
			manifest, dump := captureOf(t, r.Backups, firstBackup, 20*megabytes)
			q := sendOf(firstBackup, manifest, newStorePath(), true)
			q.Send.Limit = 100_000
			snapshot := r.stored(t, q)
			r.whole(t, q, snapshot, firstBackup, dump)

			// another password, as the second environment's is, opens nothing; nor may it name this store
			q.Send.New = false
			out := &bytes.Buffer{}
			if l := lastLine(t, r.job(t, 7, "another password", out), out, q); l.Error != wrongKeyWord {
				t.Errorf("a wrong password: %+v", l)
			}
			if code(r.store(t, "the password of environment 8", q).command(context.Background(), "cat", "config").Run()) != wrongKey {
				t.Error("another password opens the store")
			}
			theirs := q
			theirs.Environment = 8
			if l := lastLine(t, r.job(t, 8, "the password of environment 8", out), out, theirs); l.Error != badRequest {
				t.Errorf("a store of another environment: %+v", l)
			}
		})
	}
}

// A pack of an earlier backup that is gone or short: the check after the next send finds it, and that copy is not stored.
func TestRealSendFindsADamagedStore(t *testing.T) {
	for _, damage := range []string{"removed", "cut"} {
		t.Run(damage, func(t *testing.T) {
			r := newRealRun(t, "plain")
			manifest, _ := captureOf(t, r.Backups, firstBackup, 20*megabytes)
			q := sendOf(firstBackup, manifest, newStorePath(), true)
			r.stored(t, q)

			repo := r.store(t, realPassword, q)
			c := repo.s3
			var pack string
			largest := 0
			for _, id := range strings.Fields(string(look(t, repo, "list", "packs"))) {
				key := c.folder + "/" + q.Send.Store + "/data/" + id[:2] + "/" + id
				head, err := c.ask(context.Background(), "HEAD", key, "", nil, nil)
				if err != nil || head.status != 200 {
					t.Fatal("no pack at", key, err, head.status)
				}
				if size, _ := strconv.Atoi(head.header.Get("Content-Length")); size > largest {
					pack, largest = key, size
				}
			}
			if pack == "" {
				t.Fatal("no pack was found")
			}
			method, body, headers, want := "DELETE", []byte(nil), map[string]string(nil), 204
			if damage == "cut" {
				body = []byte(rand.Text())
				digest := md5.Sum(body)
				method, headers, want = "PUT", map[string]string{"content-md5": base64.StdEncoding.EncodeToString(digest[:])}, 200
			}
			if done, err := c.ask(context.Background(), method, pack, "", headers, body); err != nil || done.status != want {
				t.Fatal(err, done.status)
			}

			manifest, _ = captureOf(t, r.Backups, secondBackup, megabytes)
			if l := r.send(t, sendOf(secondBackup, manifest, q.Send.Store, false)); l.Event != "failed" || l.Error != readBackFailed {
				t.Fatalf("got %+v", l)
			}
			if found := look(t, repo, "snapshots", "--json"); bytes.Contains(found, []byte(secondBackup)) {
				t.Fatalf("the snapshot that does not count is still listed: %s", found)
			}
		})
	}
}

// relay passes on to front and counts what goes there.
func relay(t *testing.T, front string, sent *atomic.Int64) string {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				far, err := net.Dial("tcp", front)
				if err != nil {
					return
				}
				defer far.Close()
				go io.Copy(c, far)
				part := make([]byte, 32<<10)
				for {
					n, err := c.Read(part)
					sent.Add(int64(n))
					if _, werr := far.Write(part[:n]); err != nil || werr != nil {
						return
					}
				}
			}()
		}
	}()
	return ln.Addr().String()
}

// The run that TestRealSendThatIsKilled starts and kills; on its own it does nothing.
func TestKilledRunChild(t *testing.T) {
	given := os.Getenv(otherRun)
	if given == "" {
		t.Skip("started by another test")
	}
	var child struct {
		Run     realRun
		Request Request
	}
	if err := json.Unmarshal([]byte(given), &child); err != nil {
		t.Fatal(err)
	}
	child.Run.send(t, child.Request)
}

// The job and its restic are killed during the upload, as systemd kills a unit: the next run goes on, and the earlier
// backup stays whole.
func TestRealSendThatIsKilled(t *testing.T) {
	r := newRealRun(t, "plain")
	manifest, dump := captureOf(t, r.Backups, firstBackup, 2*megabytes)
	first := sendOf(firstBackup, manifest, newStorePath(), true)
	snapshot := r.stored(t, first)

	manifest, second := captureOf(t, r.Backups, secondBackup, 40*megabytes)
	q := sendOf(secondBackup, manifest, first.Send.Store, false)
	q.Send.Limit = 4096
	var sent atomic.Int64
	slow := r
	slow.Front = relay(t, r.Front, &sent)
	given, err := json.Marshal(map[string]any{"Run": slow, "Request": q})
	if err != nil {
		t.Fatal(err)
	}
	child := exec.Command(os.Args[0], "-test.run=^TestKilledRunChild$")
	child.Env = append(os.Environ(), otherRun+"="+string(given))
	child.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	ended := make(chan error, 1)
	go func() { ended <- child.Wait() }()
	t.Cleanup(func() { syscall.Kill(-child.Process.Pid, syscall.SIGKILL) })
	deadline := time.After(2 * time.Minute)
	for sent.Load() < 20*megabytes {
		select {
		case err := <-ended:
			t.Fatalf("the run ended before it could be killed, after %d bytes: %v", sent.Load(), err)
		case <-deadline:
			t.Fatalf("only %d bytes were sent", sent.Load())
		case <-time.After(50 * time.Millisecond):
		}
	}
	if err := syscall.Kill(-child.Process.Pid, syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	<-ended
	for syscall.Kill(-child.Process.Pid, 0) == nil { // until restic is gone too
		select {
		case <-deadline:
			t.Fatal("restic of the killed run is still there")
		case <-time.After(50 * time.Millisecond):
		}
	}

	r.whole(t, first, snapshot, firstBackup, dump)
	q.Send.Limit = 0
	again := r.stored(t, q)
	r.whole(t, q, again, secondBackup, second)
	r.whole(t, first, snapshot, firstBackup, dump)
}

func TestRealSendToABucketThatIsNotThere(t *testing.T) {
	r := newRealRun(t, "missing-"+strings.TrimPrefix(name(), "shiso-test-"))
	manifest, _ := captureOf(t, r.Backups, firstBackup, megabytes)
	q := sendOf(firstBackup, manifest, newStorePath(), true)
	for _, isNew := range []bool{true, false} {
		q.Send.New = isNew
		if l := r.send(t, q); l.Error != storageSaid || l.Code != "no_bucket" {
			t.Errorf("new %v: %+v", isNew, l)
		}
	}
	c := r.store(t, realPassword, q).s3
	found, err := c.ask(context.Background(), "HEAD", "", "", nil, nil)
	if err != nil || found.status != 404 {
		t.Error("the bucket was made", err, found.status)
	}
}

// The disk is a small one that the CI job mounts, smaller than the backup.
func TestRealSendToAFullFolder(t *testing.T) {
	v := needs(t, "SHISO_TEST_SMALL_DISK", "SHISO_TEST_RESTIC")
	disk, restic := v[0], v[1]
	folder := "/" + name()
	if err := os.MkdirAll(filepath.Join(disk, folder, "e7"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(filepath.Join(disk, folder)) })
	out, requests, backups := &bytes.Buffer{}, t.TempDir(), t.TempDir()
	job := New(7, requests, fixedList{7: []string{folder}}, func(...string) (map[string]string, error) {
		return map[string]string{passwordName: realPassword}, nil
	}, out)
	job.Restic, job.Base, job.Owner, job.Backups = restic, disk, uint32(os.Getuid()), []string{backups}
	manifest, _ := captureOf(t, backups, firstBackup, 20*megabytes)
	q := sendOf(firstBackup, manifest, newStorePath(), true)
	q.Kind, q.Folder = localKind, folder
	if l := lastLine(t, job, out, q); l.Error != storageSaid || l.Code != "full" {
		t.Fatal(out)
	}
}
