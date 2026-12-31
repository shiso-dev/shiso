package taskrun

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"strconv"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/place"
	"github.com/shiso-dev/shiso/agent/internal/recipes"
)

// placeRequest makes the job's request of the arguments. The environment comes from the resource, whose lease SHISO
// holds, and never from an argument.
func placeRequest(args map[string]any, resource string) (r place.Request, err error) {
	text := func(name string) string { s, _ := args[name].(string); return s }
	r = place.Request{Release: text("release"), Commit: text("commit"), ContentNumber: text("content_number")}
	list, isList := args["keep"].([]any)
	if isList {
		r.Keep = []string{}
	}
	for _, one := range list {
		name, _ := one.(string) // "" is no name
		r.Keep = append(r.Keep, name)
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

// core.place.start (v1), args {"unit", "release", "commit", "content_number", "keep"}: the place job of one environment
// puts a fetched commit in place as a release. The resource is the environment. No task waits for its end:
// core.place.status (v1), args {"unit", "invocation_id", "cursor"}, says how it is doing.
func placeStart() Type {
	return Type{Name: "core.place.start", Version: 1, Mutation: true, Timeout: 2 * time.Minute,
		ValidateArgs: func(args map[string]any) error {
			if u, ok := args["unit"].(string); !ok || !place.IsUnit(u) || len(args) != 5 {
				return fmt.Errorf("this type takes the unit of a place job, release, commit, content_number and keep")
			}
			_, err := placeRequest(args, "environment:1")
			return err
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			r, err := placeRequest(rc.Args, rc.Resource)
			if err != nil {
				return nil, err
			}
			unit := rc.Args["unit"].(string)
			if unit != place.Unit(r.Environment) {
				return nil, fmt.Errorf("the unit is not that of the task's environment")
			}
			return recipes.StartPlace(ctx, backupHost(), unit, jobs.RequestFolder(unit), r, fetchWait, servicePoll)
		}}
}

func placeStatus() Type {
	return Type{Name: "core.place.status", Version: 1, Mutation: false, Timeout: 90 * time.Second,
		ValidateArgs: func(args map[string]any) error {
			if u, ok := args["unit"].(string); !ok || !place.IsUnit(u) || len(args) != 3 {
				return fmt.Errorf("this type takes the unit of a place job, invocation_id and cursor only")
			}
			for _, k := range []string{"invocation_id", "cursor"} {
				if v, ok := args[k].(string); !ok || !backupArgs[k].MatchString(v) {
					return fmt.Errorf("%s is missing or not valid", k)
				}
			}
			return nil
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			return recipes.PlaceStatus(ctx, backupHost(), rc.Args["unit"].(string), rc.Args["invocation_id"].(string), rc.Args["cursor"].(string), servicePoll)
		}}
}
