// Package backup makes one consistent backup of a running Odoo database and its attachment files.
// It runs as a short-lived job of its own (`shiso-agent job run backup`), as the Odoo service's
// user, reads only that database and its files, and writes only to the backup folder.
//
// How it stays consistent while Odoo runs:
//   - the fence: a row lock on Odoo's autovacuum scheduled action, held from before the snapshot
//     until the backup has its final name, so Odoo's own cleanup deletes no attachment file;
//   - one exported snapshot, held open until pg_dump ends: the dump and the list of attachment
//     files describe the same moment;
//   - every table is still the one of the snapshot when pg_dump has locked it, see changed;
//   - every file is copied and compared with the size and SHA-1 the snapshot has for it.
//
// A cleanup that somebody started with "Run manually" on Odoo 17 or 18 does not keep that row lock,
// so the fence cannot wait for it. What it deletes shows up as a missing file, and a new attempt
// with a fresh snapshot settles it.
package backup

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"crypto/rand"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

const (
	runLimit    = 6 * time.Hour    // for the whole run
	maxAttempts = 3                // each with a fresh snapshot
	fenceWait   = 15 * time.Minute // for a cleanup that is running
	fenceTry    = 2 * time.Second  // one wait for the lock; see fence
	fencePause  = time.Second      // between two tries
	lockWait    = time.Minute      // for the locks of all tables together, in one attempt; see watchLocks
	retryPause  = 5 * time.Second
	cancelPoll  = time.Second
	diskPoll    = 2 * time.Second

	partialPrefix = ".partial-"
	// SendingMark and the name of a finished backup are the name of an empty file in the request folder: that backup is
	// being sent. The user that sends can write nothing in a backup.
	SendingMark = "being-sent-"

	fenceApp    = "shiso-backup-fence"
	locksApp    = "shiso-backup-locks"
	snapshotApp = "shiso-backup-snapshot"
	dumpApp     = "shiso-backup-dump"
	checkApp    = "shiso-backup-check"
)

// Template is the version of the unit this job needs; the unit says which one it is.
const Template = "1"

// Where the job's unit puts the three folders, whatever they are called on the server. dataPath is the
// deepest folder above the filestore that only root can change.
const (
	dataPath    = "/run/shiso-job/data"
	requestPath = "/run/shiso-job/request"
	folderPath  = "/run/shiso-job/folder"
)

// Job is one backup run. New makes it from the unit's command line; the unexported fields are for tests.
type Job struct {
	DB           copydb.Conn
	Data         string // only read
	Filestore    string // Odoo's filestore below Data; it holds one folder per database
	Request      string // where the agent puts cancel-<invocation id>
	Folder       string
	InvocationID string    // systemd's ID of this run
	Out          io.Writer `json:"-"`

	fenceWait, retryPause, limit, lockWait time.Duration
	pgDirs                                 []string
	disk                                   func(path string) (free, total uint64, err error)
	hook                                   func(point string, attempt int)

	tables map[string]string // of the last snapshot: the name of every table whose rows must be in the dump, by OID

	out *output
	bin string // the client programs of the server's major version

	// Backups of earlier runs that nobody was sending when this one started.
	old, oldNotComplete []string
	waiting             bool // one of an earlier run is still in the folder that this run may not remove to make room
	removed             int  // that SHISO ordered away
}

var (
	databaseName = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,62}$`) // Odoo's own rule
	roleName     = regexp.MustCompile(`^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}$`)
)

// New reads the unit's arguments. They come from a root-owned unit, but a name still may not turn
// into an option or a connection string.
func New(args []string, getenv func(string) string, out io.Writer) (*Job, error) {
	return newJob(args, getenv, out, os.Geteuid())
}

func newJob(args []string, getenv func(string) string, out io.Writer, uid int) (*Job, error) {
	if uid == 0 { // it could read every client's files
		return nil, &copydb.Error{Code: "runs_as_root"}
	}
	f := flag.NewFlagSet("backup", flag.ContinueOnError)
	f.SetOutput(io.Discard)
	j := &Job{Data: dataPath, Request: requestPath, Folder: folderPath, InvocationID: getenv("INVOCATION_ID"),
		Out: out, fenceWait: fenceWait, retryPause: retryPause, limit: runLimit}
	f.StringVar(&j.DB.Name, "database", "", "")
	f.StringVar(&j.Filestore, "filestore", "filestore", "")
	f.StringVar(&j.DB.Host, "socket", "/run/postgresql", "")
	f.IntVar(&j.DB.Port, "port", 5432, "")
	f.StringVar(&j.DB.Role, "role", "", "")
	if err := f.Parse(args); err != nil || f.NArg() > 0 || !databaseName.MatchString(j.DB.Name) || !roleName.MatchString(j.DB.Role) ||
		!filepath.IsAbs(j.DB.Host) || strings.Contains(j.DB.Host, ",") || // a list of servers
		!filepath.IsLocal(j.Filestore) || j.DB.Port < 1 || j.DB.Port > 65535 {
		return nil, &copydb.Error{Code: "bad_arguments"}
	}
	if !InvocationID.MatchString(j.InvocationID) { // without it nobody could cancel the run or tell its output apart
		return nil, &copydb.Error{Code: "no_invocation_id"}
	}
	if getenv("SHISO_JOB_TEMPLATE") != Template { // the administrator runs `shiso-agent job allow` again
		return nil, &copydb.Error{Code: "template_outdated"}
	}
	return j, nil
}

// Refuse reports a job that could not start in the same form as one that failed.
func Refuse(w io.Writer, err error) {
	(&output{w: w, now: time.Now}).final(Line{Event: "failed", Error: typed(err).Code})
}

func typed(err error) *copydb.Error {
	var e *copydb.Error
	if errors.As(err, &e) {
		return e
	}
	return &copydb.Error{Code: "internal_error", Detail: err.Error()}
}

// Run makes the backup. It returns nil only for a complete one, and only then is the last output
// line "done". A backup without some files that no longer exist is the error "not_complete".
func (j *Job) Run(ctx context.Context) error {
	syscall.Umask(0o027) // the folder's group is the transfer job's: it reads, and nobody else gets in
	j.out = &output{w: j.Out, now: time.Now}
	j.out.write(Line{Event: "started", InvocationID: j.InvocationID})
	started := time.Now()
	ctx, release := context.WithTimeoutCause(ctx, j.limit, &copydb.Error{Code: "time_limit"})
	defer release()
	ctx, stop := WatchCancel(ctx, j.Request, j.InvocationID, cancelPoll)
	defer stop()
	end, err := j.run(ctx, started)
	if err != nil {
		if ctx.Err() != nil { // whatever broke, broke because the job was told to end
			if err = context.Cause(ctx); !errors.As(err, new(*copydb.Error)) {
				err = &copydb.Error{Code: "stopped"}
			}
		}
		e := typed(err)
		record(e, j.Folder, j.InvocationID, time.Now())
		l := Line{Event: "failed", Error: e.Code, PostgresMajor: e.Major, Removed: j.removed}
		if e.Code == "unsent_backup_waiting" {
			l.Backup = j.unsent()
		}
		j.out.final(l)
		return e
	}
	if end.Event != "done" {
		return &copydb.Error{Code: end.Event}
	}
	return nil
}

func (j *Job) run(ctx context.Context, started time.Time) (Line, error) {
	// The unit already allows one run at a time; this also covers two units with one folder.
	folder, err := os.OpenRoot(j.Folder)
	if err != nil {
		return Line{}, copydb.FolderError(err)
	}
	defer folder.Close()
	self, err := folder.Open(".")
	if err != nil {
		return Line{}, copydb.FolderError(err)
	}
	defer self.Close()
	if err := syscall.Flock(int(self.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return Line{}, &copydb.Error{Code: "already_running"}
	}
	os.Remove(filepath.Join(j.Folder, failureFile))
	if err := j.clear(); err != nil {
		return Line{}, err
	}

	if j.pgDirs == nil {
		j.pgDirs = copydb.ClientDirs
	}
	if j.disk == nil {
		j.disk = diskSpace
	}
	if j.lockWait == 0 {
		j.lockWait = lockWait
	}
	if j.bin, err = copydb.ClientDir(j.pgDirs, 0); err != nil {
		return Line{}, err
	}
	j.progress(Line{Phase: "fence"})
	fence, held, err := j.fence(ctx)
	if err != nil {
		return Line{}, err
	}
	defer fence.Close()
	j.reach("fenced", 0)

	name := partialPrefix + rand.Text()
	defer os.RemoveAll(filepath.Join(j.Folder, name))
	dir, err := makeFolder(folder, name)
	if err != nil {
		return Line{}, err
	}
	defer dir.Close()
	c := &capture{job: j, dir: dir, have: map[string]copied{}}
	defer func() { c.dump.Close() }()
	for n := 1; ; n++ {
		m, err := c.attempt(ctx, n)
		// Asked before the outcome is believed: without the fence a missing file proves nothing.
		if lost := fence.Exec("SELECT 1 \\g /dev/null\n"); lost != nil {
			return Line{}, &copydb.Error{Code: "fence_lost"}
		}
		if err != nil {
			return Line{}, err
		}
		if m != nil {
			m.Fence, m.InvocationID, m.StartedAt = held, j.InvocationID, started.UTC()
			return j.finish(ctx, fence, folder, self, name, c, m)
		}
		select {
		case <-time.After(j.retryPause):
		case <-ctx.Done():
			return Line{}, ctx.Err()
		}
	}
}

// makeFolder makes the folder that this run writes in. It is the job's alone until the backup is finished.
// Whatever else runs as the job's user can write in the folder around it, so the job reaches everything through this one opened folder,
// and first makes sure that it is its own.
func makeFolder(parent *os.Root, name string) (*os.Root, error) {
	if err := parent.Mkdir(name, 0o700); err != nil {
		return nil, copydb.FolderError(err)
	}
	dir, err := copydb.OpenFolder(parent, name)
	if err != nil {
		return nil, &copydb.Error{Code: "folder_changed", Detail: err.Error()}
	}
	if info, err := dir.Stat("."); err != nil || info.Mode().Perm() != 0o700 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
		dir.Close()
		return nil, &copydb.Error{Code: "folder_changed"}
	}
	return dir, nil
}

func (j *Job) progress(l Line) { j.out.progress(l) }

func (j *Job) reach(point string, attempt int) {
	if j.hook != nil {
		j.hook(point, attempt)
	}
}

// finishedMode is that of a finished backup's folder. Its group reads it.
const finishedMode = 0o750

var finishedName = regexp.MustCompile(`^\d{8}T\d{6}Z-[a-z2-7]{8}(\.not-complete)?$`)

// IsFinished: the name of a finished backup's folder, and nothing that could be a path.
func IsFinished(name string) bool { return finishedName.MatchString(name) }

// clear removes what killed runs had not finished and lists the finished backups of earlier runs. Those
// wait until this run has reported its own: a complete one goes only for another complete one, and is
// never given up for room; one that is not complete goes for any, and makes room when the disk needs it.
// So the folder never fills up with backups that were not sent, and a run that fails costs nothing.
func (j *Job) clear() error {
	list, err := os.ReadDir(j.Folder)
	if err != nil {
		return copydb.FolderError(err)
	}
	j.old, j.oldNotComplete, j.waiting, j.removed = nil, nil, false, 0
	for _, e := range list {
		path := filepath.Join(j.Folder, e.Name())
		if finishedName.MatchString(e.Name()) && j.ordered(e.Name()) && j.remove([]string{path}) == 1 {
			j.removed++
			continue
		}
		switch {
		case strings.HasPrefix(e.Name(), partialPrefix):
			if err := os.RemoveAll(path); err != nil {
				return copydb.FolderError(err)
			}
		case !finishedName.MatchString(e.Name()):
		case j.beingSent(path):
			j.waiting = true
		case strings.HasSuffix(e.Name(), copydb.NotCompleteSuffix):
			j.oldNotComplete = append(j.oldNotComplete, path)
		default:
			j.old, j.waiting = append(j.old, path), true
		}
	}
	return nil
}

// ordered: SHISO wants this backup gone, which it was never told about and so cannot send. The agent says
// so with an empty file remove-<name>. Only names that are in the backup folder are looked for.
func (j *Job) ordered(name string) bool {
	_, err := os.Lstat(filepath.Join(j.Request, "remove-"+name))
	return err == nil
}

// unsent is a complete backup of an earlier run that nobody is sending, "" when there is none.
func (j *Job) unsent() string {
	for _, path := range j.old {
		if !j.beingSent(path) {
			return filepath.Base(path)
		}
	}
	return ""
}

func (j *Job) beingSent(backup string) bool {
	_, err := os.Lstat(filepath.Join(j.Request, SendingMark+filepath.Base(backup)))
	return !errors.Is(err, fs.ErrNotExist) // when in doubt it is
}

// remove looks for the mark again: the transfer may have begun during this run. The finished name
// goes first, so that a kill leaves nothing that looks like a whole backup. What does not go now goes
// in the next run. It returns how many went.
func (j *Job) remove(backups []string) (gone int) {
	for _, path := range backups {
		unfinished := filepath.Join(j.Folder, partialPrefix+rand.Text())
		if !j.beingSent(path) && os.Rename(path, unfinished) == nil {
			gone++
			os.Chmod(unfinished, 0o700) // unfinished again: what a kill leaves of it is not the group's to read
			j.reach("removing", 0)
			os.RemoveAll(unfinished)
		}
	}
	return gone
}

// fence locks the row of Odoo's autovacuum job, as Odoo's scheduler does while the job runs: the
// scheduler skips it and "Run manually" is refused. NO KEY UPDATE lets others still refer to the row,
// so a trigger for the job can be added meanwhile. Waiting for the lock is waiting for a running
// cleanup, in short tries: a server notices a killed client only when its query ends.
func (j *Job) fence(ctx context.Context) (*copydb.Session, copydb.Fence, error) {
	deadline := time.Now().Add(j.fenceWait)
	for {
		s, err := j.DB.Open(ctx, j.bin, fenceApp)
		if err != nil {
			return nil, copydb.Fence{}, err
		}
		var id int64
		rows := func(query string) (n int, err error) {
			err = s.Rows(query, func(f []string) error { n++; id, _ = strconv.ParseInt(f[0], 10, 64); return nil })
			return n, err
		}
		found := 0
		err = s.Exec(fmt.Sprintf("SET lock_timeout = %d;\n", fenceTry.Milliseconds()))
		if err == nil { // before the transaction, which would keep ir_model_data locked until the backup is finished
			found, err = rows(`SELECT c.id FROM public.ir_cron c JOIN public.ir_model_data d ON d.res_id = c.id
 AND d.model = 'ir.cron' AND d.module = 'base' AND d.name = 'autovacuum_job'`)
		}
		if err == nil && found == 1 {
			err = s.Exec("BEGIN ISOLATION LEVEL READ COMMITTED READ WRITE;\n")
		}
		if err == nil && found == 1 {
			found, err = rows(fmt.Sprintf("SELECT id FROM public.ir_cron WHERE id = %d FOR NO KEY UPDATE", id))
		}
		if err == nil && found == 1 {
			return s, copydb.Fence{Kind: "ir_cron row lock", CronID: id, AcquiredAt: time.Now().UTC()}, nil
		}
		s.Close()
		var se *copydb.SQLError
		switch {
		case err == nil:
			return nil, copydb.Fence{}, &copydb.Error{Code: "cleanup_not_found"}
		case !errors.As(err, &se) || se.State != "55P03": // lock_not_available
			return nil, copydb.Fence{}, queryError(err)
		case !time.Now().Before(deadline):
			return nil, copydb.Fence{}, &copydb.Error{Code: "cleanup_busy"}
		}
		select { // the lock can also be refused at once
		case <-time.After(fencePause):
		case <-ctx.Done():
			return nil, copydb.Fence{}, ctx.Err()
		}
	}
}

func queryError(err error) error {
	var se *copydb.SQLError
	if !errors.As(err, &se) {
		return err
	}
	switch se.State {
	case "42P01", "42703", "3F000": // no such table, column or schema
		return &copydb.Error{Code: "not_an_odoo_database", Detail: se.Text}
	case "55P03": // lock_not_available
		return &copydb.Error{Code: "table_locked", Detail: se.Text}
	}
	return &copydb.Error{Code: "database_error", Detail: se.Text}
}

// stored is one attachment file as the snapshot describes it. Rows with the same content share it.
type stored struct {
	ids  []int64
	size []int64  // per row; 0: the row does not say
	sha1 []string // per row
}

// problem compares a copy with every row that points at it.
func (s *stored) problem(c copied) string {
	for i := range s.ids {
		if s.size[i] > 0 && s.size[i] != c.Size {
			return "wrong_size"
		}
		if s.sha1[i] != c.SHA1 {
			return "wrong_hash"
		}
	}
	return ""
}

// capture is what the attempts of one run share. Verified copies are kept from one to the next, so a
// single missing file does not make the job copy everything three times.
type capture struct {
	job  *Job
	dir  *os.Root // see makeFolder
	dump *os.File // of the last attempt
	have map[string]copied
	same map[string]string // the files that had this problem in every attempt so far
}

// attempt makes one backup from one snapshot. It answers no manifest when files were missing or
// damaged and another attempt may do better; the last one backs up everything there is.
func (c *capture) attempt(ctx context.Context, n int) (_ *copydb.Manifest, err error) {
	j := c.job
	last := n == maxAttempts
	j.progress(Line{Phase: "snapshot", Attempt: n})
	ctx, endLocks, err := j.watchLocks(ctx)
	if err != nil {
		return nil, err
	}
	defer endLocks()
	snap, err := j.snapshot(ctx)
	if err != nil {
		if ctx.Err() != nil {
			err = context.Cause(ctx)
		}
		return nil, err
	}
	defer snap.session.Close()
	m := snap.manifest
	m.Attempts = n
	same := maps.Clone(c.same)
	var root *os.Root
	if len(snap.files) > 0 {
		if root, err = openFilestore(j.Data, filepath.Join(j.Filestore, j.DB.Name)); err != nil {
			return nil, &copydb.Error{Code: "files_unreadable", Detail: err.Error()}
		}
		defer root.Close()
	}
	files := c.size(root, snap)
	if err := c.space(files.plus(room{bytes: uint64(max(snap.databaseSize, 0))})); err != nil {
		return nil, err
	}
	if err := c.dir.MkdirAll(copydb.FilesDir, 0o770); err != nil {
		return nil, copydb.FolderError(err)
	}
	ctx, stop := watch(ctx, diskPoll, func() error { // Odoo and others write to this disk meanwhile
		if free, total, err := j.room(); err == nil && !(room{}).fits(free, total) {
			return &copydb.Error{Code: "storage_full"}
		}
		return nil
	})
	defer stop()
	defer func() {
		if err != nil && ctx.Err() != nil {
			err = context.Cause(ctx)
		}
	}()
	j.reach("snapshot", n)

	now, err := j.DB.Open(ctx, j.bin, checkApp)
	if err != nil {
		return nil, err
	}
	defer now.Close()
	dumpCtx, stopDump := context.WithCancel(ctx)
	defer stopDump()
	c.dump.Close()
	if c.dump, err = copydb.CreateFile(c.dir, copydb.DumpFile); err != nil {
		return nil, copydb.FolderError(err)
	}
	var dumpErr copydb.Tail
	dump := exec.CommandContext(dumpCtx, filepath.Join(j.bin, "pg_dump"), "-w", "-Fc", "--snapshot="+snap.id,
		"--lock-wait-timeout="+j.serverLockWait())
	dump.Env, dump.Stdout, dump.Stderr = j.DB.Env(dumpApp), c.dump, &dumpErr
	if m.Database.PostgresVersionNum >= 140000 { // a dump that waits for a table's lock then also ends when this job is killed
		dump.Env = append(dump.Env, "PGOPTIONS=-c client_connection_check_interval=2000")
	}
	if err := copydb.Start(dump); err != nil {
		return nil, &copydb.Error{Code: "dump_failed", Detail: err.Error()}
	}
	dumped, ended := make(chan error, 1), make(chan struct{})
	var end error
	go func() { end = dump.Wait(); close(ended) }()
	go func() {
		changed := snap.changed(now, ended)
		if changed != nil {
			stopDump()
		}
		<-ended              // it may import the snapshot at any time until it ends
		snap.session.Close() // and then no table stays locked while files are still copied
		now.Close()
		if changed != nil {
			end = changed
		}
		dumped <- end
	}()
	defer func() { stopDump(); <-dumped }()
	j.reach("dumping", n)

	err = c.copyAll(ctx, n, root, snap, int64(min(files.bytes, math.MaxInt64)), func() {
		if !last {
			stopDump() // this attempt is already lost
		}
	})
	if err != nil {
		return nil, err
	}
	j.reach("copied", n)
	if err := c.judge(m, last); err != nil {
		return nil, err
	}
	if len(m.Problems) > 0 && !last {
		return nil, nil
	}
	j.progress(Line{Phase: "dump", Attempt: n})
	err = <-dumped
	dumped <- nil
	var known *copydb.Error
	if errors.As(err, &known) {
		if known.Code == "table_changed" && !last {
			c.same = same // this attempt may not have seen the list of the files
			return nil, nil
		}
		return nil, known
	}
	if err != nil {
		if strings.Contains(dumpErr.String(), "No space left on device") {
			return nil, &copydb.Error{Code: "storage_full"}
		}
		return nil, &copydb.Error{Code: "dump_failed", Detail: dumpErr.String()}
	}
	j.reach("dumped", n)
	return m, nil
}

// judge decides after the last attempt whether problems are the database's own old gaps, which make
// a backup "not complete", or a sign that this run went wrong, which is a failure: a file that had
// another problem before, or none, or no file at all.
func (c *capture) judge(m *copydb.Manifest, last bool) error {
	now := map[string]string{}
	missing := 0
	var changed []copydb.Problem
	for _, p := range m.Problems {
		now[p.Name] = p.Problem
		if p.Problem == "missing" {
			missing++
		}
		if c.same != nil && c.same[p.Name] != p.Problem {
			changed = append(changed, p)
		}
	}
	if c.same == nil {
		c.same = now
	}
	maps.DeleteFunc(c.same, func(name, what string) bool { return now[name] != what })
	switch {
	case !last:
		return nil
	case missing > 0 && len(m.Files) == 0:
		return &copydb.Error{Code: "no_files_found"}
	case len(changed) > 0:
		return &copydb.Error{Code: "files_changed", Files: changed}
	}
	return nil
}

// size is what is left to copy, measured on the files: the database's own numbers may be wrong.
func (c *capture) size(root *os.Root, snap *snapshot) (need room) {
	folders := map[string]bool{}
	for name := range snap.files {
		if _, ok := c.have[name]; ok {
			continue
		}
		info, err := root.Lstat(name)
		if err != nil {
			info, err = root.Lstat(name + ".gc")
		}
		if err == nil { // else the copy says what is wrong with it
			need = need.plus(room{uint64(info.Size()), 1})
			folders[filepath.Dir(name)] = true
		}
	}
	return need.plus(room{files: uint64(len(folders))})
}

// space asks for room before the first write. An unsent backup that is not complete makes way when that
// is enough. A complete one never does: the run stops with a reason of its own, so that SHISO sends that
// one first.
func (c *capture) space(need room) error {
	j := c.job
	free, total, err := j.room()
	if err == nil && !need.fits(free, total) && need.fits(free.plus(size(j.oldNotComplete)), total) {
		j.remove(j.oldNotComplete)
		free, total, err = j.room()
	}
	switch {
	case err != nil:
		return copydb.FolderError(err)
	case need.fits(free, total):
		return nil
	case j.waiting:
		return &copydb.Error{Code: "unsent_backup_waiting"}
	}
	return &copydb.Error{Code: "storage_full"}
}

// size is the room that these backups take.
func size(backups []string) (taken room) {
	for _, path := range backups {
		filepath.WalkDir(path, func(_ string, e fs.DirEntry, err error) error {
			if err == nil {
				if info, err := e.Info(); err == nil { // the blocks: a file can claim any size
					taken = taken.plus(room{uint64(info.Sys().(*syscall.Stat_t).Blocks) * 512, 1})
				}
			}
			return nil // what cannot be read makes no room
		})
	}
	return taken
}

// copyAll copies every file of the snapshot that is not there yet and fills in the manifest. It goes
// on past missing and damaged files, so the list is whole. In the last attempt a damaged file is kept as it is.
func (c *capture) copyAll(ctx context.Context, n int, root *os.Root, snap *snapshot, total int64, onProblem func()) error {
	m := snap.manifest
	m.Problems = append(m.Problems, snap.problems...)
	if len(m.Problems) > 0 {
		onProblem()
	}
	names := slices.Sorted(maps.Keys(snap.files))
	l := Line{Phase: "copy", Attempt: n, FilesTotal: len(names), BytesTotal: total}
	for i, name := range names {
		s := snap.files[name]
		got, ok := c.have[name]
		var err error
		if ok {
			err = stillThere(root, name)
		} else if got, err = copyFile(ctx, root, name, c.dir, filepath.Join(copydb.FilesDir, name), c.job.roomFor); err == nil {
			l.Bytes += got.Size
		}
		what := s.problem(got)
		switch {
		case errors.Is(err, fs.ErrNotExist):
			what = "missing"
		case errors.Is(err, copydb.ErrNotPlain):
			return &copydb.Error{Code: "unsupported_storage", Files: []copydb.Problem{{Name: name, Problem: "unsupported_storage", Attachments: s.ids}}}
		case err != nil:
			return err
		}
		if what != "" {
			p := copydb.Problem{Name: name, Problem: what, Attachments: s.ids, ExpectedSHA1: filepath.Base(name)}
			if what != "missing" {
				p.StoredSHA256 = got.SHA256
			}
			m.Problems = append(m.Problems, p)
			delete(c.have, name)
			if n < maxAttempts && what != "missing" { // the next snapshot may not know the file any more
				if err := c.dir.Remove(filepath.Join(copydb.FilesDir, name)); err != nil {
					return copydb.FolderError(err)
				}
			}
			onProblem()
		} else {
			c.have[name] = got
		}
		if what != "missing" {
			m.Files = append(m.Files, copydb.File{Name: name, Size: got.Size, SHA1: got.SHA1, SHA256: got.SHA256, Attachments: s.ids})
			if got.gc {
				m.SetAside++
			}
		}
		l.Files = i + 1
		l.count(m)
		c.job.progress(l)
	}
	for name := range c.have { // copied by an earlier attempt, gone from this snapshot
		if snap.files[name] == nil {
			delete(c.have, name)
			if err := c.dir.Remove(filepath.Join(copydb.FilesDir, name)); err != nil {
				return copydb.FolderError(err)
			}
		}
	}
	return nil
}

// stillThere looks for a file an earlier attempt copied. While the cleanup is paused nothing may take
// it away, so if it is gone something else is at work on the filestore.
func stillThere(root *os.Root, name string) error {
	f, _, err := openStored(root, name)
	if errors.Is(err, fs.ErrNotExist) {
		return &copydb.Error{Code: "files_changed", Files: []copydb.Problem{{Name: name, Problem: "missing"}}}
	}
	if err == nil {
		f.Close()
	}
	return err
}

// count fills in how many files are missing (or kept elsewhere) and how many are damaged. Tables have a
// number of their own: a file that Odoo lost can be accepted, a table without its rows cannot.
func (l *Line) count(m *copydb.Manifest) {
	l.Damaged, l.LeftOut = 0, 0
	for _, p := range m.Problems {
		switch {
		case p.Problem == "left_out":
			l.LeftOut++
		case p.Damaged():
			l.Damaged++
		}
	}
	l.Missing = len(m.Problems) - l.Damaged - l.LeftOut
}

// finish checks the backup against its own dump, writes it down for good, gives it its name and reports it.
// folder is the backup folder, self the same as a file, unfinished the name of c.dir in it.
func (j *Job) finish(ctx context.Context, fence *copydb.Session, folder *os.Root, self *os.File, unfinished string, c *capture, m *copydb.Manifest) (Line, error) {
	j.progress(Line{Phase: "check", Attempt: m.Attempts})
	sum, err := copydb.HashFile(c.dump) // before the check: a change after this moment does not get a valid hash
	if err != nil {
		return Line{}, copydb.FolderError(err)
	}
	m.Dump = copydb.File{Name: copydb.DumpFile, Size: sum.Size, SHA1: sum.SHA1, SHA256: sum.SHA256}
	j.reach("hashed", m.Attempts)
	if err := copydb.CheckDump(ctx, j.bin, c.dump, m, j.tables); err != nil {
		return Line{}, err
	}
	m.Complete, m.FinishedAt = len(m.Problems) == 0, time.Now().UTC()
	event, name := "done", m.Cutoff.Format("20060102T150405Z")+"-"+strings.ToLower(rand.Text()[:8])
	if !m.Complete {
		event, name = "not_complete", name+copydb.NotCompleteSuffix
	}
	manifest, err := copydb.WriteJSON(c.dir, copydb.ManifestFile, m)
	if err != nil {
		return Line{}, err
	}
	dir, err := c.dir.Open(".")
	if err != nil {
		return Line{}, copydb.FolderError(err)
	}
	defer dir.Close()
	own, err := dir.Stat()
	if err != nil {
		return Line{}, copydb.FolderError(err)
	}
	j.reach("checked", m.Attempts)
	if err := unix.Syncfs(int(self.Fd())); err != nil { // one call instead of an fsync per file
		return Line{}, copydb.FolderError(err)
	}
	if err := fence.Exec("SELECT 1 \\g /dev/null\n"); err != nil {
		return Line{}, &copydb.Error{Code: "fence_lost"}
	}
	if err := ctx.Err(); err != nil {
		return Line{}, err
	}
	// Only now, with the name that makes it finished, may the transfer job come in; it reads, and changes nothing.
	if err := dir.Chmod(finishedMode); err != nil {
		return Line{}, copydb.FolderError(err)
	}
	if err := dir.Sync(); err != nil {
		return Line{}, copydb.FolderError(err)
	}
	if err := folder.Rename(unfinished, name); err != nil {
		return Line{}, copydb.FolderError(err)
	}
	if now, err := folder.Lstat(name); err != nil || !os.SameFile(now, own) { // somebody put another one in its place
		gone := partialPrefix + rand.Text()
		folder.Rename(name, gone)
		os.RemoveAll(filepath.Join(j.Folder, gone))
		return Line{}, &copydb.Error{Code: "folder_changed"}
	}
	if err := self.Sync(); err != nil {
		return Line{}, copydb.FolderError(err)
	}
	l := Line{Event: event, Complete: &m.Complete, Attempt: m.Attempts, Files: len(m.Files), Backup: name, ManifestSHA256: manifest, Removed: j.removed, Subscription: m.Subscription}
	l.count(m)
	for _, f := range m.Files {
		l.Bytes += f.Size
	}
	j.out.final(l) // before the old one goes: a kill never leaves only a backup nobody was told about
	j.remove(j.oldNotComplete)
	if m.Complete {
		j.remove(j.old)
	}
	return l, nil
}

// InvocationID has the form of systemd's, which names the cancel file of one run of a job.
var InvocationID = regexp.MustCompile(`^[0-9a-f]{32}$`)

// WatchCancel ends ctx with the error "cancelled" when the agent puts cancel-<invocation id> in dir.
// The ID is this run's, so a request for an earlier run does nothing. The file is never read.
func WatchCancel(ctx context.Context, dir, id string, every time.Duration) (context.Context, func()) {
	return watch(ctx, every, func() error {
		if _, err := os.Lstat(filepath.Join(dir, "cancel-"+id)); err == nil && InvocationID.MatchString(id) {
			return &copydb.Error{Code: "cancelled"}
		}
		return nil
	})
}

// Cancelled says whether ctx ended because somebody asked for it.
func Cancelled(ctx context.Context) bool {
	var e *copydb.Error
	return errors.As(context.Cause(ctx), &e) && e.Code == "cancelled"
}

// watch looks now and then, and ends ctx with the first error it is told.
func watch(ctx context.Context, every time.Duration, look func() error) (context.Context, func()) {
	ctx, cancel := context.WithCancelCause(ctx)
	go func() {
		for ctx.Err() == nil {
			if err := look(); err != nil {
				cancel(err)
			}
			select {
			case <-ctx.Done():
			case <-time.After(every):
			}
		}
	}()
	return ctx, func() { cancel(nil) }
}
