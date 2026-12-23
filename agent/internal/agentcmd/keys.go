package agentcmd

import (
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"syscall"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/client"
	"github.com/shiso-dev/shiso/agent/internal/config"
	"github.com/shiso-dev/shiso/agent/internal/state"
	"github.com/shiso-dev/shiso/agent/internal/taskrun"
)

const (
	keyMaxAge   = 365 * 24 * time.Hour // decision 0181
	keyLock     = "agent:key"          // held while the key files are read and changed, by the service and the command alike
	settleEvery = time.Minute          // how often a refused agent tries its other keys
)

// pendingPath is where a new key waits between the rotation request and its confirmation.
func pendingPath(cfg config.Config) string { return cfg.KeyPath + ".pending" }

// previousPath keeps the key before the current one until the next renewal. The platform refuses
// it, except when it was itself restored from a backup made before the renewal.
func previousPath(cfg config.Config) string { return cfg.KeyPath + ".previous" }

// keyring is the agent's three key files and the platform's view of them (section 6.5).
type keyring struct {
	env                Env
	cfg                config.Config
	agentID, machineID string
	locks              *taskrun.Locks
	notBefore          time.Time // under keyLock: no settling before this, after one that found no key
}

func newKeyring(env Env, cfg config.Config, agentID, machineID string) (*keyring, error) {
	locks, err := taskrun.NewLocks(filepath.Join(cfg.StateDir, "locks"))
	return &keyring{env: env, cfg: cfg, agentID: agentID, machineID: machineID, locks: locks}, err
}

func (k *keyring) lock(ctx context.Context) (func(), error) {
	return k.locks.Lock(ctx, keyLock, rotateTimeout)
}

// client signs with one key and never looks for another: keyLock is held while it is used.
func (k *keyring) client(key ed25519.PrivateKey) *client.Client {
	return k.env.client(k.cfg, k.agentID, k.machineID, key)
}

// recognised asks the platform whether it holds key. An agent that is revoked or on the wrong host
// is told so only after its signature was accepted: that is recognised too, and err says which.
// Not recognised with an error means that nobody knows.
func (k *keyring) recognised(ctx context.Context, key ed25519.PrivateKey) (bool, error) {
	err := k.client(key).Heartbeat(ctx)
	switch codeOf(err) {
	case "agent_revoked", "wrong_host":
		return true, err
	case "invalid_signature":
		return false, nil
	}
	return err == nil, err
}

func codeOf(err error) string {
	var ae *client.APIError
	if errors.As(err, &ae) {
		return ae.Code
	}
	return ""
}

// promote makes the pending key the agent's key. agent.key exists at every moment.
func (k *keyring) promote() error {
	if err := os.Remove(previousPath(k.cfg)); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if err := k.env.hook("key-previous-removed"); err != nil {
		return err
	}
	if err := os.Link(k.cfg.KeyPath, previousPath(k.cfg)); err != nil { // a file system without links: the new key matters more
		k.env.Log.Warn("the previous agent key could not be kept", "error", err.Error())
	}
	if err := k.env.hook("key-linked"); err != nil {
		return err
	}
	if err := os.Rename(pendingPath(k.cfg), k.cfg.KeyPath); err != nil {
		return err
	}
	if err := k.env.hook("key-renamed"); err != nil {
		return err
	}
	return state.SyncDir(filepath.Dir(k.cfg.KeyPath))
}

var errNoKey = errors.New("the platform accepts no key of this agent; enrol this host again with a new token")

// settle finds the key the platform holds after it refused the one in agent.key. keyLock is held.
func (k *keyring) settle(ctx context.Context, current ed25519.PrivateKey) (ed25519.PrivateKey, error) {
	if pending, err := state.LoadKey(pendingPath(k.cfg)); err == nil { // an unreadable one was never sent
		ok, err := k.recognised(ctx, pending)
		if ok {
			k.env.Log.Info("an earlier rotation had reached the platform; its key is now the agent key")
			return pending, k.promote()
		} else if err != nil {
			return nil, err
		}
	}
	if previous, err := state.LoadKey(previousPath(k.cfg)); err == nil {
		ok, err := k.recognised(ctx, previous)
		if ok && err == nil {
			// The platform went back to an older state: give it the current key again.
			if err = k.client(previous).RotateKey(ctx, current); err == nil {
				k.env.Log.Info("the platform had gone back to the previous agent key; it has the current one again")
				return current, nil
			}
			k.env.Log.Warn("the platform holds the previous agent key and did not take the current one; using the previous key", "error", err.Error())
		}
		if ok {
			return previous, nil
		} else if err != nil {
			return nil, err
		}
	}
	return nil, errNoKey
}

// reload is the client's answer to invalid_signature: the key to use instead of refused, or nil.
func (k *keyring) reload(ctx context.Context, refused ed25519.PrivateKey) ed25519.PrivateKey {
	ctx, cancel := context.WithTimeout(ctx, rotateTimeout)
	defer cancel()
	unlock, err := k.lock(ctx) // also waits for a renewal under way
	if err != nil {
		k.env.Log.Error("the agent key files are locked", "error", err.Error())
		return nil
	}
	defer unlock()
	current, err := state.LoadKey(k.cfg.KeyPath)
	if err != nil {
		k.env.Log.Error("the agent key cannot be read", "error", err.Error())
		return nil
	}
	if !current.Equal(refused) {
		return current
	}
	now := time.Now()
	if k.env.Clock != nil {
		now = k.env.Clock.Now()
	}
	if now.Before(k.notBefore) {
		return nil
	}
	// One request may have been spoilt on its way, by a proxy for example. The platform takes the use
	// of a replaced key for a leak, so the other keys are for a key that is really refused.
	ok, err := k.recognised(ctx, current)
	if ok {
		return current
	}
	var key ed25519.PrivateKey
	if err == nil {
		key, err = k.settle(ctx, current)
	}
	if err != nil {
		k.notBefore = now.Add(settleEvery)
		k.env.Log.Error("the platform refuses the agent key", "error", err.Error())
	}
	return key
}

// RotateKey replaces the agent's key (section 6.5). The new key is on disk as `.pending` before the
// request is sent, and becomes agent.key after a signed request with it succeeded. A pending key
// that may have been sent is sent again, never replaced: the platform can hold it already, or take
// it later from a request that is still on its way.
func RotateKey(ctx context.Context, env Env, cfg config.Config) error {
	if fi, err := os.Stat(cfg.KeyPath); err != nil {
		return err
	} else if st, ok := fi.Sys().(*syscall.Stat_t); ok && int(st.Uid) != os.Geteuid() {
		return fmt.Errorf("another user owns %s, and the service could not read a key made by this one; use: sudo -u shiso-agent shiso-agent rotate-key", cfg.KeyPath)
	}
	enrolment, _, machineID, err := env.identity(cfg)
	if err != nil {
		return err
	}
	k, err := newKeyring(env, cfg, enrolment.AgentID, machineID)
	if err != nil {
		return err
	}
	unlock, err := k.lock(ctx)
	if err != nil {
		return fmt.Errorf("another key rotation is running: %w", err)
	}
	defer unlock()
	current, err := state.LoadKey(cfg.KeyPath) // only now: a rotation that just ended changed it
	if err != nil {
		return err
	}
	newKey, err := state.LoadKey(pendingPath(cfg))
	if errors.Is(err, state.ErrMalformedKey) { // half-written, so it was never sent
		if ok, err := k.recognised(ctx, current); err != nil {
			return err
		} else if !ok {
			_, err := k.settle(ctx, current)
			return err
		}
		if err := os.Remove(pendingPath(cfg)); err != nil {
			return err
		}
		err = os.ErrNotExist
	}
	if errors.Is(err, os.ErrNotExist) {
		newKey, err = state.CreateKey(pendingPath(cfg))
	}
	if err != nil {
		return err
	}
	if err := env.hook("key-saved"); err != nil {
		return err
	}
	if err := k.client(current).RotateKey(ctx, newKey); err != nil {
		var ae *client.APIError
		switch {
		case codeOf(err) == "invalid_signature":
			if ok, known := k.recognised(ctx, current); known != nil {
				return known
			} else if ok { // spoilt on its way, see reload
				return fmt.Errorf("the rotation did not happen (%w); run rotate-key again", err)
			}
			_, err := k.settle(ctx, current)
			return err
		case errors.As(err, &ae) && ae.Status == http.StatusBadRequest && ae.Code != "": // the platform's own answer, not a proxy's
			os.Remove(pendingPath(cfg)) // refused: the current key is still the only one
			return fmt.Errorf("the platform refused the key rotation: %w", err)
		}
		return fmt.Errorf("the rotation may or may not have happened (%w); run rotate-key again to settle it", err)
	}
	if err := env.hook("key-sent"); err != nil {
		return err
	}
	if ok, err := k.recognised(ctx, newKey); !ok {
		if err == nil {
			err = errors.New("it was refused")
		}
		return fmt.Errorf("the platform rotated the key but the new key was not confirmed (%w); run rotate-key again to settle it", err)
	}
	if err := env.hook("key-confirmed"); err != nil {
		return err
	}
	if err := k.promote(); err != nil {
		return err
	}
	env.Log.Info("key rotated; the platform refuses the old key from now on", "agent_id", enrolment.AgentID, "public_key", state.PublicKey(newKey))
	return nil
}

// renewalDue: the key is older than keyMaxAge, or from a clock that ran ahead, or an earlier renewal
// is unfinished.
func renewalDue(cfg config.Config) bool {
	if _, err := os.Stat(pendingPath(cfg)); err == nil {
		return true
	}
	fi, err := os.Stat(cfg.KeyPath)
	if err != nil {
		return false
	}
	age := time.Since(fi.ModTime())
	return age > keyMaxAge || age < -24*time.Hour
}
