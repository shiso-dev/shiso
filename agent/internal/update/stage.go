package update

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math/rand/v2"
	"net/http"
	"os"
	"syscall"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/release"
)

// CheckEvery is the cadence of the release check, +-20 % jitter. The first check is at start.
const CheckEvery = 15 * time.Minute

// errNotPublished: the platform has no signed release (nothing built, or built unsigned). Not a
// fault: there is simply nothing to update to.
var errNotPublished = errors.New("no signed release is published")

// Stager is the unprivileged half. It downloads the release the platform serves, verifies it with
// the compiled-in key, and stages it; it changes nothing else. The root updater repeats every
// check on its own copy, so a wrong decision here cannot install anything.
type Stager struct {
	Layout       Layout
	BaseURL      string // https://host[:port]
	HTTP         *http.Client
	Key          ed25519.PublicKey // never nil here: with no valid key nobody constructs a Stager
	NextKey      ed25519.PublicKey // the offline spare, or nil (REL-12)
	Version      string            // the version running now
	GOOS, GOARCH string
	Log          *slog.Logger
	Busy         func() bool // a task is in flight: try again at the next check
	Hold         func() bool // the agent is in probation after an update: do not stage another
	Sleep        func(context.Context, time.Duration) error
	NoUpdates    bool // auto_update = "off": the program that comes with this agent still arrives
	toolTried    bool // it was downloaded since it went missing: the next try keeps the usual pace
}

func (s *Stager) client() *http.Client {
	c := &http.Client{Timeout: 15 * time.Minute}
	if s.HTTP != nil {
		copied := *s.HTTP
		c = &copied
	}
	// The release files are public, but a redirect would still move the trust to another host.
	c.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	return c
}

func (s *Stager) get(ctx context.Context, name string, limit int64) (io.ReadCloser, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, s.BaseURL+"/agent/v1/dist/"+name, nil)
	if err != nil {
		return nil, err
	}
	resp, err := s.client().Do(req)
	if err != nil {
		return nil, err
	}
	if resp.StatusCode != http.StatusOK {
		resp.Body.Close()
		if resp.StatusCode == http.StatusNotFound {
			return nil, errNotPublished
		}
		return nil, fmt.Errorf("GET %s answered %d", name, resp.StatusCode)
	}
	return struct {
		io.Reader
		io.Closer
	}{io.LimitReader(resp.Body, limit+1), resp.Body}, nil
}

func (s *Stager) getBytes(ctx context.Context, name string, limit int64) ([]byte, error) {
	body, err := s.get(ctx, name, limit)
	if err != nil {
		return nil, err
	}
	defer body.Close()
	data, err := io.ReadAll(body)
	if err == nil && int64(len(data)) > limit {
		err = fmt.Errorf("%s is longer than %d bytes", name, limit)
	}
	return data, err
}

func ignoreNotPublished(err error) error {
	if errors.Is(err, errNotPublished) {
		return nil
	}
	return err
}

// Check looks for a newer release once and stages it. It returns the staged version, or "" when
// there is nothing to do (up to date, busy, a request already waiting, rolled back before).
func (s *Stager) Check(ctx context.Context) (string, error) {
	root, err := os.OpenRoot(s.Layout.StateDir)
	if err != nil {
		return "", err
	}
	defer root.Close()
	if s.Hold != nil && s.Hold() {
		return "", nil
	}
	if _, err := root.Lstat(requestName); err == nil {
		return "", nil // staged and waiting for the updater
	}
	if s.toolLeftOver() {
		return "", s.request(root, s.Version) // nothing staged: root takes the program away
	}
	if s.NoUpdates && !s.toolWanted() {
		return "", nil
	}
	manifestRaw, err := s.getBytes(ctx, release.ManifestFile, release.MaxManifestBytes)
	if err != nil {
		return "", ignoreNotPublished(err)
	}
	sig, err := s.getBytes(ctx, release.SignatureFile, release.MaxSignatureBytes)
	if err != nil {
		return "", ignoreNotPublished(err)
	}
	if s.NoUpdates {
		return "", s.stageTool(ctx, root, manifestRaw, sig)
	}
	m, err := release.VerifyBundleKeys(manifestRaw, sig, []ed25519.PublicKey{s.Key, s.NextKey}, s.Version, s.GOOS, s.GOARCH)
	if errors.Is(err, release.ErrNotNewer) {
		return "", s.stageTool(ctx, root, manifestRaw, sig) // up to date, or a replayed old release
	}
	if err != nil {
		return "", fmt.Errorf("not staging the release: %w", err)
	}
	if last, ok := s.Layout.LastUpdate(); ok && last.Outcome == "rolled_back" && last.Version == m.Version {
		return "", nil // it failed here before; wait for a newer one
	}
	if s.Busy != nil && s.Busy() {
		s.Log.Info("a newer release is available but a task is running; staging it at the next check", "version", m.Version)
		return "", nil
	}
	if err := s.stage(ctx, root, m, manifestRaw, sig); err != nil {
		return "", err
	}
	s.Log.Info("staged a release for the updater", "version", m.Version, "installed", s.Version)
	return m.Version, nil
}

// stage leaves nothing behind when it fails.
func (s *Stager) stage(ctx context.Context, root *os.Root, m release.Manifest, manifestRaw, sig []byte) error {
	err := s.stageFiles(ctx, root, m, manifestRaw, sig)
	if err != nil {
		s.clearStaged(root)
	}
	return err
}

func (s *Stager) clearStaged(root *os.Root) {
	names := append([]string{release.ManifestFile, release.SignatureFile, release.ToolFile(tool.name, s.GOOS, s.GOARCH)}, release.BinaryFiles(s.GOOS, s.GOARCH)...)
	for _, name := range names {
		removeRoot(root, stagedDir+"/"+name)
		removeRoot(root, stagedDir+"/"+name+".tmp")
	}
}

func (s *Stager) stageFiles(ctx context.Context, root *os.Root, m release.Manifest, manifestRaw, sig []byte) (err error) {
	if err = root.MkdirAll(stagedDir, 0o700); err != nil {
		return err
	}
	s.clearStaged(root)
	for _, name := range release.BinaryFiles(s.GOOS, s.GOARCH) {
		if err := s.download(ctx, root, m, name); err != nil {
			return err
		}
	}
	return s.hand(root, m.Version, manifestRaw, sig)
}

// hand puts the signed list beside the staged files and wakes the updater.
func (s *Stager) hand(root *os.Root, version string, manifestRaw, sig []byte) error {
	if err := putRoot(root, stagedDir+"/"+release.ManifestFile, manifestRaw, 0o600); err != nil {
		return err
	}
	if err := putRoot(root, stagedDir+"/"+release.SignatureFile, sig, 0o600); err != nil {
		return err
	}
	return s.request(root, version)
}

// request is written last: it is what wakes the updater.
func (s *Stager) request(root *os.Root, version string) error {
	if err := root.MkdirAll(stagedDir, 0o700); err != nil {
		return err
	}
	req, _ := json.Marshal(Request{Version: version, StagedAt: time.Now().UTC()})
	return putRoot(root, requestName, req, 0o600)
}

// download fetches one binary and keeps it only if its size and SHA-256 are the manifest's.
func (s *Stager) download(ctx context.Context, root *os.Root, m release.Manifest, name string) error {
	body, err := s.get(ctx, name, m.Files[name].Size)
	if err != nil {
		return err
	}
	defer body.Close()
	tmp, final := stagedDir+"/"+name+".tmp", stagedDir+"/"+name
	removeRoot(root, tmp)
	f, err := root.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return err
	}
	h := sha256.New()
	n, err := io.Copy(io.MultiWriter(f, h), body)
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = m.CheckFile(name, hex.EncodeToString(h.Sum(nil)), n)
	}
	if err != nil {
		removeRoot(root, tmp)
		return fmt.Errorf("the download of %s is not the release: %w", name, err)
	}
	return root.Rename(tmp, final)
}

// Loop checks at start and then every CheckEvery +-20 %, until ctx ends.
func (s *Stager) Loop(ctx context.Context) {
	sleep := s.Sleep
	if sleep == nil {
		sleep = func(ctx context.Context, d time.Duration) error {
			t := time.NewTimer(d)
			defer t.Stop()
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-t.C:
				return nil
			}
		}
	}
	for ctx.Err() == nil {
		if _, err := s.Check(ctx); err != nil && ctx.Err() == nil {
			s.Log.Warn("release check failed", "error", err)
		}
		if s.wait(ctx, sleep, CheckEvery*4/5+time.Duration(rand.Int64N(int64(CheckEvery)*2/5+1))) != nil {
			return
		}
	}
}
