package deploy

import (
	"errors"
	"os"
	"time"

	"golang.org/x/sys/unix"

	"github.com/shiso-dev/shiso/agent/internal/release"
)

const lockFile = "lock" // beside the state

var ErrLocked = &release.Refusal{Code: "locked", Msg: "another job of SHISO's, or its command, works on this environment now: try again when it has ended"}

// Lock is held by everybody who changes something of an environment: a run, the command that allows it, and whoever
// places a release. It waits up to patience for the one who has it. The kernel lets go when the file is closed, and so
// also when the program ends in any way.
func Lock(records *os.Root, patience time.Duration) (*os.File, error) {
	f, err := records.OpenFile(lockFile, os.O_RDONLY|os.O_CREATE, 0o600)
	if err != nil {
		return nil, err
	}
	info, err := records.Lstat(lockFile)
	if err == nil && !info.Mode().IsRegular() {
		err = errors.New("the lock of the environment is not a file")
	}
	for end := time.Now().Add(patience); err == nil; time.Sleep(50 * time.Millisecond) {
		if err = unix.Flock(int(f.Fd()), unix.LOCK_EX|unix.LOCK_NB); err == nil {
			return f, nil
		}
		if err == unix.EINTR || err == unix.EWOULDBLOCK && time.Now().Before(end) {
			err = nil
		} else if err == unix.EWOULDBLOCK {
			err = ErrLocked
		}
	}
	return nil, errors.Join(err, f.Close())
}
