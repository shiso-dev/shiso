package fetch

import "testing"

// Files, programs and links count over all repositories of a version; the folder of a submodule is none.
func TestAVersionHasALimitOfFiles(t *testing.T) {
	r := &room{left: mostVersion}
	for n := range mostFiles {
		if err := r.take(entry{mode: modeFile, path: "a"}, "a"); err != nil {
			t.Fatalf("file %d: %v", n, err)
		}
	}
	if err := r.take(entry{mode: modeModule, path: "sub"}, "a"); err != nil {
		t.Fatalf("a submodule counted: %v", err)
	}
	if err := r.take(entry{mode: modeProgram, path: "a"}, "a"); err == nil || err.Error() != tooManyFiles {
		t.Fatalf("one file more: %v", err)
	}
}
