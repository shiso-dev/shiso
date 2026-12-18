//go:build !unix

package taskrun

import (
	"context"
	"errors"
	"os"
	"time"
)

// The agent runs on Linux. Elsewhere there is no flock, and a lock that silently does not lock
// would be worse than none, so every attempt fails closed.
func lockFile(string, time.Time, context.Context) (*os.File, error) {
	return nil, errors.New("cross-process resource locks need a Unix host")
}

func unlockFile(*os.File) {}
