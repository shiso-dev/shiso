package deploy

import (
	"testing"
	"time"
)

// A clock that was far ahead and is put right: what is recorded from then never stands in the way, and no order that
// was accepted runs again when the clock reaches its number.
func TestNoAcceptedNumberRunsAgainAfterAFarAheadClock(t *testing.T) {
	now := time.Date(2027, 1, 15, 8, 0, 0, 0, time.UTC)
	at := func(d time.Duration) int64 { return now.Add(d).UnixMilli() }
	before, first, second := at(-time.Minute), at(8*time.Hour), at(10*time.Hour)
	state := NoState()
	use := func(number int64, clock time.Duration, accepted bool) {
		t.Helper()
		next, err := state.Use(number, now.Add(clock))
		if (err == nil) != accepted {
			t.Errorf("number %d at %v: %v", number-at(0), clock, err)
		}
		state = next
	}
	use(before, 0, true)
	use(first, 8*time.Hour, true) // the clock is ahead
	use(second, 10*time.Hour, true)
	use(at(0), 0, true) // it is put right
	for _, old := range []int64{before, first, second} {
		use(old, 0, false)
		use(old, 8*time.Hour, false) // the first counts again here, the second is still far ahead
		use(old, 10*time.Hour, false)
	}
	if state.LastNumber != at(0) || !state.Spent(first) {
		t.Errorf("%+v", state)
	}
	if again, err := ParseState([]byte(state.Text())); err != nil || again.Text() != state.Text() {
		t.Errorf("%v", err)
	}
	for i := range remembered + 5 {
		use(at(time.Duration(i+1)*time.Second), time.Hour, true)
	}
	if len(state.Used) != remembered {
		t.Errorf("%d numbers are kept", len(state.Used))
	}
	for _, old := range []int64{before, first, second} {
		use(old, 8*time.Hour, false)
		use(old, 10*time.Hour, false)
	}
}
