package agentcmd

import (
	"context"
	"strings"
	"testing"
)

// The unit of the database copy starts `job run try-copy`: the command has to know it. Without a list on this
// machine the body says so and does nothing.
func TestJobKnowsTheDatabaseCopy(t *testing.T) {
	var out strings.Builder
	code := Job(context.Background(), []string{"run", "try-copy", "--environment", "1", "--name", "none-here", "--python", "/usr/bin/python3", "--odoo", "/opt/odoo/odoo-bin"},
		func(string) string { return "" }, &out)
	if code != ExitFailure || !strings.Contains(out.String(), "bad_list") {
		t.Errorf("not built: `job run try-copy` ended %d and said %q", code, out.String())
	}
}
