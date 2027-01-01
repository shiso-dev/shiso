package update

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"syscall"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/release"
)

type Outcome string

const (
	OutcomeNone       Outcome = "none" // no request and nothing to recover
	OutcomeCommitted  Outcome = "committed"
	OutcomeRefused    Outcome = "refused"
	OutcomeRolledBack Outcome = "rolled_back"
	OutcomeWaiting    Outcome = "waiting" // a deploy is under way: the request stays
)

// Result of one run of the updater.
type Result struct {
	Outcome Outcome
	Version string // the release the request was about
	Reason  string
	Detail  string
}

// Applier is the root half (`shiso-agent apply-update`). Version and Key are those of the binary
// that is installed now and runs this code; nothing the agent wrote can change them.
type Applier struct {
	Layout        Layout
	Key           ed25519.PublicKey // nil: this build has no valid release key, so it refuses everything
	NextKey       ed25519.PublicKey // the offline spare, or nil (REL-12)
	Version       string
	GOOS, GOARCH  string
	Sys           Services
	HealthTimeout time.Duration // how long the new agent has to heartbeat; default 90 s
	Poll          time.Duration // default 1 s
	Log           *slog.Logger

	AfterCopy func() // test seam: runs after the staged files were copied, before they are verified
	StopAfter string // test seam: stop dead after this phase, as a killed updater would
}

// maxJournalBytes is the largest journal the updater copies before a swap: room for five thousand
// tasks of the largest size (192 KiB), and no way to fill a disk. A larger one stops the update.
const maxJournalBytes = 1 << 30

var errStopped = errors.New("stopped for a test")

// pending is the updater's own record of an update in flight, in the root-only directory. If the
// updater is killed, the next run finds it and rolls back (or finishes the cleanup of a commit).
type pending struct {
	Phase         string   `json:"phase"` // swapping | probation | committed
	From          string   `json:"from"`
	To            string   `json:"to"`
	Helper        bool     `json:"helper"`         // the helper is installed here and is swapped with the agent
	JournalBefore string   `json:"journal_before"` // "snapshot" (a copy is in the root directory) | "absent"
	UID           int      `json:"uid"`
	GID           int      `json:"gid"`
	Swapped       []string `json:"swapped"` // binaries the updater began to replace
}

func (a *Applier) path(name string) string { return filepath.Join(a.Layout.RootDir, name) }

func (a *Applier) bin(file string) string {
	if release.IsHelperFile(file) {
		return a.Layout.HelperBin
	}
	return a.Layout.AgentBin
}

func (a *Applier) savePending(p pending) error {
	raw, _ := json.Marshal(p)
	tmp := a.path("pending.json.tmp")
	if err := writeNew(tmp, bytes.NewReader(raw), 0o600, 1<<20); err != nil {
		return err
	}
	if err := os.Rename(tmp, a.path("pending.json")); err != nil {
		return err
	}
	return syncDir(a.Layout.RootDir)
}

func (a *Applier) loadPending() (pending, bool, error) {
	raw, err := os.ReadFile(a.path("pending.json"))
	if errors.Is(err, os.ErrNotExist) {
		return pending{}, false, nil
	}
	var p pending
	if err == nil {
		err = json.Unmarshal(raw, &p)
	}
	return p, err == nil, err
}

func (a *Applier) record(root *os.Root, outcome Outcome, version, reason, detail string) {
	raw, _ := json.Marshal(Last{string(outcome), version, a.Version, reason, detail, time.Now().UTC()})
	if err := putRoot(root, lastUpdateName, raw, 0o644); err != nil {
		a.Log.Error("cannot record the outcome", "error", err)
	}
}

func (a *Applier) failedVersions() []string {
	var list []string
	if raw, err := os.ReadFile(a.path("failed-versions.json")); err == nil {
		_ = json.Unmarshal(raw, &list)
	}
	return list
}

func (a *Applier) markFailed(version string) {
	list := a.failedVersions()
	if !slices.Contains(list, version) {
		raw, _ := json.Marshal(append(list, version))
		if err := writeNew(a.path("failed-versions.json"), bytes.NewReader(raw), 0o600, 1<<20); err != nil {
			a.Log.Error("cannot remember the failed version", "error", err)
		}
	}
}

// Apply runs one update: it recovers from a killed run first, then handles the staged request.
// The request is consumed on every path, so a refused or failed release is not tried in a loop.
func (a *Applier) Apply(ctx context.Context) (Result, error) {
	if a.HealthTimeout == 0 {
		a.HealthTimeout = 90 * time.Second
	}
	if a.Poll == 0 {
		a.Poll = time.Second
	}
	root, err := os.OpenRoot(a.Layout.StateDir)
	if err != nil {
		return Result{}, err
	}
	defer root.Close()
	if err := os.MkdirAll(a.Layout.RootDir, 0o700); err != nil {
		return Result{}, err
	}
	if p, ok, err := a.loadPending(); err != nil {
		return Result{}, fmt.Errorf("the update state is unreadable: %w", err)
	} else if ok {
		defer a.consume(root)
		return a.recoverRun(root, p)
	}
	a.dropLeftovers()
	if _, err := root.Lstat(requestName); errors.Is(err, os.ErrNotExist) {
		return Result{Outcome: OutcomeNone}, nil
	} else if err != nil { // a link that leads out of the state directory
		a.consume(root)
		return Result{Outcome: OutcomeNone}, nil
	}
	// The job that opens a closed Odoo again is this program. The request stays, and nothing is changed.
	if why := a.deployUnderway(); why != "" {
		return Result{Outcome: OutcomeWaiting, Detail: why}, nil
	}
	defer a.consume(root)
	staged := stagedDir + "/" + release.BinaryFiles(a.GOOS, a.GOARCH)[0]
	if _, err := root.Lstat(staged); errors.Is(err, os.ErrNotExist) && a.Layout.Tool != "" {
		return a.tool(ctx, root) // nothing of the agent's own was staged
	}
	return a.apply(ctx, root)
}

// deployUnderway says why the agent may not be replaced now, "" when it may.
func (a *Applier) deployUnderway() string {
	marks, err := os.ReadDir(a.Layout.Closed)
	switch {
	case err != nil && !errors.Is(err, os.ErrNotExist):
		return "nobody can say whether a deploy keeps an Odoo closed: " + err.Error()
	case len(marks) > 0:
		return "a deploy keeps a service closed: " + filepath.Join(a.Layout.Closed, marks[0].Name())
	}
	environments, err := os.ReadDir(a.Layout.Deploys)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return "nobody can say whether a deploy runs: " + err.Error()
	}
	for _, environment := range environments {
		path := filepath.Join(a.Layout.Deploys, environment.Name(), deploy.RunFile)
		raw, err := os.ReadFile(path)
		// Not a folder of an environment, or one without a run yet.
		if errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ENOTDIR) {
			continue
		}
		if run, parsed := deploy.ParseRun(raw); err != nil || parsed != nil || run.Phase != deploy.RunDone {
			return "a deploy is not ended, or its record cannot be read: " + path
		}
	}
	return ""
}

// waitBetween is how long the updater waits for a deploy before it looks again.
const waitBetween = 30 * time.Second

// ApplyWhenFree is Apply, which waits for as long as a deploy is under way. It does not end meanwhile: the unit that
// watches the request would start the updater again at once, until systemd gives up on it.
func (a *Applier) ApplyWhenFree(ctx context.Context, pause func(context.Context, time.Duration) error) (Result, error) {
	res, err := a.Apply(ctx)
	if err != nil || res.Outcome != OutcomeWaiting {
		return res, err
	}
	a.Log.Info("the update waits for a deploy to end", "why", res.Detail)
	for err == nil && res.Outcome == OutcomeWaiting {
		if err := pause(ctx, waitBetween); err != nil {
			return res, err
		}
		res, err = a.Apply(ctx)
	}
	a.Log.Info("no deploy is under way any more: the update goes on")
	return res, err
}

// consume removes the request and everything staged, whatever happened to it and whatever stands
// there: while the request exists, the path unit starts the updater again.
func (a *Applier) consume(root *os.Root) {
	if fi, err := root.Lstat(updateDir); err == nil && fi.Mode()&os.ModeSymlink != 0 {
		removeRoot(root, updateDir) // the link, not what it leads to; the agent makes its folder again
	}
	_ = root.RemoveAll(stagedDir)
}

// dropLeftovers removes files of an earlier run that ended without a pending record: a .prev
// next to a binary that was never replaced, a copy, a snapshot.
func (a *Applier) dropLeftovers() {
	for _, file := range release.BinaryFiles(a.GOOS, a.GOARCH) {
		os.Remove(a.bin(file) + ".prev")
	}
	os.Remove(a.path("journal.snapshot"))
	os.RemoveAll(a.path("work"))
}

func (a *Applier) refuse(root *os.Root, version, reason string, cause error) (Result, error) {
	a.Log.Warn("update refused; nothing was changed", "version", version, "reason", reason, "detail", cause.Error())
	a.record(root, OutcomeRefused, version, reason, cause.Error())
	return Result{Outcome: OutcomeRefused, Version: version, Reason: reason, Detail: cause.Error()}, nil
}

func (a *Applier) helperInstalled() bool {
	fi, err := os.Lstat(a.Layout.HelperBin)
	return err == nil && fi.Mode().IsRegular()
}

func (a *Applier) apply(ctx context.Context, root *os.Root) (Result, error) {
	work := a.path("work")
	os.RemoveAll(work)
	if err := os.Mkdir(work, 0o700); err != nil {
		return Result{}, err
	}
	defer os.RemoveAll(work)

	// 1. A copy only root can write, so that what is verified is what is installed.
	limits := map[string]int64{release.ManifestFile: release.MaxManifestBytes, release.SignatureFile: release.MaxSignatureBytes}
	for _, name := range append([]string{release.ManifestFile, release.SignatureFile}, release.BinaryFiles(a.GOOS, a.GOARCH)...) {
		limit, ok := limits[name]
		if !ok {
			limit = release.MaxBinaryBytes
		}
		if err := copyIn(root, stagedDir+"/"+name, filepath.Join(work, name), limit); err != nil {
			return a.refuse(root, "", "staged_unusable", fmt.Errorf("%s: %w", name, err))
		}
	}
	if a.AfterCopy != nil {
		a.AfterCopy()
	}

	// 2. Verify the copy with the key of the installed binary; the agent's verdict is not asked.
	manifestRaw, err1 := os.ReadFile(filepath.Join(work, release.ManifestFile))
	sig, err2 := os.ReadFile(filepath.Join(work, release.SignatureFile))
	if err := errors.Join(err1, err2); err != nil {
		return Result{}, err
	}
	m, err := release.VerifyBundleKeys(manifestRaw, sig, []ed25519.PublicKey{a.Key, a.NextKey}, a.Version, a.GOOS, a.GOARCH)
	if err != nil {
		return a.refuse(root, "", release.CodeOf(err), err)
	}
	if slices.Contains(a.failedVersions(), m.Version) {
		return a.refuse(root, m.Version, "previously_failed", fmt.Errorf("%s was rolled back on this host before", m.Version))
	}
	for _, name := range release.BinaryFiles(a.GOOS, a.GOARCH) {
		f, err := os.Open(filepath.Join(work, name))
		if err != nil {
			return Result{}, err
		}
		sum, n, err := release.Digest(f, m.Files[name].Size)
		f.Close()
		if err == nil {
			err = m.CheckFile(name, sum, n)
		}
		if err != nil {
			return a.refuse(root, m.Version, release.CodeOf(err), err)
		}
	}

	// 3. Swap. From here on every failure rolls back.
	p := pending{Phase: "swapping", From: a.Version, To: m.Version, Helper: a.helperInstalled(), JournalBefore: "absent"}
	if fi, err := root.Lstat(JournalName); err == nil {
		p.JournalBefore = "snapshot"
		if st, ok := fi.Sys().(*syscall.Stat_t); ok {
			p.UID, p.GID = int(st.Uid), int(st.Gid)
		}
	}
	if err := a.savePending(p); err != nil {
		return Result{}, err
	}
	a.Log.Info("applying the release", "from", a.Version, "to", m.Version, "helper", p.Helper)
	if a.StopAfter == "pending" {
		return Result{}, errStopped
	}
	if err := a.Sys.Stop(AgentUnit); err != nil {
		return a.rollback(root, p, "stop_failed", err)
	}
	if a.StopAfter == "stopped" {
		return Result{}, errStopped
	}
	if p.JournalBefore == "snapshot" {
		if err := a.snapshot(root); err != nil {
			return a.rollback(root, p, "snapshot_failed", err)
		}
	}
	if a.StopAfter == "snapshot" {
		return Result{}, errStopped
	}
	for _, name := range release.BinaryFiles(a.GOOS, a.GOARCH) {
		if release.IsHelperFile(name) && !p.Helper {
			continue
		}
		p.Swapped = append(p.Swapped, name)
		if err := a.savePending(p); err != nil {
			return a.rollback(root, p, "swap_failed", err)
		}
		if err := installBinary(filepath.Join(work, name), a.bin(name)); err != nil {
			return a.rollback(root, p, "swap_failed", err)
		}
		if a.StopAfter == "swapped:"+name {
			return Result{}, errStopped
		}
	}

	// 4. Probation: the new agent heartbeats but takes no tasks until we say so.
	token := make([]byte, 16)
	if _, err := rand.Read(token); err != nil {
		return a.rollback(root, p, "swap_failed", err)
	}
	prob := Probation{Version: m.Version, Token: hex.EncodeToString(token)}
	raw, _ := json.Marshal(prob)
	removeRoot(root, healthName)
	if err := putRoot(root, probationName, raw, 0o644); err != nil {
		return a.rollback(root, p, "swap_failed", err)
	}
	p.Phase = "probation"
	if err := a.savePending(p); err != nil {
		return a.rollback(root, p, "swap_failed", err)
	}
	if p.Helper {
		if err := a.Sys.Restart(HelperUnit); err != nil {
			return a.rollback(root, p, "helper_restart_failed", err)
		}
	}
	if err := a.Sys.Start(AgentUnit); err != nil {
		return a.rollback(root, p, "agent_start_failed", err)
	}
	if a.StopAfter == "started" {
		return Result{}, errStopped
	}
	if reason, err := a.waitHealthy(ctx, root, prob, p.Helper); err != nil {
		return a.rollback(root, p, reason, err)
	}
	return a.commit(root, p)
}

func (a *Applier) readHealth(root *os.Root) (Probation, bool) {
	f, _, err := openRegular(root, healthName, 4096)
	if err != nil {
		return Probation{}, false
	}
	defer f.Close()
	var h Probation
	err = json.NewDecoder(io.LimitReader(f, 4096)).Decode(&h)
	return h, err == nil
}

// waitHealthy returns nil when the new agent wrote the health file for this probation (it made a
// signed heartbeat that reported the new version), and a reason otherwise: the unit left the
// active state or got a new process (it exited and systemd restarted it), or time ran out.
func (a *Applier) waitHealthy(ctx context.Context, root *os.Root, want Probation, helper bool) (string, error) {
	deadline := time.Now().Add(a.HealthTimeout)
	pid := 0
	for {
		if h, ok := a.readHealth(root); ok && h == want {
			if helper {
				if st, err := a.Sys.State(HelperUnit); err != nil || st.Active != "active" {
					return "helper_not_active", fmt.Errorf("the helper is %q after the restart (%v)", st.Active, err)
				}
			}
			return "", nil
		}
		if st, err := a.Sys.State(AgentUnit); err == nil {
			switch {
			case st.Active != "active":
				return "new_agent_exited", fmt.Errorf("the new agent is %q, not running", st.Active)
			case pid == 0:
				pid = st.MainPID
			case st.MainPID != pid:
				return "new_agent_exited", fmt.Errorf("the new agent's process changed (%d to %d): it exited and was restarted", pid, st.MainPID)
			}
		}
		if time.Now().After(deadline) {
			return "health_timeout", fmt.Errorf("the new agent did not report healthy within %s", a.HealthTimeout)
		}
		select {
		case <-ctx.Done():
			return "interrupted", ctx.Err()
		case <-time.After(a.Poll):
		}
	}
}

func (a *Applier) commit(root *os.Root, p pending) (Result, error) {
	p.Phase = "committed" // the point of no return: a killed updater only cleans up from here
	if err := a.savePending(p); err != nil {
		return a.rollback(root, p, "commit_failed", err)
	}
	if a.StopAfter == "commit" {
		return Result{}, errStopped
	}
	removeRoot(root, probationName)
	removeRoot(root, healthName)
	a.record(root, OutcomeCommitted, p.To, "", "")
	a.cleanup(p)
	a.Log.Info("update committed", "from", p.From, "to", p.To)
	return Result{Outcome: OutcomeCommitted, Version: p.To}, nil
}

func (a *Applier) cleanup(p pending) {
	for _, file := range p.Swapped {
		os.Remove(a.bin(file) + ".prev")
	}
	os.Remove(a.path("journal.snapshot"))
	os.Remove(a.path("pending.json"))
}

// recoverRun settles the update a killed run left behind.
func (a *Applier) recoverRun(root *os.Root, p pending) (Result, error) {
	a.Log.Warn("an earlier update run did not finish", "phase", p.Phase, "to", p.To)
	if p.Phase == "committed" {
		removeRoot(root, probationName)
		removeRoot(root, healthName)
		a.record(root, OutcomeCommitted, p.To, "", "")
		a.cleanup(p)
		return Result{Outcome: OutcomeCommitted, Version: p.To}, nil
	}
	return a.rollback(root, p, "interrupted_update", errors.New("the updater was stopped before the new agent was confirmed healthy"))
}

// rollback puts the previous agent and helper and the journal back, from local copies only, and
// restarts them. If it cannot finish, the pending record stays and the next run tries again.
func (a *Applier) rollback(root *os.Root, p pending, reason string, cause error) (Result, error) {
	a.Log.Error("rolling back", "version", p.To, "reason", reason, "detail", cause.Error())
	if err := a.Sys.Stop(AgentUnit); err != nil {
		a.Log.Warn("cannot stop the agent before the rollback", "error", err)
	}
	var errs []error
	for _, file := range p.Swapped {
		bin := a.bin(file)
		if _, err := os.Lstat(bin + ".prev"); err == nil {
			errs = append(errs, os.Rename(bin+".prev", bin))
		}
	}
	if len(p.Swapped) > 0 {
		errs = append(errs, syncDir(filepath.Dir(a.Layout.AgentBin)))
	}
	errs = append(errs, a.restoreJournal(root, p))
	removeRoot(root, probationName)
	removeRoot(root, healthName)
	if err := errors.Join(errs...); err != nil {
		return Result{}, fmt.Errorf("the rollback is incomplete and will be retried: %w", err)
	}
	a.markFailed(p.To)
	if p.Helper {
		if err := a.Sys.Restart(HelperUnit); err != nil {
			a.Log.Error("cannot restart the helper after the rollback", "error", err)
		}
	}
	if err := a.Sys.Start(AgentUnit); err != nil {
		a.Log.Error("cannot start the agent after the rollback", "error", err)
	}
	a.record(root, OutcomeRolledBack, p.To, reason, cause.Error())
	a.cleanup(p)
	return Result{Outcome: OutcomeRolledBack, Version: p.To, Reason: reason, Detail: cause.Error()}, nil
}

// snapshot copies journal.db while the agent is stopped.
func (a *Applier) snapshot(root *os.Root) error {
	tmp := a.path("journal.snapshot.tmp")
	if err := copyIn(root, JournalName, tmp, maxJournalBytes); err != nil {
		return fmt.Errorf("snapshot of the journal: %w", err)
	}
	if err := os.Rename(tmp, a.path("journal.snapshot")); err != nil {
		return err
	}
	return syncDir(a.Layout.RootDir)
}

// restoreJournal puts the pre-update journal back (so an old binary never meets a schema a new
// one migrated), owned by the agent user, through a temporary name and one rename. When there was
// no journal before the update, whatever the new agent created is removed.
func (a *Applier) restoreJournal(root *os.Root, p pending) error {
	if p.JournalBefore != "snapshot" {
		removeRoot(root, JournalName)
		return nil
	}
	snap, err := os.Open(a.path("journal.snapshot"))
	if errors.Is(err, os.ErrNotExist) {
		return nil // the update stopped before the snapshot was finished: the journal was not touched
	}
	if err != nil {
		return err
	}
	defer snap.Close()
	const tmp = JournalName + ".restore"
	removeRoot(root, tmp)
	f, err := root.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return err
	}
	_, err = io.Copy(f, snap)
	if err == nil {
		err = f.Chown(p.UID, p.GID)
	}
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = root.Rename(tmp, JournalName)
	}
	if err != nil {
		removeRoot(root, tmp)
		return fmt.Errorf("restoring the journal: %w", err)
	}
	return nil
}

// installBinary replaces bin with the file at src, keeping the old one as bin.prev. Both copies
// are made inside bin's own directory and the replacement is one rename, so there is never a
// moment without a complete binary at bin, and a rename never crosses a filesystem.
func installBinary(src, bin string) error {
	dir := filepath.Dir(bin)
	staged := filepath.Join(dir, "."+filepath.Base(bin)+".new")
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	if err := writeNew(staged, io.LimitReader(in, release.MaxBinaryBytes+1), 0o755, release.MaxBinaryBytes); err != nil {
		return err
	}
	cur, err := os.Open(bin)
	if err != nil {
		os.Remove(staged)
		return err
	}
	defer cur.Close()
	if err := writeNew(bin+".prev", io.LimitReader(cur, release.MaxBinaryBytes+1), 0o755, release.MaxBinaryBytes); err != nil {
		os.Remove(staged)
		return err
	}
	if err := os.Rename(staged, bin); err != nil {
		os.Remove(staged)
		return err
	}
	return syncDir(dir)
}
