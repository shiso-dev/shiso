package taskrun

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"time"
)

// ErrLockTimeout: the per-resource lock was not obtained in time (error code lock_timeout).
var ErrLockTimeout = errors.New("the resource lock was not obtained in time")

// Locks is the host-local lock per resource (section 11, decision 0021). Two layers: a channel
// per resource serialises the tasks of this process (and lets a waiter give up on a deadline);
// an flock(2) on a file in the state directory keeps a second agent process off the same
// resource. The kernel drops the flock when the holder dies, so a kill -9 never leaves a lock behind.
type Locks struct {
	dir string
	mu  sync.Mutex
	in  map[string]chan struct{}
}

// NewLocks keeps its lock files in dir, which it creates (mode 0700).
func NewLocks(dir string) (*Locks, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	return &Locks{dir: dir, in: map[string]chan struct{}{}}, nil
}

func (l *Locks) slot(resource string) chan struct{} {
	l.mu.Lock()
	defer l.mu.Unlock()
	ch, ok := l.in[resource]
	if !ok {
		ch = make(chan struct{}, 1)
		l.in[resource] = ch
	}
	return ch
}

// Lock waits up to timeout for the resource and returns the function that releases it.
func (l *Locks) Lock(ctx context.Context, resource string, timeout time.Duration) (func(), error) {
	deadline := time.Now().Add(timeout)
	slot := l.slot(resource)
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case slot <- struct{}{}:
	case <-timer.C:
		return nil, ErrLockTimeout
	case <-ctx.Done():
		return nil, ctx.Err()
	}
	sum := sha256.Sum256([]byte(resource))
	file, err := lockFile(filepath.Join(l.dir, hex.EncodeToString(sum[:])+".lock"), deadline, ctx)
	if err != nil {
		<-slot
		return nil, err
	}
	return func() {
		unlockFile(file)
		<-slot
	}, nil
}
