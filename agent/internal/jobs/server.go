package jobs

import (
	"context"
	"path/filepath"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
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
	limit  time.Duration // how long looking at the rules may take
	// patience is how long a start of the deploy job waits for the lock of its environment, and a command for that of the server.
	patience time.Duration
	// taking: removeServer runs the other commands, after its own question and with the lock.
	taking bool
	// missing names the programs that the fetch job needs and this server lacks; nil in the tests.
	missing func() []string
	// approve answers in place of an administrator: the setup job has it. It has the lock of the server too.
	approve func() error
	// beforeLock runs before each try for the lock of the server, where a command may end what holds it.
	beforeLock func()
}

var here = server{run: run, now: time.Now, settle: time.Second, limit: lookLimit, patience: 10 * time.Second,
	missing: func() []string { return fetch.Missing(fetch.SystemPrograms, fetch.SystemCertificates) }}

func (s server) at(path string) string { return filepath.Join(s.root, path) }
