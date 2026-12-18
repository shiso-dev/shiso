package taskrun

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The vector is shared with the platform (platform/tests/test_task_type_vector.py): both sides
// must hold the same task types, mutation flags and noop.marker limits (R14, FL-15).
func TestRegistryEqualsTheSharedVector(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "docs", "protocol", "vectors", "task-types.json"))
	if err != nil {
		t.Fatalf("the shared vector is missing: %v", err)
	}
	var vector struct {
		Types []struct {
			Name     string `json:"name"`
			Mutation bool   `json:"mutation"`
		} `json:"types"`
		Limits map[string]struct {
			NamePattern string `json:"name_pattern"`
			MaxSleepMs  int    `json:"max_sleep_ms"`
		} `json:"limits"`
	}
	if err := json.Unmarshal(raw, &vector); err != nil {
		t.Fatal(err)
	}
	registry := Registry()
	if len(vector.Types) != len(registry) {
		t.Errorf("the vector lists %d types, the registry %d", len(vector.Types), len(registry))
	}
	for _, v := range vector.Types {
		got, ok := registry[v.Name]
		if !ok {
			t.Errorf("%s is in the vector but not in the registry", v.Name)
		} else if got.Mutation != v.Mutation {
			t.Errorf("%s: mutation is %v in the registry, %v in the vector", v.Name, got.Mutation, v.Mutation)
		}
	}
	marker := vector.Limits["noop.marker"]
	if marker.MaxSleepMs != maxMarkerSleep {
		t.Errorf("max_sleep_ms: vector %d, agent %d", marker.MaxSleepMs, maxMarkerSleep)
	}
	if want := strings.TrimSuffix(strings.TrimPrefix(markerNameRe.String(), "^"), "$"); marker.NamePattern != want {
		t.Errorf("name_pattern: vector %q, agent %q", marker.NamePattern, want)
	}
}
