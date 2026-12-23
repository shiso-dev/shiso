package blocks

import "github.com/shiso-dev/shiso/agent/internal/discover"

// Redact removes secret values from text: one list for the agent, in discover.RedactText.
func Redact(s string) string { return discover.RedactText(s) }

// RedactValues redacts every string in a decoded JSON value.
func RedactValues(v any) any {
	switch x := v.(type) {
	case string:
		return Redact(x)
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, e := range x {
			out[k] = RedactValues(e)
		}
		return out
	case []any:
		out := make([]any, len(x))
		for i, e := range x {
			out[i] = RedactValues(e)
		}
		return out
	}
	return v
}
