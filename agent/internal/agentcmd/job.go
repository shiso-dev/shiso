package agentcmd

import (
	"context"
	"io"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
	"github.com/shiso-dev/shiso/agent/internal/jobs/restoretest"
)

// ExitNotComplete is a backup without some files that no longer exist. It is not success, so nothing
// that looks only at the exit code can take it for a complete backup.
const ExitNotComplete = 5

// Job runs `shiso-agent job run <kind>`: the body of a shiso-job-* unit. What the job has to say goes
// to out, one JSON line at a time, and nothing else does; the caller prints no error of its own.
func Job(ctx context.Context, args []string, getenv func(string) string, out io.Writer) int {
	if jobs.SystemPath() != nil {
		return ExitFailure
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "deploy" {
		return jobs.RunDeploy(args[2:], out)
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "facts" {
		return jobs.RunFacts(args[2:], out)
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "fetch" {
		return jobs.RunFetch(args[2:], out)
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "pending" {
		return jobs.RunPending(args[2:], out)
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "place" {
		return jobs.RunPlace(args[2:], out)
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "try" {
		return jobs.RunTry(args[2:], out)
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "try-copy" {
		return jobs.RunTryCopy(args[2:], out)
	}
	if len(args) == 2 && args[0] == "run" && args[1] == "setup" {
		return jobs.RunSetup(out)
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "restoretest" {
		return restoretest.Run(ctx, args[2:], out)
	}
	if len(args) > 1 && args[0] == "run" && args[1] == "transfer" {
		return jobs.RunTransfer(ctx, args[2:], out)
	}
	if len(args) < 2 || args[0] != "run" || args[1] != "backup" {
		return ExitUsage
	}
	j, err := backup.New(args[2:], getenv, out)
	if err != nil {
		backup.Refuse(out, err)
		return ExitUsage
	}
	switch err := j.Run(ctx); {
	case err == nil:
		return 0
	case err.Error() == "not_complete":
		return ExitNotComplete
	}
	return ExitFailure
}
