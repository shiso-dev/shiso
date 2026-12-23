// Package blocks holds the agent's compiled-in building blocks (AR61, decision 0155). Each block
// has a danger class fixed here, and arguments checked against a compiled schema after any
// substitution; a recipe's own declared types are never consulted for a safety decision.
package blocks

import (
	"context"
	"fmt"
	"regexp"
	"strings"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

// Danger is what a block can do. It is fixed in the signed agent, never read from a recipe.
type Danger string

const (
	Safe         Danger = "safe"          // reads state only
	ChangesState Danger = "changes_state" // restarts, starts or stops an adopted service
	ReadsSecrets Danger = "reads_secrets" // can return a secret (a configuration file, a container's environment)
	RunsCode     Danger = "runs_code"     // can make the host run something new
)

// Host is what a block may call: the fixed helper requests and nothing else. helper.Client is one.
type Host interface {
	ServiceAction(ctx context.Context, verb, unit string) error
	ContainerAction(ctx context.Context, verb, name string) (id string, err error)
	SystemdShow(ctx context.Context, unit string, properties ...string) (string, error)
	DockerGet(ctx context.Context, path string) (int, []byte, error)
}

// Block is one building block. Run is nil for a block that is classified here but that this agent
// does not implement yet: it still counts, so that a recipe naming it is refused by its class.
type Block struct {
	Name   string
	Danger Danger
	Check  func(args map[string]any) error
	Run    func(ctx context.Context, h Host, args map[string]any) (map[string]any, error)
}

var (
	unitRe = regexp.MustCompile(`^[A-Za-z0-9._-]+\.service$`)
)

// CheckUnit: an exact unit name; no `@` or `%` instance tricks, no `..`, no leading `-`.
func CheckUnit(u string) error {
	if len(u) > 256 || !unitRe.MatchString(u) || u[0] == '-' || strings.Contains(u, "..") {
		return fmt.Errorf("unit must be an exact name matching %s", unitRe)
	}
	return nil
}

// CheckServiceUnit: a unit that may be restarted, started and stopped as a service. A job of SHISO's is
// none: it starts only from its own core recipe.
func CheckServiceUnit(u string) error {
	if helper.IsJobUnit(u) {
		return fmt.Errorf("unit is a SHISO job, not a service")
	}
	return CheckUnit(u)
}

// CheckContainer: an exact container name, by the helper's rule.
func CheckContainer(name string) error {
	if !helper.ValidContainerName(name) {
		return fmt.Errorf("container is not a container name")
	}
	return nil
}

// oneString checks that args holds exactly the key, a string, and that check accepts it.
func oneString(key string, check func(string) error) func(map[string]any) error {
	return func(args map[string]any) error {
		for k := range args {
			if k != key {
				return fmt.Errorf("unknown argument %q", k)
			}
		}
		v, ok := args[key].(string)
		if !ok {
			return fmt.Errorf("%s is required and is a string", key)
		}
		return check(v)
	}
}

var (
	checkUnitArg      = oneString("unit", CheckUnit)
	checkServiceArg   = oneString("unit", CheckServiceUnit)
	checkContainerArg = oneString("container", CheckContainer)
)

func serviceBlock(verb string) Block {
	return Block{Name: "systemd." + verb, Danger: ChangesState, Check: checkServiceArg,
		Run: func(ctx context.Context, h Host, a map[string]any) (map[string]any, error) {
			return map[string]any{}, h.ServiceAction(ctx, verb, a["unit"].(string))
		}}
}

func containerBlock(verb string) Block {
	return Block{Name: "docker." + verb, Danger: ChangesState, Check: checkContainerArg,
		Run: func(ctx context.Context, h Host, a map[string]any) (map[string]any, error) {
			id, err := h.ContainerAction(ctx, verb, a["container"].(string))
			return map[string]any{"id": id}, err
		}}
}

// declared are blocks the agent classifies but does not implement in this release. Their class is
// what makes a platform-sent recipe that names one refused (AR61 points 3 and 4).
func declared(d Danger, names ...string) []Block {
	var out []Block
	for _, n := range names {
		out = append(out, Block{Name: n, Danger: d})
	}
	return out
}

var registry = func() map[string]Block {
	all := []Block{
		serviceBlock("restart"), serviceBlock("start"), serviceBlock("stop"),
		containerBlock("restart"), containerBlock("start"), containerBlock("stop"),
		{Name: "systemd.show", Danger: Safe, Check: checkUnitArg, Run: showUnit},
		{Name: "docker.inspect", Danger: Safe, Check: checkContainerArg, Run: inspectContainer},
	}
	all = append(all, declared(ReadsSecrets, "file.read", "docker.env", "env.read")...)
	all = append(all, declared(RunsCode, "file.write", "command.run", "odoo.backup", "odoo.restore", "odoo.module_update", "package.install")...)
	m := map[string]Block{}
	for _, b := range all {
		m[b.Name] = b
	}
	return m
}()

// Lookup returns a block by name.
func Lookup(name string) (Block, bool) { b, ok := registry[name]; return b, ok }

// Call checks the arguments against the block's schema, then runs it.
func Call(ctx context.Context, h Host, name string, args map[string]any) (map[string]any, error) {
	b, ok := registry[name]
	if !ok || b.Run == nil {
		return nil, fmt.Errorf("block %q is not available", name)
	}
	if err := b.Check(args); err != nil {
		return nil, fmt.Errorf("block %s: %w", name, err)
	}
	return b.Run(ctx, h, args)
}
