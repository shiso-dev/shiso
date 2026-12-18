package helper

import (
	"context"
	"flag"
	"fmt"
	"io"
)

// RunStatus is `shiso-agent helper-status [--socket PATH]`: it prints whether the helper answers
// and which version it is. The error (not reachable, caller refused) makes the command exit 1.
func RunStatus(ctx context.Context, args []string, out io.Writer) error {
	fs := flag.NewFlagSet("helper-status", flag.ContinueOnError)
	socket := fs.String("socket", DefaultSocket, "path of the helper's unix socket")
	if err := fs.Parse(args); err != nil {
		return err
	}
	version, err := Client{Socket: *socket}.Status(ctx)
	if err != nil {
		return err
	}
	fmt.Fprintf(out, "helper reachable: version %s (%s)\n", version, *socket)
	return nil
}
