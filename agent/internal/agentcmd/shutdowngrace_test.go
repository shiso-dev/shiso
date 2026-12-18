package agentcmd

import (
	"testing"
	"time"

	"github.com/shiso-dev/shiso/agent/internal/config"
)

// The shutdown grace is the default unless agent.toml shortens it; a longer or invalid value is refused.
func TestShutdownGraceOverride(t *testing.T) {
	if g, err := graceFor(config.Config{}); err != nil || g != shutdownGrace {
		t.Fatalf("absent: %v %v", g, err)
	}
	if g, err := graceFor(config.Config{ShutdownGraceSeconds: 10}); err != nil || g != 10*time.Second {
		t.Fatalf("set: %v %v", g, err)
	}
	if _, err := graceFor(config.Config{ShutdownGraceSeconds: int(shutdownGrace/time.Second) + 1}); err == nil {
		t.Fatal("above the default must be refused")
	}
	for _, v := range []string{"0", "-5", "ten"} {
		if _, err := config.Parse("platform_url = \"https://a.b\"\nshutdown_grace_seconds = \"" + v + "\""); err == nil {
			t.Fatalf("%s must be refused", v)
		}
	}
}
