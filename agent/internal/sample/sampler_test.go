package sample

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

// startsOf runs the sampler with one probe that answers after `round`, and returns when each of
// the first `n` rounds started. `during` is called in the first round.
func startsOf(t *testing.T, s *Sampler, round time.Duration, n int, during func()) []time.Time {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	seen := make(chan time.Time, n)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		select {
		case seen <- time.Now():
		default:
		}
		time.Sleep(round)
	}))
	defer srv.Close()
	s.probes = []Probe{{ID: "slow", Kind: KindHTTP, Target: srv.URL}}
	done := make(chan struct{})
	go func() { s.Run(ctx); close(done) }()
	starts := make([]time.Time, 0, n)
	for len(starts) < n {
		select {
		case at := <-seen:
			starts = append(starts, at)
			if len(starts) == 1 && during != nil {
				during()
			}
		case <-time.After(10 * time.Second):
			t.Fatalf("only %d rounds started", len(starts))
		}
	}
	cancel()
	<-done
	return starts
}

func TestSlowProbesDoNotStretchTheBeat(t *testing.T) {
	s := New("/nonexistent", nil, quiet())
	s.interval = time.Second // below the real minimum, only to keep the test short
	starts := startsOf(t, s, 400*time.Millisecond, 5, nil)
	// Four intervals. With the round added to each it would be 5.6 seconds.
	if took := starts[4].Sub(starts[0]); took < 3*time.Second || took > 4800*time.Millisecond {
		t.Fatalf("five rounds started within %v, four intervals are 4s", took)
	}
}

func TestAnIntervalChangedDuringARoundCountsAtOnce(t *testing.T) {
	s := New("/nonexistent", nil, quiet())
	s.interval = time.Minute
	begun := time.Now()
	startsOf(t, s, 300*time.Millisecond, 2, func() {
		s.mu.Lock()
		defer s.mu.Unlock()
		s.interval = 100 * time.Millisecond // shorter than the round: the next one starts at once
	})
	if took := time.Since(begun); took > 5*time.Second {
		t.Fatalf("the second round started after %v", took)
	}
}

func TestABeatOfWholeMinutesStaysEarlyInTheMinute(t *testing.T) {
	for range 50 {
		s := New("/nonexistent", nil, quiet())
		for _, interval := range []time.Duration{time.Minute, 2 * time.Minute, 10 * time.Minute} {
			for second := range 60 { // whenever the agent was started
				start := time.Date(2026, 12, 24, 10, 0, second, 0, time.UTC)
				first := s.beat(start, interval)
				if off := first - interval; off < -30*time.Second || off > 30*time.Second {
					t.Fatalf("the first round is %v away from its interval", off)
				}
				at := start.Add(first)
				for range 100 {
					at = at.Add(20 * time.Millisecond) // the timer is a little late each time
					if at.Second() < 5 || at.Second() > 15 {
						t.Fatalf("a round started at second %d", at.Second())
					}
					at = at.Add(s.beat(at, interval))
				}
			}
		}
	}
}

func TestAnotherBeatIsLeftAsItIs(t *testing.T) {
	s := New("/nonexistent", nil, quiet())
	if d := s.beat(time.Now(), 75*time.Second); d != 75*time.Second {
		t.Fatalf("75 seconds became %v", d)
	}
}
