package blocks

import (
	"fmt"
	"strings"
)

// MaxPlatformSteps is the most steps a platform-sent recipe may have.
const MaxPlatformSteps = 32

// Step is one step of a recipe: a block name and its arguments.
type Step struct {
	Block string
	Args  map[string]any
}

// VetPlatformRecipe is the agent's check of a recipe the platform sent (recipe.run). Where a recipe
// comes from is decided by task type, never by a name inside it: a name starting `core.` is refused,
// because a core recipe is only ever run through its own `core.` task type. Every block must be
// known, of class safe or changes_state, with arguments inside its schema. It reports whether the
// recipe changes state, which is what needs a lease, a fencing generation and an approval.
func VetPlatformRecipe(name string, steps []Step) (changesState bool, err error) {
	if strings.HasPrefix(name, "core.") {
		return false, fmt.Errorf("a recipe sent by the platform cannot carry a core name")
	}
	if len(steps) == 0 || len(steps) > MaxPlatformSteps {
		return false, fmt.Errorf("a recipe has 1 to %d steps", MaxPlatformSteps)
	}
	for i, s := range steps {
		b, ok := registry[s.Block]
		switch {
		case !ok:
			return false, fmt.Errorf("step %d: unknown block %q", i+1, s.Block)
		case b.Danger == ReadsSecrets || b.Danger == RunsCode:
			return false, fmt.Errorf("step %d: block %s is %s and runs only inside a core recipe", i+1, s.Block, b.Danger)
		case b.Run == nil || b.Check == nil:
			return false, fmt.Errorf("step %d: block %s is not available", i+1, s.Block)
		}
		if err := b.Check(s.Args); err != nil {
			return false, fmt.Errorf("step %d: %w", i+1, err)
		}
		changesState = changesState || b.Danger == ChangesState
	}
	return changesState, nil
}
