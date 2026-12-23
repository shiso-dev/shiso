package backup

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/copydb"
)

const (
	lockPoll = time.Second
	lockEnd  = 10 * time.Second // the server gives up this much later than the job; see serverLockWait
)

// ownSessions are the sessions of this job that lock tables. Only one job at a time is past the fence.
var ownSessions = fmt.Sprintf("a.datname = current_database() AND a.usename = current_user AND a.application_name IN ('%s', '%s')", snapshotApp, dumpApp)

// watchLocks ends the attempt when its sessions have waited too long for locks, all waits together. A
// session that waits for one table keeps the locks it has on others: whoever wants to change one of those
// waits for the backup, and every reader of that table, Odoo, waits behind that. PostgreSQL's own limits are
// for one lock or statement, and pg_dump's message does not say which table it was.
//
// The returned function also ends sessions that are still there: before version 14 the server does not
// notice that the client of a waiting session is gone.
func (j *Job) watchLocks(ctx context.Context) (context.Context, func(), error) {
	own, kill := context.WithCancel(context.WithoutCancel(ctx)) // it still has work when ctx is over
	s, err := j.DB.Open(own, j.bin, locksApp)
	if err != nil {
		kill()
		return nil, nil, err
	}
	var using sync.Mutex
	waited, last := time.Duration(0), time.Now()
	ctx, stop := watch(ctx, lockPoll, func() error {
		using.Lock()
		defer using.Unlock()
		var tables []string
		err := s.Rows(`SELECT DISTINCT coalesce(n.nspname || '.' || c.relname, l.locktype) FROM pg_locks l JOIN pg_stat_activity a USING (pid)
 LEFT JOIN pg_class c ON c.oid = l.relation LEFT JOIN pg_namespace n ON n.oid = c.relnamespace WHERE NOT l.granted AND `+ownSessions,
			func(f []string) error { tables = append(tables, f[0]); return nil })
		if err != nil {
			return queryError(err)
		}
		now := time.Now()
		if len(tables) > 0 {
			waited += now.Sub(last)
		}
		last = now
		if waited > j.lockWait {
			return &copydb.Error{Code: "table_locked", Detail: "somebody else has locked " + strings.Join(tables, ", ")}
		}
		return nil
	})
	return ctx, func() {
		stop()
		time.AfterFunc(5*time.Second, kill) // a server that does not answer holds nobody up
		using.Lock()
		defer using.Unlock()
		s.Exec("SELECT pg_terminate_backend(a.pid) FROM pg_stat_activity a WHERE " + ownSessions + " \\g /dev/null\n")
		s.Close()
		kill()
	}, nil
}

// serverLockWait is the limit, in milliseconds, that the server itself keeps, for when nobody watches: a
// killed job. It comes later, so that a job that lives can say which table it was.
func (j *Job) serverLockWait() string {
	return strconv.FormatInt((j.lockWait + lockEnd).Milliseconds(), 10)
}
