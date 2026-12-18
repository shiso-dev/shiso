// Package sample is the agent's own sampling loop (decision 0170, points 1 and 2): every minute it
// reads the host's numbers and runs the probes the platform asked for, keeps the readings in a
// small bounded queue, and the heartbeat carries them. Samples are not tasks and not operations.
//
// Everything that travels is a number from a fixed list (docs/protocol/schemas/sample.json), so no
// string from the host, hostile or secret, leaves it.
package sample

import "sync"

const (
	QueueMax        = 10 // samples kept while the platform is away; the oldest is dropped first
	MaxValues       = 30 // values in one sample (sample.json maxProperties)
	DefaultInterval = 60 // seconds, until the platform says otherwise
	MinInterval     = 30
	MaxInterval     = 3600
)

// Sample is one reading: the agent's time and `<owner>.<metric>` values (owner "host" or a probe id).
type Sample struct {
	AtMS   int64            `json:"at_ms"`
	Values map[string]int64 `json:"values"`
}

// Queue holds the samples not yet acknowledged and counts the ones it had to drop.
type Queue struct {
	mu      sync.Mutex
	items   []Sample
	dropped int64
}

func (q *Queue) Push(s Sample) {
	q.mu.Lock()
	defer q.mu.Unlock()
	q.items = append(q.items, s)
	if over := len(q.items) - QueueMax; over > 0 {
		q.items = append([]Sample(nil), q.items[over:]...)
		q.dropped += int64(over)
	}
}

// Len is how many samples wait.
func (q *Queue) Len() int {
	q.mu.Lock()
	defer q.mu.Unlock()
	return len(q.items)
}

// Pending returns a copy of the waiting samples and the drop count; nothing is removed.
func (q *Queue) Pending() ([]Sample, int64) {
	q.mu.Lock()
	defer q.mu.Unlock()
	return append([]Sample(nil), q.items...), q.dropped
}

// Ack removes the samples that were sent (by their time, so a sample dropped or added while the
// heartbeat was in flight does not shift the others) and `dropped` from the count, after a 200.
func (q *Queue) Ack(sent []Sample, dropped int64) {
	q.mu.Lock()
	defer q.mu.Unlock()
	last := int64(-1)
	if len(sent) > 0 {
		last = sent[len(sent)-1].AtMS
	}
	kept := q.items[:0:0]
	for _, s := range q.items {
		if s.AtMS > last {
			kept = append(kept, s)
		}
	}
	q.items = kept
	q.dropped = max(0, q.dropped-dropped)
}
