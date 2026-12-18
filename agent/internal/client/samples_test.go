package client

import (
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"testing"

	"github.com/shiso-dev/shiso/agent/internal/sample"
)

func heartbeats(h *harness) []map[string]any {
	var out []map[string]any
	for _, r := range h.recs {
		if r.path == heartbeatPath {
			var m map[string]any
			json.Unmarshal(r.body, &m)
			out = append(out, m)
		}
	}
	return out
}

func withSampler(h *harness, n int) *sample.Sampler {
	s := sample.New("/nonexistent", nil, slog.New(slog.NewTextHandler(io.Discard, nil)))
	for i := 0; i < n; i++ {
		s.Queue.Push(sample.Sample{AtMS: int64(1000 + i), Values: map[string]int64{"host.uptime_s": 5}})
	}
	h.client.Samples = s
	return s
}

// (f) an older platform answers without `interval_s`: it would refuse `samples`, so none is sent.
func TestNoSamplesAreSentToAPlatformThatDoesNotAnswerWithAnInterval(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	s := withSampler(h, 3)
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path == heartbeatPath {
			h.heartbeatOK(w)
			return
		}
		w.WriteHeader(204)
	}
	if err := h.run(40); err != nil {
		t.Fatal(err)
	}
	for _, hb := range heartbeats(h) {
		if _, has := hb["samples"]; has {
			t.Fatalf("an old platform got samples: %v", hb)
		}
	}
	if s.Queue.Len() != 3 {
		t.Fatalf("queue changed: %d", s.Queue.Len())
	}
}

// A new platform: the first heartbeat has no samples (nothing known yet), the next ones do, and a
// 200 empties the queue; a failed heartbeat does not.
func TestSamplesTravelWithTheHeartbeatAndLeaveTheQueueOnlyOnA200(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	s := withSampler(h, 4)
	fail := true
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path != heartbeatPath {
			w.WriteHeader(204)
			return
		}
		var m map[string]any
		json.Unmarshal(r.body, &m)
		if _, has := m["samples"]; has && fail {
			writeJSON(w, 500, map[string]any{"error": map[string]any{"code": "internal", "message": "down"}})
			fail = false
			return
		}
		writeJSON(w, 200, map[string]any{"agent_id": agentID, "server_time_ms": h.serverNow().UnixMilli(),
			"protocol": Range{1, 1}, "interval_s": 45, "probes": []any{}})
	}
	if err := h.run(40); err != nil {
		t.Fatal(err)
	}
	var withSamples int
	for _, hb := range heartbeats(h) {
		if list, ok := hb["samples"].([]any); ok {
			withSamples++
			if len(list) != 4 {
				t.Fatalf("samples sent: %d, want the 4 queued", len(list))
			}
		}
	}
	if withSamples != 2 { // one answered 500 and kept the queue, the repeat got a 200
		t.Fatalf("heartbeats with samples: %d, want 2", withSamples)
	}
	if s.Queue.Len() != 0 {
		t.Fatalf("queue not emptied after a 200: %d", s.Queue.Len())
	}
}

// S2: the platform is rolled back to a version with a strict heartbeat schema. The agent that was
// sending samples gets a 400, falls back to plain heartbeats and keeps heartbeating.
func TestAgentFallsBackToPlainHeartbeatsAfterAPlatformRollback(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	s := withSampler(h, 2)
	rolledBack := false
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path != heartbeatPath {
			w.WriteHeader(204)
			return
		}
		var m map[string]any
		json.Unmarshal(r.body, &m)
		if _, has := m["samples"]; has {
			rolledBack = true // the old platform refuses what it does not know
			writeJSON(w, 400, map[string]any{"error": map[string]any{"code": "schema_invalid", "message": "x"}})
			return
		}
		reply := map[string]any{"agent_id": agentID, "server_time_ms": h.serverNow().UnixMilli(), "protocol": Range{1, 1}}
		if !rolledBack {
			reply["interval_s"] = 60
		}
		writeJSON(w, 200, reply)
	}
	if err := h.run(80); err != nil {
		t.Fatal(err)
	}
	withSamples, plainAfter := 0, 0
	for _, hb := range heartbeats(h) {
		if _, has := hb["samples"]; has {
			withSamples++
		} else if rolledBack && withSamples > 0 {
			plainAfter++
		}
	}
	if withSamples != 1 || plainAfter < 2 {
		t.Fatalf("samples were sent %d times; plain heartbeats after the refusal: %d", withSamples, plainAfter)
	}
	if s.Queue.Len() != 0 {
		t.Fatalf("the refused batch stays in the queue and would be sent again: %d", s.Queue.Len())
	}
}
