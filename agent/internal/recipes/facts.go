package recipes

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
)

// ReadFacts asks the facts job of one environment for one page of an answer. It is asked as the deploy check is, but
// the job runs as Odoo's user, so it reads the request and cannot take it away. What it says is that user's word.
func ReadFacts(ctx context.Context, h JobHost, unit, folder, ask, from string, wait, poll time.Duration) (map[string]any, error) {
	environment := strings.TrimSuffix(strings.TrimPrefix(unit, "shiso-job-facts-e"), ".service")
	out, err := askJob(ctx, h, unit, folder, question{mode: 0o644, stays: true,
		text: func(id string) string { return deploy.NewFacts(id, ask, from) },
		read: func(r deploy.Result) (map[string]any, error, error) { return asFacts(r, environment) },
	}, wait, poll)
	if word := refused(err); word != nil {
		return word, fmt.Errorf("this server is not set up for it: %w", err)
	}
	if err != nil {
		err = ofFacts{err}
	}
	return out, err
}

// ofFacts is an error of the facts job. Both jobs are read by the same code, which speaks of the deploy job: the
// reader of the deploy check knows those texts.
type ofFacts struct{ error }

func (e ofFacts) Error() string {
	return strings.ReplaceAll(e.error.Error(), "deploy job", "facts job")
}
func (e ofFacts) Unwrap() error { return e.error }

// factKeys are the keys of an answer about facts, beside its lists.
var factKeys = []string{"result", "reason", "environment", "version", "fingerprint", "may_copy", "next"}

// asFacts takes an answer of the facts job, and only one for the environment whose unit was asked.
func asFacts(r deploy.Result, environment string) (map[string]any, error, error) {
	wrong := errors.New("the answer of the facts job is not one for this question")
	result := r["result"]
	if len(result) != 1 || result[0] != "facts" && result[0] != "refused" || (result[0] == "refused") != (len(r["reason"]) == 1) ||
		!slices.Equal(r["environment"], []string{environment}) {
		return nil, nil, wrong
	}
	out := map[string]any{}
	for k, values := range r {
		switch {
		case slices.Contains(factKeys, k):
			out[k] = values[0]
		case !slices.Contains(deploy.FactsLists, k):
			return nil, nil, wrong
		}
	}
	if result[0] == "facts" { // a list that is empty is still an answer
		for _, k := range deploy.FactsLists {
			list := []any{}
			for _, v := range r[k] {
				list = append(list, v)
			}
			out[k] = list
		}
	}
	return out, nil, nil
}
