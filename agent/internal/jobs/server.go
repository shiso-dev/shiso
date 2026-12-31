package jobs

import (
	"context"
	"io/fs"
	"net/netip"
	"path/filepath"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
	"github.com/shiso-dev/shiso/agent/internal/statement"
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
	// The next three are nil but in the tests, which are not root: chown gives a folder away, owner says whose a file
	// is, and reach asks whether a user can get into a folder.
	chown func(path string, fd, uid, gid int) error
	owner func(path string, info fs.FileInfo) (uid, gid string)
	reach func(who accountOf, path string) error
	// readOnly is nil but in the tests: whether the disk under path is one that this process may not write.
	readOnly func(path string) bool
	// taking: removeServer runs the other commands, after its own question and with the lock.
	taking bool
	// onTheWay is nil but in the tests: it comes before each folder that parents looks at, which may not answer.
	onTheWay func(path string)
	// pause is nil but in the tests: how the job waits.
	pause func(context.Context, time.Duration) error
	// looks is nil but in the tests: the context of everything a run looks at before Odoo would be stopped.
	looks func(context.Context) (context.Context, context.CancelFunc)
	// missing names the programs that the fetch job needs and this server lacks; nil in the tests.
	missing func() []string
	// approve answers in place of an administrator: the setup job has it. It has the lock of the server too.
	approve func() error
	// ticks are those of the order for deploys that the setup job obeys; nil: a command, which changes none.
	ticks *statement.Setup
	// lookup asks the name server for a database server elsewhere; nil: that of this server.
	lookup func(ctx context.Context, name string) ([]netip.Addr, error)
	// beforeLock runs before each try for the lock of the server, where a command may end what holds it.
	beforeLock func()
}

var here = server{run: run, now: time.Now, settle: time.Second, limit: lookLimit, patience: 10 * time.Second,
	missing: func() []string { return fetch.Missing(fetch.SystemPrograms, fetch.SystemCertificates) }}

func (s server) at(path string) string { return filepath.Join(s.root, path) }
