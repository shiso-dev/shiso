package jobs

// Whether modules wait to be installed, upgraded or removed. Odoo 17 and 18 carry that out at any start. Odoo's own
// user is asked, by a unit of its own: ir_module_module can be a view of its owner's, whose code would run as whoever
// reads it.

import (
	"context"
	"io"
	"slices"
	"strconv"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// pendingName is named after the environment's number, as the facts job is.
func pendingName(environment int64) string {
	return "shiso-job-facts-pending-e" + strconv.FormatInt(environment, 10)
}

// RunPending is `job run pending`: the body of the unit, which runs as Odoo's user with the service's settings.
func RunPending(args []string, out io.Writer) int { return here.runPending(args, out) }

// runPending takes no request: the agent cannot write anything that it reads.
func (s server) runPending(args []string, out io.Writer) int {
	f, ok := s.factsFor(args, out)
	if !ok {
		return 2
	}
	return f.RunPending()
}

// pending has that unit run. word is empty only when every database answered that nothing waits. database is the one
// that the word is about, "" when nobody can say.
func (s server) pending(ctx context.Context, l List) (word, database string) {
	const unknown = "modules_unknown"
	if len(l.Databases) == 1 {
		database = l.Databases[0]
	}
	text, ran := s.ranUnit(ctx, pendingName(l.Environment)+".service")
	answer, ended := deploy.Gather{}, false
	for _, line := range strings.Split(text, "\n") {
		if !strings.HasPrefix(line, "{") {
			continue
		}
		done, err := answer.Add(line)
		if err != nil || ended { // nothing comes after the end: an answer counts once
			return unknown, database
		}
		ended = done
	}
	result := answer.Result["result"]
	if ran != nil || !ended || len(result) != 1 {
		return unknown, database
	}
	if slices.Equal(result, []string{deploy.Clear}) {
		return "", ""
	}
	number := answer.Result["database"]
	if len(number) != 1 {
		return unknown, database
	}
	n, err := strconv.Atoi(number[0])
	if err != nil || n < 0 || n >= len(l.Databases) {
		return unknown, database
	}
	switch result[0] {
	case deploy.Pending:
		return "modules_pending", l.Databases[n]
	case deploy.Unknown:
		return unknown, l.Databases[n]
	}
	return unknown, database
}
