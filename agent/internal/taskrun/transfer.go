package taskrun

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"regexp"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/transfer"
	"github.com/shiso-dev/shiso/agent/internal/recipes"
)

const transferWait = 45 * time.Second // for the job's first line and until it has taken its login

var turnRe = regexp.MustCompile(`^jobs:[1-9][0-9]{0,18}$`)

// transferRequest makes the job's request of the arguments. The environment is the unit's, so the unit that is started
// and the user that gets the storage's login are of the same one.
func transferRequest(args map[string]any) (r transfer.Request, err error) {
	unit, _ := args["unit"].(string)
	environment, ok := transfer.EnvironmentOf(unit)
	r.Environment = environment
	r.Kind, _ = args["kind"].(string)
	folder, given := args["folder"]
	r.Folder, _ = folder.(string)
	id := make([]byte, 16)
	rand.Read(id) // never fails
	r.ID = hex.EncodeToString(id)
	want := 2
	if given {
		want++
	}
	if !ok || len(args) != want || !r.Valid() {
		return r, fmt.Errorf("this type takes the unit of a transfer job, kind and, for a folder, folder")
	}
	return r, nil
}

// core.transfer.test (v1), args {"unit", "kind"[, "folder"]}: the transfer job of an environment tests one backup
// destination from its server. The resource is the server's turn for jobs. core.transfer.status (v1), args {"unit",
// "invocation_id", "cursor"}, says how it is doing. Their names are not under core.backup.: those are about a backup.
func transferTest() Type {
	return Type{Name: "core.transfer.test", Version: 1, Mutation: true, Timeout: 90 * time.Second,
		ValidateArgs: func(args map[string]any) error {
			_, err := transferRequest(args)
			return err
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			r, err := transferRequest(rc.Args)
			if err != nil || !turnRe.MatchString(rc.Resource) {
				return nil, fmt.Errorf("the task's arguments or resource are not valid")
			}
			unit := rc.Args["unit"].(string)
			return recipes.StartTransfer(ctx, backupHost(), unit, jobs.RequestFolder(unit), r, rc.Secrets, transferWait, servicePoll)
		}}
}

func transferStatus() Type {
	return Type{Name: "core.transfer.status", Version: 1, Mutation: false, Timeout: 90 * time.Second,
		ValidateArgs: func(args map[string]any) error {
			unit, _ := args["unit"].(string)
			if _, ok := transfer.EnvironmentOf(unit); !ok || len(args) != 3 {
				return fmt.Errorf("this type takes the unit of a transfer job, invocation_id and cursor only")
			}
			for _, k := range []string{"invocation_id", "cursor"} {
				if v, ok := args[k].(string); !ok || !backupArgs[k].MatchString(v) {
					return fmt.Errorf("%s is missing or not valid", k)
				}
			}
			return nil
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			return recipes.TransferStatus(ctx, backupHost(), rc.Args["unit"].(string), rc.Args["invocation_id"].(string), rc.Args["cursor"].(string), servicePoll)
		}}
}
