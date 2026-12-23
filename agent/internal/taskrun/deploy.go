package taskrun

import (
	"context"
	"fmt"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/recipes"
)

const deployWait = 75 * time.Second // longer than the job looks, shorter than the task

// core.deploy.check (v1), args {"unit"}: the deploy job of one environment says what runs there and whom its code can
// reach. An observation: the job changes nothing for it.
func deployCheck() Type {
	return Type{Name: "core.deploy.check", Version: 1, Mutation: false, Timeout: 90 * time.Second,
		ValidateArgs: func(args map[string]any) error {
			if u, ok := args["unit"].(string); !ok || !jobs.IsDeployUnit(u) || len(args) != 1 {
				return fmt.Errorf("this type takes unit only, the unit of a deploy job")
			}
			return nil
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			unit := rc.Args["unit"].(string)
			return recipes.CheckDeploy(ctx, backupHost(), unit, jobs.RequestFolder(unit), deployWait, servicePoll)
		}}
}
