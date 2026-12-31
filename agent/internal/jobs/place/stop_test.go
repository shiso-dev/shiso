package place

import (
	"bytes"
	"context"
	"slices"
	"testing"
)

// A stop is noticed after the copy too: while the links are written, the folders closed or the content counted.
func TestAStopAfterTheCopyLeavesNoRelease(t *testing.T) {
	for _, when := range []string{"links", "close", "count", "finish"} {
		t.Run(when, func(t *testing.T) { stopAt(t, when) })
	}
}

func stopAt(t *testing.T, when string) {
	t.Helper()
	g := newRig(t)
	number := g.fetched(commit, map[string]string{"a/b": "1", "l": "->a/b"})
	g.write("request/request.json", request(commit, commit, number).Text())
	ctx, stop := context.WithCancel(context.Background())
	defer stop()
	var out bytes.Buffer
	job := g.job
	job.Out = &out
	seen := false
	job.step = func(at string) {
		if at == when {
			seen = true
			stop()
		}
	}
	if exit := job.Run(ctx); !seen || exit != 1 {
		t.Fatalf("seen %v, exit %d: %s", seen, exit, out.String())
	}
	if there := g.there(); !slices.Equal(there, []string{}) {
		t.Errorf("left: %v", there)
	}
}
