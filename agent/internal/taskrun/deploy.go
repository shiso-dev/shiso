package taskrun

import (
	"context"
	"fmt"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/deploy"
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

// core.deploy.facts (v1), args {"unit", "question", "from"}: the facts job of one environment says which version its
// Odoo is and which modules it has, one page a task. An observation: the job changes nothing.
func deployFacts() Type {
	return Type{Name: "core.deploy.facts", Version: 1, Mutation: false, Timeout: 90 * time.Second,
		ValidateArgs: func(args map[string]any) error {
			unit, _ := args["unit"].(string)
			ask, _ := args["question"].(string)
			from, given := args["from"]
			text, isText := from.(string)
			want := 2
			if given {
				want = 3
			}
			if !jobs.IsFactsUnit(unit) || given && !isText || len(args) != want || !deploy.ValidQuestion(ask, text) {
				return fmt.Errorf("this type takes unit, the unit of a facts job, question, and from")
			}
			return nil
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			unit := rc.Args["unit"].(string)
			from, _ := rc.Args["from"].(string)
			return recipes.ReadFacts(ctx, backupHost(), unit, jobs.RequestFolder(unit), rc.Args["question"].(string), from, deployWait, servicePoll)
		}}
}
