package client

import (
	"encoding/json"
	"fmt"
	"net/http"
	"testing"
)

// says answers heartbeats as a platform does: takes says whether it knows the field, and after `until` beats with the
// field it is an older one again, which refuses what it does not know.
func says(h *harness, takes bool, until int) {
	with := 0
	h.respond = func(_ int, r rec, w http.ResponseWriter) {
		if r.path != heartbeatPath {
			w.WriteHeader(204)
			return
		}
		var m map[string]any
		json.Unmarshal(r.body, &m)
		if _, has := m["server"]; has {
			if with++; !takes || (until > 0 && with > until) {
				takes = false
				writeJSON(w, 400, map[string]any{"error": map[string]any{"code": "schema_invalid", "message": "no"}})
				return
			}
		}
		reply := map[string]any{"agent_id": agentID, "server_time_ms": h.serverNow().UnixMilli(), "protocol": Range{1, 1}}
		if takes {
			reply["takes_server"] = true
		}
		writeJSON(w, 200, reply)
	}
}

func servers(h *harness) (all []string) {
	for _, hb := range heartbeats(h) {
		b, _ := json.Marshal(hb["server"])
		all = append(all, string(b))
	}
	return all
}

func TestTheYesTravelsOnlyToAPlatformThatTakesIt(t *testing.T) {
	for name, c := range map[string]struct {
		takes bool
		keys  []string
		since string
		want  string // of the second beat
	}{
		"an older platform": {false, []string{"k"}, "s", "null"},
		"no yes":            {true, []string{}, "", `{"approval_keys":[]}`},
		"a yes":             {true, []string{"k"}, "s", `{"approval_keys":["k"],"since":"s"}`},
		"nobody can tell":   {true, nil, "", "null"},
	} {
		h := newHarness(t, Range{1, 1})
		h.client.ApprovalKeys = func() ([]string, string) { return c.keys, c.since }
		says(h, c.takes, 0)
		if err := h.run(40); err != nil {
			t.Fatal(err)
		}
		if got := servers(h); len(got) < 2 || got[0] != "null" || got[1] != c.want {
			t.Errorf("%s: %v", name, got)
		}
	}
}

// A platform that was rolled back refuses the field: the agent leaves it out again, so that heartbeats go on.
func TestAPlatformThatWasRolledBackStillHears(t *testing.T) {
	h := newHarness(t, Range{1, 1})
	h.client.ApprovalKeys = func() ([]string, string) { return []string{}, "" }
	says(h, true, 1)
	if err := h.run(80); err != nil {
		t.Fatal(err)
	}
	got := servers(h)
	if len(got) < 5 || got[1] == "null" || got[2] == "null" || fmt.Sprint(got[3:5]) != "[null null]" {
		t.Errorf("%v", got)
	}
}
