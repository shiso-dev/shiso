package transfer

// Sending a finished backup: restic encrypts it into the store of its environment, then dump and manifest are read back
// and compared with SHISO's numbers, and restic checks the store. Only after that the job says "stored". The capture is
// only read, and no store is made again that had a backup.

import (
	"bufio"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"math"
	"net/http"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
)

const (
	passwordName = "STORE_PASSWORD"
	longestSend  = 12 * time.Hour
	unlimited    = math.MaxInt64 // what may come down: a dump is read back whole

	// restic's exit codes, from 0.17 on; noStore is one of them.
	storeLocked = 11
	wrongKey    = 12

	largestManifest = 512 << 20 // as the backup job writes at most
)

// Send is what a request says about the backup to send.
type Send struct {
	Backup   string `json:"backup"`              // the name of the finished backup
	Manifest string `json:"manifest"`            // SHISO's SHA-256 of its manifest
	Store    string `json:"store"`               // the store's path, as SHISO keeps it
	New      bool   `json:"new,omitempty"`       // no backup was ever stored in it
	Limit    int64  `json:"limit_kbs,omitempty"` // upload speed in KB/s; 0 is none
}

var storeRe = regexp.MustCompile(`^shiso-[0-9a-f-]{1,40}/[a-z0-9]{1,16}/e([1-9][0-9]{0,17})/[0-9a-f]{16}/([0-9]{4}-[0-9]{2}|all)$`)

// valid: the store is one of this environment's, so no request can name another's.
func (s Send) valid(environment int64) bool {
	m := storeRe.FindStringSubmatch(s.Store)
	return m != nil && m[1] == strconv.FormatInt(environment, 10) && checksumRe.MatchString(s.Manifest) && s.Limit >= 0 && backup.IsFinished(s.Backup)
}

// repository is one store and how restic reaches it.
type repository struct {
	restic string
	args   []string // before the command
	env    []string
	s3     *client // nil for a folder
}

func (r repository) command(ctx context.Context, args ...string) *exec.Cmd {
	cmd := exec.CommandContext(ctx, r.restic, append(slices.Clone(r.args), args...)...)
	cmd.Env = r.env
	// Killed, restic would leave its lock behind; asked, it removes it.
	cmd.Cancel = func() error { return cmd.Process.Signal(os.Interrupt) }
	cmd.WaitDelay = 30 * time.Second
	return cmd
}

// code is restic's exit code; -1 when it did not run to an end.
func code(err error) int {
	var exit *exec.ExitError
	switch {
	case err == nil:
		return 0
	case errors.As(err, &exit):
		return exit.ExitCode()
	}
	return -1
}

// send gives the snapshot that was stored and read back.
func (j Job) send(ctx context.Context, q Request) (string, error) {
	if _, err := os.Stat(j.Restic); err != nil {
		return "", &failure{word: resticMissing}
	}
	// The values first: the agent offers them for a short time only, and reading a large capture takes longer.
	r, stop, err := j.repository(ctx, q)
	if err != nil {
		return "", err
	}
	defer stop()
	folder, err := j.captured(q.Send.Backup)
	if err != nil {
		return "", &failure{word: changed}
	}
	files, size, m, err := capture(ctx, folder, q.Send.Manifest)
	if err != nil {
		return "", &failure{word: changed}
	}
	if err := r.open(ctx, q.Send.New); err != nil {
		return "", j.why(ctx, q, r.s3, size, err)
	}
	snapshot, err := r.backup(ctx, q, folder, files, size)
	if err == nil {
		err = r.readBack(ctx, snapshot, folder, q.Send.Manifest, m)
	}
	if err != nil {
		r.forget(ctx, snapshot)
		return "", j.why(ctx, q, r.s3, size, err)
	}
	return snapshot, nil
}

// capture compares the manifest with SHISO's number and the dump with the manifest, and counts what restic has to
// take. Nothing is written and no link is followed.
func capture(ctx context.Context, folder, manifest string) (files, size int64, m copydb.Manifest, err error) {
	seen, err := os.Lstat(folder)
	if err != nil || !seen.IsDir() {
		return 0, 0, m, errors.Join(errNotAsCaptured, err)
	}
	root, err := os.OpenRoot(folder)
	if err != nil {
		return 0, 0, m, err
	}
	defer root.Close()
	if opened, err := root.Stat("."); err != nil || !os.SameFile(seen, opened) {
		return 0, 0, m, errNotAsCaptured
	}
	var raw strings.Builder
	manifestSize, sum, err := hashed(ctx, root, copydb.ManifestFile, &raw)
	if err != nil || sum != manifest || json.Unmarshal([]byte(raw.String()), &m) != nil {
		return 0, 0, m, errNotAsCaptured
	}
	dumpSize, sum, err := hashed(ctx, root, copydb.DumpFile, io.Discard)
	if err != nil || sum != m.Dump.SHA256 || dumpSize != m.Dump.Size {
		return 0, 0, m, errNotAsCaptured
	}
	files, size = int64(len(m.Files))+2, manifestSize+dumpSize
	for _, f := range m.Files {
		size += f.Size
	}
	return files, size, m, nil
}

// captured finds the backup in the folders of this environment's backups, which the unit's command line names.
func (j Job) captured(name string) (string, error) {
	for _, folder := range j.Backups {
		if at := filepath.Join(folder, name); exists(at) {
			return at, nil
		}
	}
	return "", errNotAsCaptured
}

func exists(path string) bool { _, err := os.Lstat(path); return err == nil }

var errNotAsCaptured = errors.New("the backup is not as it was captured")

// hashed reads a plain file of the capture into to.
func hashed(ctx context.Context, root *os.Root, name string, to io.Writer) (int64, string, error) {
	seen, err := root.Lstat(name)
	if err != nil || !seen.Mode().IsRegular() || name == copydb.ManifestFile && seen.Size() > largestManifest {
		return 0, "", errors.Join(fs.ErrInvalid, err)
	}
	f, err := root.Open(name)
	if err != nil {
		return 0, "", err
	}
	defer f.Close()
	h := sha256.New()
	n, err := io.Copy(io.MultiWriter(h, to), readerFunc(func(p []byte) (int, error) {
		if err := ctx.Err(); err != nil {
			return 0, err
		}
		return f.Read(p)
	}))
	return n, hex.EncodeToString(h.Sum(nil)), err
}

type readerFunc func([]byte) (int, error)

func (r readerFunc) Read(p []byte) (int, error) { return r(p) }

// repository says where the store of a send is. For S3 it opens the forwarder, which stop closes.
func (j Job) repository(ctx context.Context, q Request) (repository, func(), error) {
	r := repository{restic: j.Restic}
	values, err := j.Secrets(q.SecretNames()...)
	if err != nil || values[passwordName] == "" {
		return r, nil, &failure{word: noSecrets}
	}
	if q.Kind == localKind {
		if err := j.mayCopyTo(q); err != nil {
			return r, nil, err
		}
		r.args = []string{"-r", filepath.Join(j.Base, q.own(), q.Send.Store), "--no-cache"}
		r.env = []string{"HOME=/nonexistent", "RESTIC_PASSWORD=" + values[passwordName]}
		return r, func() {}, nil
	}
	c, err := j.storageOf(ctx, values)
	if err != nil {
		return r, nil, err
	}
	j.most = unlimited
	way, stop, err := j.forward(ctx, c.hostPort(), c.address)
	if err != nil {
		return r, nil, err
	}
	at := strings.TrimPrefix(c.folder+"/"+q.Send.Store, "/")
	r.args = []string{"-r", "s3:https://" + c.host + "/" + c.bucket + "/" + at, "-o", "s3.bucket-lookup=path", "--no-cache"}
	r.env = c.environment(way, values[passwordName])
	r.s3 = c
	return r, stop, nil
}

// why finds out what stopped an upload. restic's words never leave the server, so the job writes a small file to the
// storage itself, as a test does, and says what that met. When that works, the upload just failed.
func (j Job) why(ctx context.Context, q Request, s3 *client, size int64, err error) error {
	var f *failure
	if !errors.As(err, &f) || f.word != uploadFailed || ctx.Err() != nil {
		return err
	}
	if s3 != nil {
		if _, met := s3.tryOut(ctx); errors.As(met, &f) {
			return f
		}
		return err
	}
	dir, met := j.open(q.own())
	if met != nil {
		return met
	}
	defer unix.Close(dir)
	free := j.free
	if free == nil {
		free = freeBytes
	}
	// shortcut: restic may need less than the whole capture; a disk with less room than that is taken as the reason
	if left, unknown := free(dir); unknown == nil && left < size {
		return &failure{word: storageSaid, code: "full"}
	}
	if met := writeAndRemove(dir); met != nil {
		return met
	}
	return err
}

func freeBytes(dir int) (int64, error) {
	var s unix.Statfs_t
	err := unix.Fstatfs(dir, &s)
	return int64(s.Bavail) * int64(s.Bsize), err
}

// mayCopyTo: the folder is on the server's list and nobody can swap it.
func (j Job) mayCopyTo(q Request) error {
	allowed, err := j.List.Folders(q.Environment)
	if err != nil || !slices.Contains(allowed, q.Folder) {
		return &failure{word: notAllowed}
	}
	dir, err := j.open(q.own())
	if err != nil {
		return err
	}
	unix.Close(dir)
	return nil
}

// open finds the store, or makes it when SHISO says that nothing was ever in it, and removes the locks that a run which
// is no more left behind; restic leaves the lock of a run that still goes.
func (r repository) open(ctx context.Context, isNew bool) error {
	// Before restic runs: it may try a missing bucket for minutes, or make it, and does not say that it is missing.
	// Whatever else the storage answers, restic meets it too.
	if r.s3 != nil {
		if found, err := r.s3.ask(ctx, "HEAD", "", "", nil, nil); err == nil && found.status == http.StatusNotFound {
			return &failure{word: storageSaid, code: "no_bucket"}
		}
	}
	// First: every later command wants a lock of its own. What is wrong with the store, cat config says.
	r.command(ctx, "unlock").Run()
	switch code(r.command(ctx, "cat", "config").Run()) {
	case 0:
		return nil
	case noStore:
		if !isNew {
			return &failure{word: storeGone}
		}
		if r.command(ctx, "init").Run() != nil {
			return &failure{word: uploadFailed}
		}
		return nil
	case wrongKey:
		return &failure{word: wrongKeyWord}
	case storeLocked:
		return &failure{word: storeLockedWord}
	default:
		return &failure{word: uploadFailed}
	}
}

var checksumRe = regexp.MustCompile(`^[0-9a-f]{64}$`)

// backup gives the snapshot restic wrote, also when it then failed, so that it can be removed.
func (r repository) backup(ctx context.Context, q Request, folder string, files, size int64) (string, error) {
	args := []string{"backup", "--json", "--host", "e" + strconv.FormatInt(q.Environment, 10), "--tag", q.Send.Backup}
	if q.Send.Limit > 0 {
		args = append(args, "--limit-upload", strconv.FormatInt(q.Send.Limit, 10))
	}
	cmd := r.command(ctx, append(args, folder)...)
	out, err := cmd.StdoutPipe()
	if err != nil || cmd.Start() != nil {
		return "", &failure{word: uploadFailed}
	}
	var summary struct {
		Type     string `json:"message_type"`
		Snapshot string `json:"snapshot_id"`
		Files    int64  `json:"total_files_processed"`
		Bytes    int64  `json:"total_bytes_processed"`
	}
	lines := bufio.NewScanner(out)
	for lines.Scan() {
		s := summary
		if json.Unmarshal(lines.Bytes(), &s) == nil && s.Type == "summary" {
			summary = s
		}
	}
	io.Copy(io.Discard, out) // a line too long for the scanner must not leave restic waiting
	snapshot := summary.Snapshot
	if !checksumRe.MatchString(snapshot) {
		snapshot = ""
	}
	ended := cmd.Wait()
	switch {
	case code(ended) == storeLocked:
		return snapshot, &failure{word: storeLockedWord}
	case ended != nil || snapshot == "":
		return snapshot, &failure{word: uploadFailed}
	case summary.Files != files || summary.Bytes != size:
		return snapshot, &failure{word: readBackFailed}
	}
	return snapshot, nil
}

// readBack takes dump and manifest out of the store again, compares them, and has restic check the whole store.
// Nothing of it is written to the disk.
func (r repository) readBack(ctx context.Context, snapshot, folder, manifest string, m copydb.Manifest) error {
	for name, want := range map[string]string{copydb.DumpFile: m.Dump.SHA256, copydb.ManifestFile: manifest} {
		h := sha256.New()
		cmd := r.command(ctx, "dump", snapshot, path.Join(folder, name))
		cmd.Stdout = h
		if cmd.Run() != nil || hex.EncodeToString(h.Sum(nil)) != want {
			return &failure{word: readBackFailed}
		}
	}
	if r.command(ctx, "check").Run() != nil {
		return &failure{word: readBackFailed}
	}
	return nil
}

// forget removes a snapshot that must not count, also after the run's time is up. A locked storage may refuse; SHISO
// never lists it either way.
func (r repository) forget(ctx context.Context, snapshot string) {
	if snapshot == "" {
		return
	}
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Minute)
	defer cancel()
	r.command(ctx, "unlock").Run() // of a restic of this run that was stopped
	r.command(ctx, "forget", snapshot).Run()
}
