package taskrun

import (
	"testing"
	"time"
)

// The agent's shutdown wait comes from the task types, not from a constant (OPS-16).
func TestLongestTimeoutIsTheLargestTimeoutOfTheRegisteredTypes(t *testing.T) {
	var want time.Duration
	for _, ty := range Registry() {
		want = max(want, ty.Timeout)
	}
	if got := LongestTimeout(Registry()); got != want || got < 150*time.Second {
		t.Fatalf("LongestTimeout = %v, want %v (and at least the 150 s of a restart task)", got, want)
	}
	extra := map[string]Type{"slow": {Name: "slow", Timeout: 9 * time.Minute}, "fast": {Name: "fast", Timeout: time.Second}}
	if got := LongestTimeout(extra); got != 9*time.Minute {
		t.Fatalf("LongestTimeout of a custom set = %v", got)
	}
}
