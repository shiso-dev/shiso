package fetch

import "testing"

// The command that writes the list and the job that reads it ask the same question about its addresses.
func TestPlacesOfAList(t *testing.T) {
	for _, good := range [][]string{{"git@host:a/b.git", "ssh://git@host/a/c"}, {"https://host/a/b"}} {
		if !Places(good) {
			t.Error(good)
		}
	}
	for _, bad := range [][]string{{"ssh://host/a/b"}, {"ssh://git@host:0/a/b"}, {"git@host:a/b.git", "https://HOST/a/b"}} {
		if Places(bad) {
			t.Error(bad)
		}
	}
}
