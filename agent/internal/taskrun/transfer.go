package taskrun

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"maps"
	"math"
	"regexp"
	"strconv"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/transfer"
	"github.com/shiso-dev/shiso/agent/internal/recipes"
)

const transferWait = 45 * time.Second // for the job's first line and until it has taken its login

var (
	turnRe       = regexp.MustCompile(`^jobs:[1-9][0-9]{0,18}$`)
	backupUnitRe = regexp.MustCompile(`^shiso-job-backup-e([1-9][0-9]{0,17})-d[1-9][0-9]*\.service$`)
)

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

// sendRequest makes the request of a send. The backup job, whose folder gets the mark, is one of the same
// environment as the transfer job.
func sendRequest(args map[string]any) (r transfer.Request, marks string, err error) {
	bad := errors.New("this type takes a transfer job, kind, folder, the backup job, backup, manifest, store, new and limit_kbs")
	rest := maps.Clone(args)
	take := func(name string) string {
		v, _ := rest[name].(string)
		delete(rest, name)
		return v
	}
	marks = take("backup_unit")
	send := &transfer.Send{Backup: take("backup"), Manifest: take("manifest"), Store: take("store")}
	if v, given := rest["new"]; given {
		if send.New, given = v.(bool); !given || !send.New {
			return r, "", bad
		}
		delete(rest, "new")
	}
	if v, given := rest["limit_kbs"]; given {
		n, ok := v.(float64) // as JSON gives a number
		if !ok || n < 1 || n != math.Trunc(n) || n > 1<<40 {
			return r, "", bad
		}
		send.Limit = int64(n)
		delete(rest, "limit_kbs")
	}
	if r, err = transferRequest(rest); err != nil {
		return r, "", bad
	}
	r.Send = send
	if m := backupUnitRe.FindStringSubmatch(marks); m == nil || m[1] != strconv.FormatInt(r.Environment, 10) || !r.Valid() {
		return r, "", bad
	}
	return r, marks, nil
}

// core.transfer.send (v1), args as a test's and {"backup_unit", "backup", "manifest", "store"[, "new"][, "limit_kbs"]}:
// the transfer job sends a finished backup. core.transfer.cancel (v1), args {"unit", "invocation_id"}, asks it to stop.
func transferSend() Type {
	return Type{Name: "core.transfer.send", Version: 1, Mutation: true, Timeout: 90 * time.Second,
		ValidateArgs: func(args map[string]any) error {
			_, _, err := sendRequest(args)
			return err
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			r, marks, err := sendRequest(rc.Args)
			if err != nil || !turnRe.MatchString(rc.Resource) {
				return nil, fmt.Errorf("the task's arguments or resource are not valid")
			}
			unit := rc.Args["unit"].(string)
			return recipes.SendBackup(ctx, backupHost(), unit, jobs.RequestFolder(unit), jobs.RequestFolder(marks), r, rc.Secrets, transferWait, servicePoll)
		}}
}

func transferCancel() Type {
	valid := func(args map[string]any) error {
		unit, _ := args["unit"].(string)
		run, _ := args["invocation_id"].(string)
		if _, ok := transfer.EnvironmentOf(unit); !ok || len(args) != 2 || !backupArgs["invocation_id"].MatchString(run) {
			return fmt.Errorf("this type takes the unit of a transfer job and invocation_id only")
		}
		return nil
	}
	return Type{Name: "core.transfer.cancel", Version: 1, Mutation: true, Timeout: 30 * time.Second, ValidateArgs: valid,
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			if err := valid(rc.Args); err != nil {
				return nil, err
			}
			unit := rc.Args["unit"].(string)
			return recipes.CancelTransfer(ctx, backupHost(), unit, rc.Args["invocation_id"].(string), jobs.RequestFolder(unit))
		}}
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
