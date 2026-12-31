package taskrun

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"regexp"
	"strconv"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/fetch"
	"github.com/shiso-dev/shiso/agent/internal/recipes"
)

const fetchWait = 75 * time.Second // longer than a job may take to ask for its keys, shorter than the task

var environmentRe = regexp.MustCompile(`^environment:([1-9][0-9]{0,18})$`)

// fetchRequest makes the job's request of the arguments. The environment comes from the resource, whose lease SHISO
// holds, and never from an argument.
func fetchRequest(args map[string]any, resource string) (r fetch.Request, err error) {
	text := func(name string) string { s, _ := args[name].(string); return s }
	r = fetch.Request{Repository: text("repository"), Branch: text("branch"), Commit: text("commit")}
	r.Gigabytes, _ = args["gigabytes"].(int64)
	r.Minutes, _ = args["minutes"].(int64)
	list, _ := args["repositories"].([]any)
	for _, one := range list {
		address, _ := one.(string) // "" is no address
		r.Repositories = append(r.Repositories, address)
	}
	m := environmentRe.FindStringSubmatch(resource)
	if m == nil {
		return r, fmt.Errorf("the task's resource does not name an environment")
	}
	if r.Environment, err = strconv.ParseInt(m[1], 10, 64); err != nil {
		return r, fmt.Errorf("the task's resource does not name an environment")
	}
	id := make([]byte, 16)
	rand.Read(id) // never fails
	r.ID = hex.EncodeToString(id)
	if !r.Valid() {
		return r, fmt.Errorf("an argument is missing or not valid")
	}
	return r, nil
}

// core.fetch.start (v1), args {"unit", "repository", "branch", "commit", "repositories", "gigabytes", "minutes"}: the
// fetch job of one environment brings a commit to the server. The resource is the environment. No task waits for its
// end: core.fetch.status (v1), args {"unit", "invocation_id", "cursor"}, says how it is doing.
func fetchStart() Type {
	return Type{Name: "core.fetch.start", Version: 1, Mutation: true, Timeout: 2 * time.Minute,
		ValidateArgs: func(args map[string]any) error {
			if u, ok := args["unit"].(string); !ok || !fetch.IsUnit(u) || len(args) != 7 {
				return fmt.Errorf("this type takes the unit of a fetch job, repository, branch, commit, repositories, gigabytes and minutes")
			}
			_, err := fetchRequest(args, "environment:1")
			return err
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			r, err := fetchRequest(rc.Args, rc.Resource)
			if err != nil {
				return nil, err
			}
			unit := rc.Args["unit"].(string)
			return recipes.StartFetch(ctx, backupHost(), unit, jobs.RequestFolder(unit), r, rc.Secrets, fetchWait, servicePoll)
		}}
}

func fetchStatus() Type {
	return Type{Name: "core.fetch.status", Version: 1, Mutation: false, Timeout: 90 * time.Second,
		ValidateArgs: func(args map[string]any) error {
			if u, ok := args["unit"].(string); !ok || !fetch.IsUnit(u) || len(args) != 3 {
				return fmt.Errorf("this type takes the unit of a fetch job, invocation_id and cursor only")
			}
			for _, k := range []string{"invocation_id", "cursor"} {
				if v, ok := args[k].(string); !ok || !backupArgs[k].MatchString(v) {
					return fmt.Errorf("%s is missing or not valid", k)
				}
			}
			return nil
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			return recipes.FetchStatus(ctx, backupHost(), rc.Args["unit"].(string), rc.Args["invocation_id"].(string), rc.Args["cursor"].(string), servicePoll)
		}}
}
