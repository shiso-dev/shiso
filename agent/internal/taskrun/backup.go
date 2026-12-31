package taskrun

import (
	"context"
	"fmt"
	"regexp"
	"slices"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/backup"
	"github.com/shiso-dev/shiso/agent/internal/recipes"
)

// The core.backup.* tasks (v1). Args of start: {"unit"}, when an older backup shall go {"remove"}, and {"memory_mb"} for the memory of the run; of cancel: {"unit", "invocation_id"}; of
// status: {"unit", "invocation_id", "cursor"}, the last two as start answered them. The resource of start
// and cancel is the Odoo service's own, as for core.service.*: nothing restarts it during a backup.

var backupHost = func() recipes.MemoryHost { return helper.Client{} }

const backupWait = 30 * time.Second // for the job's first line

var backupArgs = map[string]*regexp.Regexp{
	"invocation_id": regexp.MustCompile(`^[0-9a-f]{32}$`),
	"cursor":        regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9=;_.:+-]{0,511}$`),
}

func backupStartArgs(args map[string]any) error {
	unit, _ := args["unit"].(string)
	remove, given := args["remove"]
	name, _ := remove.(string)
	memory, limited := args["memory_mb"]
	_, whole := memory.(int64)
	for k := range args {
		if !slices.Contains([]string{"unit", "remove", "memory_mb"}, k) {
			return fmt.Errorf("this type takes unit, remove and memory_mb only")
		}
	}
	switch {
	case !jobs.IsBackupUnit(unit):
		return fmt.Errorf("unit is not the unit of a backup job")
	case given && !backup.IsFinished(name):
		return fmt.Errorf("remove is not the name of a backup")
	case limited && !whole: // how much is enough is the helper's to say
		return fmt.Errorf("memory_mb is not a whole number")
	}
	return nil
}

func backupType(name string, mutation bool, names []string, run func(ctx context.Context, unit, service string, args map[string]any) (map[string]any, error)) Type {
	return Type{Name: name, Version: 1, Mutation: mutation, Timeout: 90 * time.Second,
		ValidateArgs: func(args map[string]any) error {
			if u, ok := args["unit"].(string); !ok || !jobs.IsBackupUnit(u) {
				return fmt.Errorf("unit is not the unit of a backup job")
			}
			for _, k := range names {
				if v, ok := args[k].(string); !ok || !backupArgs[k].MatchString(v) {
					return fmt.Errorf("%s is missing or not valid", k)
				}
			}
			if len(args) != len(names)+1 {
				return fmt.Errorf("this type takes unit and %v only", names)
			}
			return nil
		},
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			service := ""
			if mutation {
				m := serviceResourceRe.FindStringSubmatch(rc.Resource)
				if m == nil {
					return nil, fmt.Errorf("the task's resource does not name a service")
				}
				service = m[1]
			}
			return run(ctx, rc.Args["unit"].(string), service, rc.Args)
		}}
}

func backupStart() Type {
	t := backupType("core.backup.start", true, nil, func(ctx context.Context, unit, service string, args map[string]any) (map[string]any, error) {
		remove, _ := args["remove"].(string)
		var memory *int
		if mb, given := args["memory_mb"].(int64); given {
			whole := int(mb)
			memory = &whole
		}
		return recipes.StartBackup(ctx, backupHost(), unit, service, jobs.RequestFolder(unit), remove, memory, backupWait, servicePoll)
	})
	t.ValidateArgs = backupStartArgs
	return t
}

func backupStatus() Type {
	return backupType("core.backup.status", false, []string{"invocation_id", "cursor"}, func(ctx context.Context, unit, _ string, args map[string]any) (map[string]any, error) {
		return recipes.BackupStatus(ctx, backupHost(), unit, args["invocation_id"].(string), args["cursor"].(string), servicePoll)
	})
}

func backupCancel() Type {
	return backupType("core.backup.cancel", true, []string{"invocation_id"}, func(ctx context.Context, unit, service string, args map[string]any) (map[string]any, error) {
		return recipes.CancelBackup(ctx, backupHost(), unit, service, args["invocation_id"].(string), jobs.RequestFolder(unit))
	})
}
