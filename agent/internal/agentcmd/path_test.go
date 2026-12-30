package agentcmd

import (
	"bytes"
	"os"
	"testing"
)

// A job runs programs as root: it looks for them where the system's are, whatever it was started with.
func TestAJobLooksForProgramsInTheSystemOnly(t *testing.T) {
	t.Setenv("PATH", "/usr/local/bin:/srv/somebody/bin")
	Job(t.Context(), []string{"run", "nothing"}, func(string) string { return "" }, &bytes.Buffer{})
	if got := os.Getenv("PATH"); got != "/usr/sbin:/usr/bin:/sbin:/bin" {
		t.Errorf("PATH=%s", got)
	}
}
