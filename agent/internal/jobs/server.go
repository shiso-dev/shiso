package jobs

import (
	"context"
	"path/filepath"
	"time"
)

// server is where the commands work. The tests give it a folder in place of "/", their own user in place of
// root, and answers in place of programs.
type server struct {
	root     string
	uid, gid int // who owns what only root may change
	// run starts a program as root (0) or as another user, and returns what it printed.
	run    func(ctx context.Context, uid int, name string, args ...string) (string, error)
	now    func() time.Time
	settle time.Duration // how long a restarted helper is watched
}

var here = server{run: run, now: time.Now, settle: time.Second}

func (s server) at(path string) string { return filepath.Join(s.root, path) }
