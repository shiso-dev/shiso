package jobs

import (
	"bytes"
	"context"
	"strings"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/config"
)

// A server can move to another SHISO while a question waits for its answer, also one that never had a yes:
// the late answer writes nothing.
func TestAYesAnsweredAfterTheServerMovedWritesNothing(t *testing.T) {
	w := full(t)
	w.s.dropYes()
	w.write(config.DefaultPath, "platform_url = \"https://old.example.com\"\n")
	move := func() { w.write(config.DefaultPath, "platform_url = \"https://new.example.com\"\n") }
	var out bytes.Buffer
	err := w.s.allowServer(context.Background(), []string{"--approval-key", signerA}, &during{move, strings.NewReader("yes\n")}, &out)
	if err == nil || !strings.Contains(err.Error(), "changed while you were asked") || w.read(yesPath) != "" {
		t.Errorf("%v %s", err, w.read(yesPath))
	}
}

// SHISO has no screen that shows its key, so the question sends nobody to one.
func TestTheQuestionNamesNoPage(t *testing.T) {
	w := full(t)
	w.s.dropYes()
	out, err := w.allowServer("no\n", "--approval-key", signerA)
	if err == nil || !strings.Contains(out, signerA) || strings.Contains(out, "page of") {
		t.Errorf("%v\n%s", err, out)
	}
}

// The agent can be installed again with the same address: it is then another agent of SHISO's.
func TestAYesAnsweredAfterANewEnrolmentWritesNothing(t *testing.T) {
	w := full(t)
	w.s.dropYes()
	w.write("/etc/shiso-agent/enrolled.json", "{\"agent_id\":\"1\"}\n")
	enrol := func() { w.write("/etc/shiso-agent/enrolled.json", "{\"agent_id\":\"2\"}\n") }
	var out bytes.Buffer
	err := w.s.allowServer(context.Background(), []string{"--approval-key", signerA}, &during{enrol, strings.NewReader("yes\n")}, &out)
	if err == nil || !strings.Contains(err.Error(), "changed while you were asked") || w.read(yesPath) != "" {
		t.Errorf("%v %s", err, w.read(yesPath))
	}
}
