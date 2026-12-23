package sample

import (
	"context"
	"encoding/json"
	"log/slog"
	"math/rand/v2"
	"sort"
	"sync"
	"sync/atomic"
	"time"
)

const probeWorkers = 8 // probes run at most this many at a time

// Sampler runs the loop. Configure is called with each heartbeat reply.
type Sampler struct {
	Queue     *Queue
	Helper    Helper // nil: unit and container probes report state 0
	AllowPath string // the host's own target list (config probe_targets_path)
	Log       *slog.Logger

	// Counters of what the agent turned away, for the log and tests.
	Invalid, Refused atomic.Int64

	mu       sync.Mutex
	probes   []Probe
	interval time.Duration
	second   time.Duration // of the minute in which a round starts, see `beat`
	host     hostReader
}

func New(allowPath string, h Helper, log *slog.Logger) *Sampler {
	return &Sampler{Queue: &Queue{}, Helper: h, AllowPath: allowPath, Log: log,
		interval: DefaultInterval * time.Second, second: 5*time.Second + rand.N(10*time.Second)}
}

// Pending, Ack and Configure make the Sampler what the client's heartbeat talks to.
func (s *Sampler) Pending() ([]Sample, int64)       { return s.Queue.Pending() }
func (s *Sampler) Ack(sent []Sample, dropped int64) { s.Queue.Ack(sent, dropped) }

// Configure takes the probe list and interval of a heartbeat reply. An entry that is invalid or
// not on the host's own list is dropped and counted; a refused target is named in the log.
func (s *Sampler) Configure(raw []json.RawMessage, intervalS int) {
	allowed, err := LoadAllowlist(s.AllowPath)
	if err != nil {
		s.Log.Warn("the host's probe target list is unreadable; no probe runs", "path", s.AllowPath, "error", err)
		allowed = Allowlist{}
	}
	acc := Accept(raw, allowed, func(id string) {
		s.Log.Warn("probe refused: the id is not in this host's own list", "id", id)
	})
	s.Invalid.Add(int64(acc.Invalid))
	s.Refused.Add(int64(acc.Refused))
	s.mu.Lock()
	defer s.mu.Unlock()
	s.probes = acc.Probes
	if intervalS > 0 {
		s.interval = time.Duration(min(max(intervalS, MinInterval), MaxInterval)) * time.Second
	}
}

func (s *Sampler) settings() ([]Probe, time.Duration) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.probes, s.interval
}

// beat is the time from the start of one round to the next. SHISO keeps the minute in which a sample
// arrives, up to 41 seconds after its round starts (probes 5, next heartbeat 36). So a beat of whole
// minutes stays early in the minute: near its end, samples would share a minute and leave one empty.
func (s *Sampler) beat(start time.Time, interval time.Duration) time.Duration {
	if interval%time.Minute != 0 {
		return interval
	}
	return start.Add(interval - s.second).Round(time.Minute).Add(s.second).Sub(start)
}

// Run samples now and then every interval until ctx ends. The interval counts from the start of a
// round, so slow probes do not stretch it.
func (s *Sampler) Run(ctx context.Context) {
	for {
		start := time.Now()
		s.Queue.Push(s.Take(ctx, start))
		_, interval := s.settings()
		t := time.NewTimer(s.beat(start, interval) - time.Since(start))
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C:
		}
	}
}

// Take reads the host and runs the probes once. At most MaxValues values are kept: the host's
// first, then the probes' in list order.
func (s *Sampler) Take(ctx context.Context, now time.Time) Sample {
	probes, interval := s.settings()
	values := s.host.read(ctx, s.Queue.Len())
	// The round ends well inside the interval: a probe still running then reports its failure.
	roundCtx, cancel := context.WithTimeout(ctx, interval/2)
	defer cancel()
	results := s.runAll(roundCtx, probes)
	for i := range probes {
		names := make([]string, 0, len(results[i]))
		for name := range results[i] {
			names = append(names, name)
		}
		sort.Strings(names)
		for _, name := range names {
			if len(values) >= MaxValues {
				s.Log.Debug("sample is full; probe values left out", "probe", probes[i].ID)
				break
			}
			values[probes[i].ID+"."+name] = results[i][name]
		}
	}
	return Sample{AtMS: now.UnixMilli(), Values: values}
}

func (s *Sampler) runAll(ctx context.Context, probes []Probe) []Result {
	out := make([]Result, len(probes))
	sem := make(chan struct{}, probeWorkers)
	var wg sync.WaitGroup
	for i, p := range probes {
		wg.Add(1)
		sem <- struct{}{}
		go func() {
			defer wg.Done()
			defer func() { <-sem }()
			out[i] = s.run(ctx, p)
		}()
	}
	wg.Wait()
	return out
}

func (s *Sampler) run(ctx context.Context, p Probe) Result {
	switch p.Kind {
	case KindHTTP:
		return HTTPProbe(ctx, p)
	case KindTCP:
		return TCPProbe(ctx, p)
	}
	if s.Helper == nil {
		return Result{"state": 0}
	}
	if p.Kind == KindUnit {
		return UnitProbe(ctx, s.Helper, p)
	}
	return ContainerProbe(ctx, s.Helper, p)
}
