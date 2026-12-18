package taskrun

import (
	"context"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/discover"
)

// discoverEnv is where the discovery observations read from; tests replace it.
var discoverEnv = discover.Default

func discovery(name string, run func(context.Context, discover.Env) (map[string]any, error)) Type {
	return Type{Name: name, Version: 1, Mutation: false, Timeout: 2 * time.Minute, ValidateArgs: noArgs,
		Run: func(ctx context.Context, _ RunContext) (map[string]any, error) { return run(ctx, discoverEnv()) }}
}
