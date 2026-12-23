package logs

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"time"
)

// The worst regex a request may use, over the largest record a reply may hold, finishes well
// inside the time limit. RE2 does not backtrack; its cost is text size times program size, and
// MaxRegexInsts is the bound on the second.
func TestWorstAcceptedRegexOverTheLargestRecordIsWithinTheTimeLimit(t *testing.T) {
	lim := DefaultLimits()
	half := (lim.MaxRegexInsts - 10) / 2
	worst := fmt.Sprintf(`[\s\S]{%d}[^q]{%d}q`, half, half) // just under the limit, and it cannot fail early
	if !smallProgram(worst, lim.MaxRegexInsts) {
		t.Fatalf("the test's own regex is over the limit: %d chars", len(worst))
	}
	f := newFake()
	head := odoo("ERROR", "boom")
	f.append(head)
	for i := 0; i < lim.MaxGroupLines; i++ {
		f.append("\t" + strings.Repeat("a", 200))
	}
	start := time.Now()
	r := Reader{Backend: f, Limits: lim}
	rep, err := r.Read(context.Background(), Query{Kind: KindFile, Ref: fileQuery.Ref, Limit: 10, Regex: worst})
	if err != nil || time.Since(start) > lim.SearchTime {
		t.Fatalf("%v after %v (%+v)", err, time.Since(start), rep.Lines)
	}
	t.Logf("worst regex over a %d-byte record: %v", lim.MaxGroupBytes, time.Since(start))
}
