package parts

import (
	"errors"
	"os"
	"syscall"
)

// Restic is where restic lies on a server. Root's updater alone puts it there and takes it away.
const Restic = "/usr/local/bin/shiso-agent-restic"

// Hold locks the file of a program while it is used (syscall.LOCK_SH) or changed (LOCK_EX|LOCK_NB). Closing what it
// returns lets go. A file that is not there needs no lock: both results are nil.
func Hold(path string, how int) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW, 0)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(f.Fd()), how); err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}
