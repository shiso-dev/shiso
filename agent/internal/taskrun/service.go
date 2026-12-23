package taskrun

import (
	"context"
	"fmt"
	"regexp"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/blocks"
	"github.com/shiso-dev/shiso/agent/internal/helper"
	"github.com/shiso-dev/shiso/agent/internal/recipes"
)

// serviceHost is what the core.service.* recipes call; tests replace it. It is the helper client:
// the agent itself holds no privilege, and the helper decides what is adopted on this host.
var serviceHost = func() blocks.Host { return helper.Client{} }

// servicePoll is how often a recipe reads the state while it waits for it.
var servicePoll = time.Second

const (
	defaultWaitSeconds = 60
	maxWaitSeconds     = 120
)

var serviceResourceRe = regexp.MustCompile(`^service:[0-9]{1,19}\.([A-Za-z0-9][A-Za-z0-9_.-]{0,126})$`)

// serviceType is core.service.<action> v1. Args: exactly one of {"unit": "<name>.service"} or
// {"container": "<name>"}, and an optional "wait_seconds" (1 to 120, default 60).
func serviceType(action string) Type {
	return Type{Name: "core.service." + action, Version: 1, Mutation: true, Timeout: (maxWaitSeconds + 30) * time.Second,
		ValidateArgs: serviceArgs,
		Run: func(ctx context.Context, rc RunContext) (map[string]any, error) {
			return runService(ctx, rc, action)
		}}
}

func serviceArgs(args map[string]any) error {
	_, hasUnit := args["unit"]
	_, hasContainer := args["container"]
	if hasUnit == hasContainer {
		return fmt.Errorf("give exactly one of unit and container")
	}
	for k := range args {
		if k != "unit" && k != "container" && k != "wait_seconds" {
			return fmt.Errorf("unknown argument %q", k)
		}
	}
	if hasUnit {
		if u, ok := args["unit"].(string); !ok || blocks.CheckServiceUnit(u) != nil {
			return fmt.Errorf("unit is not an exact unit name")
		}
	} else if c, ok := args["container"].(string); !ok || blocks.CheckContainer(c) != nil {
		return fmt.Errorf("container is not an exact container name")
	}
	if v, present := args["wait_seconds"]; present {
		if n, ok := v.(int64); !ok || n < 1 || n > maxWaitSeconds {
			return fmt.Errorf("wait_seconds must be an integer from 1 to %d", maxWaitSeconds)
		}
	}
	return nil
}

func runService(ctx context.Context, rc RunContext, action string) (map[string]any, error) {
	target := map[string]any{}
	name := ""
	for _, k := range []string{"unit", "container"} {
		if v, ok := rc.Args[k].(string); ok {
			target[k], name = v, v
		}
	}
	// Every state-changing step is limited to the envelope's resource (AR61 point 7).
	if m := serviceResourceRe.FindStringSubmatch(rc.Resource); m == nil || m[1] != name {
		return nil, fmt.Errorf("the task's resource does not name this service")
	}
	wait := defaultWaitSeconds * time.Second
	if n, ok := rc.Args["wait_seconds"].(int64); ok {
		wait = time.Duration(n) * time.Second
	}
	out, err := recipes.Service(ctx, serviceHost(), action, target, wait, servicePoll)
	if out != nil {
		out, _ = blocks.RedactValues(out).(map[string]any)
	}
	if err != nil {
		return nil, fmt.Errorf("%s", blocks.Redact(err.Error())+stateNote(out))
	}
	return out, nil
}

// stateNote adds the real state after a failed action to the message, so the platform reports it.
func stateNote(out map[string]any) string {
	if after, ok := out["after"].(map[string]any); ok {
		return fmt.Sprintf(" (state after: %v)", after["state"])
	}
	return ""
}
