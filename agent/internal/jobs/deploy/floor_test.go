package deploy

import (
	"testing"
	"time"
)

// One number far ahead never lets an order count that is older than the last good one.
func TestTheFloorIsTheHighestNumberThatIsNotFarAhead(t *testing.T) {
	now := time.Date(2027, 1, 15, 8, 0, 0, 0, time.UTC)
	at := func(d time.Duration) int64 { return now.Add(d).UnixMilli() }
	last, ahead := at(0), at(8*time.Hour)
	state := NoState()
	for _, n := range []int64{last, ahead} {
		next, err := state.Use(n, time.UnixMilli(n))
		if err != nil {
			t.Fatal(err)
		}
		state = next
	}
	for name, c := range map[string]struct {
		number   int64
		clock    time.Duration
		accepted bool
	}{
		"older than the last good one":        {at(-time.Minute), 20 * time.Minute, false},
		"newer than the last good one":        {at(time.Minute), 20 * time.Minute, true},
		"below the one an hour ahead":         {at(7 * time.Hour), 7 * time.Hour, false},
		"after the one that the clock passed": {at(8*time.Hour + time.Minute), 8*time.Hour + time.Minute, true},
	} {
		if _, err := state.Use(c.number, now.Add(c.clock)); (err == nil) != c.accepted {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestAStateWithABadListOfUsedNumbersIsNotRead(t *testing.T) {
	long := make([]int64, remembered+1)
	for i := range long {
		long[i] = int64(i + 1)
	}
	for name, used := range map[string][]int64{"not ascending": {2, 1}, "twice": {1, 1}, "negative": {-1, 1}, "zero": {0}, "too long": long} {
		state := NoState()
		state.Used = used
		if _, err := ParseState([]byte(state.Text())); err == nil {
			t.Errorf("%s was read", name)
		}
	}
}
