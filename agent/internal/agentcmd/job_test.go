package agentcmd

import (
	"bytes"
	"strings"
	"testing"
)

// The job's output is what the platform will read: one JSON line per event, also for a wrong command.
func TestJobRefusesWhatItDoesNotKnow(t *testing.T) {
	getenv := func(string) string { return "" }
	for _, args := range [][]string{nil, {"run"}, {"allow", "backup"}, {"run", "restore"}} {
		var out bytes.Buffer
		if code := Job(t.Context(), args, getenv, &out); code != ExitUsage || out.Len() != 0 {
			t.Errorf("%v: exit %d, output %q", args, code, out.String())
		}
	}
	var out bytes.Buffer
	if code := Job(t.Context(), []string{"run", "backup", "--database", "host=evil", "--role", "odoo"}, getenv, &out); code != ExitUsage {
		t.Errorf("exit %d", code)
	}
	if s := out.String(); !strings.Contains(s, `"error":"bad_arguments"`) || strings.Contains(s, "evil") || strings.Count(s, "\n") != 1 {
		t.Errorf("output %q", s)
	}
}
