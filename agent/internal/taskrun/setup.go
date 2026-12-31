package taskrun

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/jobs"
	"github.com/shiso-dev/shiso/agent/internal/jobs/setup"
	"github.com/shiso-dev/shiso/agent/internal/recipes"
	"github.com/shiso-dev/shiso/agent/internal/statement"
)

const (
	setupUnit = "shiso-job-setup-server.service"
	setupWait = 5*time.Minute + 30*time.Second // longer than the job may run, shorter than the task
)

// core.setup.look (v1), args {"environment", "environment_kind", "setup"}: the setup job says what it would do, and
// changes nothing. core.setup.apply (v1), args {"environment"}: the job does it, with the order that SHISO signed, which
// the agent asks for as the job's secrets. The job checks the signature and compares the text.

func setupType(name string, mutation bool, request func(ctx context.Context, rc RunContext) (setup.Request, error), valid func(map[string]any) error) Type {
	return Type{Name: name, Version: 1, Mutation: mutation, Timeout: 6 * time.Minute, ValidateArgs: valid,
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			r, err := request(ctx, rc)
			if err != nil {
				return nil, err
			}
			return recipes.AskSetup(ctx, backupHost(), setupUnit, jobs.RequestFolder(setupUnit), r, setupWait, servicePoll)
		}}
}

func lookRequest(args map[string]any) (setup.Request, error) {
	raw, err := json.Marshal(args)
	if err != nil {
		return setup.Request{}, err
	}
	var a struct {
		Environment int64           `json:"environment"`
		Kind        string          `json:"environment_kind"`
		Setup       statement.Setup `json:"setup"`
	}
	strict := json.NewDecoder(bytes.NewReader(raw))
	strict.DisallowUnknownFields()
	if err := strict.Decode(&a); err != nil {
		return setup.Request{}, fmt.Errorf("this type takes environment, environment_kind and setup only: %w", err)
	}
	if err := statement.ValidSetup(a.Environment, a.Kind, a.Setup); err != nil {
		return setup.Request{}, err
	}
	return setup.Request{Environment: a.Environment, Look: &setup.Look{EnvironmentKind: a.Kind, Setup: a.Setup}}, nil
}

func setupLook() Type {
	return setupType("core.setup.look", false,
		func(_ context.Context, rc RunContext) (setup.Request, error) { return lookRequest(rc.Args) },
		func(args map[string]any) error { _, err := lookRequest(args); return err })
}

func applyArgs(args map[string]any) error {
	if n, ok := args["environment"].(int64); !ok || n < 0 || len(args) != 1 {
		return fmt.Errorf("this type takes environment only")
	}
	return nil
}

func setupApply() Type {
	return setupType("core.setup.apply", true, func(ctx context.Context, rc RunContext) (setup.Request, error) {
		values, err := rc.Secrets(ctx)
		if err != nil {
			return setup.Request{}, err
		}
		var text strings.Builder // longer than one value may be, so it comes in pieces
		for n := 0; ; n++ {
			piece, more := values[fmt.Sprintf("statement_%d", n)]
			if !more {
				break
			}
			text.WriteString(piece)
		}
		if text.Len() == 0 || values["signature"] == "" {
			return setup.Request{}, errors.New("SHISO gave no signed order")
		}
		return setup.Request{Environment: rc.Args["environment"].(int64),
			Order: &setup.Order{Statement: text.String(), Signature: values["signature"]}}, nil
	}, applyArgs)
}
