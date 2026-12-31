package fetch

import (
	"encoding/json"
	"os"
	"testing"
)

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

// SHISO resolves an address that begins at the main repository's in the same way: the vectors hold the two together.
func TestRelativeSubmoduleAddresses(t *testing.T) {
	raw, err := os.ReadFile("../../../../docs/protocol/vectors/submodule-addresses.json")
	if err != nil {
		t.Fatal(err)
	}
	var vectors struct {
		Cases []struct {
			Main, URL string
			Place     *string
		}
		Nested []struct {
			Main, Outer, URL string
			Submodules       []string
			Error            string
		}
	}
	if err := json.Unmarshal(raw, &vectors); err != nil || len(vectors.Cases) == 0 {
		t.Fatal(err)
	}
	for _, c := range vectors.Cases {
		main, good := parseAddress(c.Main)
		if !good {
			t.Fatal(c.Main)
		}
		want := ""
		if c.Place != nil {
			want = *c.Place
		}
		if got := modulePlace(main, c.URL); got != want {
			t.Errorf("%q from %s: %q, want %q", c.URL, c.Main, got, want)
		}
	}
	for _, c := range vectors.Nested {
		main, _ := parseAddress(c.Main)
		outer, _ := parseAddress(c.Outer)
		own := map[string]bool{}
		for _, url := range c.Submodules {
			own[modulePlace(main, url)] = true
		}
		if got, _ := nestedWord(own, outer, c.URL); got != c.Error {
			t.Errorf("%q in %s: %v", c.URL, c.Outer, got)
		}
	}
	if len(vectors.Nested) == 0 {
		t.Error("no nested cases")
	}
}

// A path that no server can write gets no number from SHISO either: the vectors hold the two together.
func TestPathsAServerCanWrite(t *testing.T) {
	raw, err := os.ReadFile("../../../../docs/protocol/vectors/submodule-addresses.json")
	if err != nil {
		t.Fatal(err)
	}
	var vectors struct {
		Paths []struct {
			Path  string
			Taken bool
		}
	}
	if err := json.Unmarshal(raw, &vectors); err != nil || len(vectors.Paths) == 0 {
		t.Fatal(err)
	}
	for _, c := range vectors.Paths {
		if got := cleanPath(c.Path); got != c.Taken {
			t.Errorf("%d bytes: %v, want %v", len(c.Path), got, c.Taken)
		}
	}
}
