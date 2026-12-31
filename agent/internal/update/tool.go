package update

// restic comes to a server with the setup of backups, after the agent: the agent downloads it from SHISO as it does
// an update, and the root updater puts it in place or takes it away. It trusts the same things as for an update: the
// signed list, and its own copy of the files. Root also decides alone whether backups are set up here.

import (
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/parts"
	"github.com/shiso-dev/shiso/agent/internal/release"
)

// program is what is particular about one program that comes after the agent. Its name, version, file and sum are
// SHISO's signed list's.
type program struct {
	name     string
	neededBy string // the units that run it
	ask      string // the argument that makes it say "<name> <version> ..."
}

// The one so far: the setup of a backup makes a transfer job, the one thing that runs restic.
var tool = program{name: "restic", neededBy: "shiso-job-transfer-e*.service", ask: "version"}

// needed: a unit that runs the program is there.
func needed(units string) bool {
	found, _ := filepath.Glob(filepath.Join(units, tool.neededBy))
	return len(found) > 0
}

// inUse: a transfer job holds the program.
func inUse(path string) bool {
	held, err := parts.Hold(path, syscall.LOCK_EX|syscall.LOCK_NB)
	held.Close()
	return err != nil
}

func exists(path string) bool {
	_, err := os.Lstat(path)
	return err == nil
}

func (s *Stager) toolWanted() bool { return s.Layout.Tool != "" && needed(s.Layout.Units) }

func (s *Stager) toolLeftOver() bool {
	return s.Layout.Tool != "" && !needed(s.Layout.Units) && exists(s.Layout.Tool) && !inUse(s.Layout.Tool)
}

// stageTool stages the program when the release of this very version names another one than the one here.
func (s *Stager) stageTool(ctx context.Context, root *os.Root, manifestRaw, sig []byte) error {
	if !s.toolWanted() {
		return nil
	}
	m, err := release.VerifyInstalled(manifestRaw, sig, []ed25519.PublicKey{s.Key, s.NextKey}, s.Version, s.GOOS, s.GOARCH, tool.name)
	if errors.Is(err, release.ErrOtherVersion) || errors.Is(err, release.ErrNoTool) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("not staging %s: %w", tool.name, err)
	}
	name := release.ToolFile(tool.name, s.GOOS, s.GOARCH)
	if f, err := os.Open(s.Layout.Tool); err == nil {
		sum, n, err := release.Digest(f, release.MaxBinaryBytes)
		f.Close()
		if err == nil && m.CheckFile(name, sum, n) == nil || inUse(s.Layout.Tool) {
			return nil
		}
	}
	if err := root.MkdirAll(stagedDir, 0o700); err != nil {
		return err
	}
	s.clearStaged(root)
	err = s.download(ctx, root, m, name)
	s.toolTried = !errors.Is(err, errNotPublished) // SHISO does not have it yet: ask again in a minute
	if err == nil {
		err = s.hand(root, m.Version, manifestRaw, sig)
	}
	if err != nil {
		s.clearStaged(root)
		return err
	}
	s.Log.Info("staged a program for the updater", "program", tool.name, "version", m.Files[name].Version)
	return nil
}

// toolDue: the setup of backups has just come and the program has not: do not wait for the next check.
func (s *Stager) toolDue() bool {
	if !s.toolWanted() || exists(s.Layout.Tool) {
		s.toolTried = false
		return false
	}
	return !s.toolTried
}

// wait sleeps for d, or less when the program is due.
func (s *Stager) wait(ctx context.Context, sleep func(context.Context, time.Duration) error, d time.Duration) error {
	if s.Layout.Tool == "" {
		return sleep(ctx, d)
	}
	for d > 0 {
		step := min(d, time.Minute)
		if err := sleep(ctx, step); err != nil {
			return err
		}
		if d -= step; s.toolDue() {
			break
		}
	}
	return nil
}

// tool is the root half. A refusal is only logged: last-update.json says what became of the agent's own update.
func (a *Applier) tool(ctx context.Context, root *os.Root) (Result, error) {
	held, err := parts.Hold(a.Layout.Tool, syscall.LOCK_EX|syscall.LOCK_NB)
	if err != nil {
		a.Log.Info("a transfer job uses the program: it stays as it is for now", "program", tool.name, "detail", err.Error())
		return Result{Outcome: OutcomeNone}, nil
	}
	defer held.Close()
	if !needed(a.Layout.Units) {
		return Result{Outcome: OutcomeNone}, gone(os.Remove(a.Layout.Tool))
	}
	name := release.ToolFile(tool.name, a.GOOS, a.GOARCH)
	if _, err := root.Lstat(stagedDir + "/" + name); err != nil {
		return Result{Outcome: OutcomeNone}, nil
	}
	work := a.path("work")
	os.RemoveAll(work)
	if err := os.Mkdir(work, 0o700); err != nil {
		return Result{}, err
	}
	defer os.RemoveAll(work)
	version, err := a.placeTool(ctx, root, work, name)
	if err != nil {
		a.Log.Warn("the program was refused; nothing was changed", "program", tool.name, "reason", release.CodeOf(err), "detail", err.Error())
		return Result{Outcome: OutcomeRefused, Reason: release.CodeOf(err), Detail: err.Error()}, nil
	}
	a.Log.Info("the program is in place", "program", tool.name, "version", version)
	return Result{Outcome: OutcomeNone}, nil
}

func (a *Applier) placeTool(ctx context.Context, root *os.Root, work, name string) (string, error) {
	limits := map[string]int64{release.ManifestFile: release.MaxManifestBytes, release.SignatureFile: release.MaxSignatureBytes, name: release.MaxBinaryBytes}
	for file, limit := range limits {
		if err := copyIn(root, stagedDir+"/"+file, filepath.Join(work, file), limit); err != nil {
			return "", fmt.Errorf("%s: %w", file, err)
		}
	}
	manifestRaw, err1 := os.ReadFile(filepath.Join(work, release.ManifestFile))
	sig, err2 := os.ReadFile(filepath.Join(work, release.SignatureFile))
	if err := errors.Join(err1, err2); err != nil {
		return "", err
	}
	m, err := release.VerifyInstalled(manifestRaw, sig, []ed25519.PublicKey{a.Key, a.NextKey}, a.Version, a.GOOS, a.GOARCH, tool.name)
	if err != nil {
		return "", err
	}
	f, err := os.Open(filepath.Join(work, name))
	if err != nil {
		return "", err
	}
	defer f.Close()
	sum, n, err := release.Digest(f, m.Files[name].Size)
	if err == nil {
		err = m.CheckFile(name, sum, n)
	}
	if err != nil {
		return "", err
	}
	version := m.Files[name].Version
	return version, install(ctx, filepath.Join(work, name), a.Layout.Tool, version)
}

// install writes the program beside its place, asks it for its version and only then moves it there.
func install(ctx context.Context, src, dst, version string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	beside := dst + ".new"
	if err := writeNew(beside, in, 0o755, release.MaxBinaryBytes); err != nil {
		return err
	}
	defer os.Remove(beside) // gone already after the rename
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, beside, tool.ask)
	cmd.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	out, err := cmd.Output()
	if err != nil {
		return fmt.Errorf("%s does not run: %w", tool.name, err)
	}
	if !strings.HasPrefix(string(out), tool.name+" "+version+" ") {
		return fmt.Errorf("%s does not say version %q", tool.name, version)
	}
	if err := os.Rename(beside, dst); err != nil {
		return err
	}
	return syncDir(filepath.Dir(dst))
}

func gone(err error) error {
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}
