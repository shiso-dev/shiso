package setup

import (
	"encoding/json"
	"os"
	"testing"
)

// The same vectors as for SHISO, which makes the number of the text it shows.
func TestSumVectors(t *testing.T) {
	raw, err := os.ReadFile("../../../../docs/protocol/vectors/setup-sum.json")
	if err != nil {
		t.Fatal(err)
	}
	var vectors struct {
		Cases []struct {
			ID     string
			Lines  []string
			SHA256 string
		}
	}
	if err := json.Unmarshal(raw, &vectors); err != nil || len(vectors.Cases) == 0 {
		t.Fatal(err)
	}
	for _, c := range vectors.Cases {
		if got := Sum(c.Lines); got != c.SHA256 {
			t.Errorf("%s: %s, want %s", c.ID, got, c.SHA256)
		}
	}
}
