package jobs

import (
	"context"
	"io"
)

// RunTry is `job run try`.
func RunTry(args []string, out io.Writer) int { return 2 }

// trial has the unit of the private check run.
func (s server) trial(ctx context.Context, l List) string { return "" }
