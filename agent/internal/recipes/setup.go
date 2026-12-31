package recipes

import (
	"context"
	"errors"
	"strconv"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
)

const helperAway = time.Minute // a setup restarts the helper, through which the journal is read

// AskSetup asks the setup job of the server for a look or gives it a signed order. The agent passes the text on as it
// is: SHISO judges it.
func AskSetup(ctx context.Context, h JobHost, unit, folder string, request setup.Request, wait, poll time.Duration) (map[string]any, error) {
	text := func(id string) string {
		request.ID = id
		return request.Text()
	}
	return askJob(ctx, h, unit, folder, question{text: text, mode: 0o600, read: setupOutput, patience: helperAway}, wait, poll)
}

func setupOutput(r deploy.Result) (map[string]any, error, error) {
	if len(r["result"]) != 1 || len(r["reason"]) > 1 {
		return nil, nil, errors.New("the answer of the setup job has no result")
	}
	out := map[string]any{"result": r["result"][0]}
	if len(r["reason"]) == 1 {
		out["reason"] = r["reason"][0]
	}
	if n := r["others"]; len(n) == 1 {
		others, err := strconv.ParseInt(n[0], 10, 64)
		if err != nil {
			return nil, nil, errors.New("the answer of the setup job counts no number")
		}
		out["others"] = others
	}
	if lines, given := r[deploy.Text]; given {
		list := []any{}
		for _, l := range lines {
			list = append(list, l)
		}
		out[deploy.Text] = list
	}
	return out, nil, nil
}
