package transfer

import "testing"

// A store that was closed is followed by the next one of its month, with a number behind it.
func TestAStoreWithANumberIsItsEnvironments(t *testing.T) {
	const head = "shiso-0a1b/ab12/e7/0123456789abcdef/"
	for path, sound := range map[string]bool{
		head + "2026-12-2": true, head + "all-13": true, head + "all": true,
		head + "all-0": false, head + "all-": false, head + "all-2/x": false,
	} {
		if (storeRe.FindStringSubmatch(path) != nil) != sound {
			t.Errorf("%s: sound should be %v", path, sound)
		}
	}
}
