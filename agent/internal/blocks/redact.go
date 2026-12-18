package blocks

import "regexp"

// NOTE (M06-7 review F6): this is a stand-in. M06-6 replaces it with the shared redaction function
// (one way per concern); delete it when that merges. It over-redacts and handles only the first
// token of a quoted value that contains spaces.

var redactions = []struct {
	re   *regexp.Regexp
	with string
}{
	{regexp.MustCompile(`([A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]*):[^\s@/]+@`), "${1}:[redacted]@"}, // a DSN's password
	{regexp.MustCompile(`(?i)(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}`), "${1} [redacted]"},
	{regexp.MustCompile(`(?i)((?:pass(?:word|wd)?|secret|token|api[_-]?key|auth\w*|key)["']?\s*[:=]\s*["']?)[^\s"',;&]+`), "${1}[redacted]"},
}

// Redact removes secret values from text: a DSN's password, a bearer token, a `name=value` or
// `"name": "value"` pair whose name says secret. Interim: the shared redaction function (M06-6)
// replaces this when it merges.
func Redact(s string) string {
	for _, r := range redactions {
		s = r.re.ReplaceAllString(s, r.with)
	}
	return s
}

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
