package backup

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

const (
	first  = "20261221T101634Z-aaaaaaaa"
	second = "20261222T101634Z-bbbbbbbb"
)

// foldersOf is a job with these entries in its backup folder, each with a file in it.
func foldersOf(t *testing.T, names ...string) *Job {
	j := &Job{Folder: t.TempDir(), Request: t.TempDir()}
	for _, name := range names {
		if err := os.Mkdir(filepath.Join(j.Folder, name), 0o700); err != nil {
			t.Fatal(err)
		}
		write(t, filepath.Join(j.Folder, name, "db.dump"), "x")
	}
	return j
}

func left(t *testing.T, j *Job) (names []string) {
	list, err := os.ReadDir(j.Folder)
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range list {
		names = append(names, e.Name())
	}
	return names
}

func TestARunRemovesTheBackupItIsToldTo(t *testing.T) {
	j := foldersOf(t, first, second)
	write(t, filepath.Join(j.Request, "remove-"+first), "")
	var at []string
	j.hook = func(point string, _ int) { at = append(at, point+" "+strings.Join(left(t, j), " ")) }
	if err := j.clear(); err != nil {
		t.Fatal(err)
	}
	if got := left(t, j); !slices.Equal(got, []string{second}) || j.removed != 1 {
		t.Errorf("left %v, counted %d", got, j.removed)
	}
	// Its name goes first: a kill in the middle leaves nothing that looks like a whole backup.
	if len(at) != 1 || !strings.HasPrefix(at[0], "removing .partial-") || strings.Contains(at[0], first) {
		t.Errorf("%v", at)
	}
	if len(j.old) != 1 || !j.waiting {
		t.Errorf("the other one: %v %v", j.old, j.waiting)
	}
}

// With the only one gone nothing waits any more, so a disk without room for two is no obstacle.
func TestAfterTheRemovalNothingWaits(t *testing.T) {
	j := foldersOf(t, first)
	write(t, filepath.Join(j.Request, "remove-"+first), "")
	if err := j.clear(); err != nil || j.waiting || len(j.old) != 0 {
		t.Errorf("%v %v %v", err, j.waiting, j.old)
	}
}

func TestAnOrderThatFitsNoBackupRemovesNothing(t *testing.T) {
	other := filepath.Join(t.TempDir(), "keep")
	write(t, other, "x")
	for _, order := range []string{"remove-", "remove-..", "remove-" + second, "remove-keep", "remove-" + first + ".not-complete", "remove-" + SendingMark + first, first} {
		j := foldersOf(t, first, "keep")
		if err := os.Symlink(filepath.Dir(other), filepath.Join(j.Folder, "20261220T101634Z-cccccccc.not-complete")); err != nil {
			t.Fatal(err)
		}
		write(t, filepath.Join(j.Request, order), "")
		if err := j.clear(); err != nil {
			t.Fatal(err)
		}
		if got := left(t, j); len(got) != 3 || j.removed != 0 {
			t.Errorf("%s: left %v, counted %d", order, got, j.removed)
		}
	}
	if _, err := os.Stat(other); err != nil {
		t.Error(err)
	}
}

func TestABackupThatIsBeingSentIsNotRemoved(t *testing.T) {
	j := foldersOf(t, first)
	write(t, filepath.Join(j.Request, SendingMark+first), "")
	write(t, filepath.Join(j.Request, "remove-"+first), "")
	if err := j.clear(); err != nil || j.removed != 0 || !slices.Equal(left(t, j), []string{first}) {
		t.Errorf("%v %d %v", err, j.removed, left(t, j))
	}
	if got := j.unsent(); got != "" {
		t.Errorf("named %q, which is being sent", got)
	}
}

func TestTheOneThatWaitsIsNamed(t *testing.T) {
	j := foldersOf(t, first, second, "20261220T101634Z-cccccccc.not-complete")
	if err := j.clear(); err != nil {
		t.Fatal(err)
	}
	if got := j.unsent(); got != first {
		t.Errorf("%q", got)
	}
	write(t, filepath.Join(j.Request, SendingMark+first), "") // since then
	if got := j.unsent(); got != second {
		t.Errorf("%q", got)
	}
}

// The job runs as the client's own user, so every text of every line is checked.
func TestEveryTextOfALineIsChecked(t *testing.T) {
	sum := strings.Repeat("0", 64)
	for line, ok := range map[string]bool{
		`{"v":1,"event":"progress","phase":"copy","files":1}`:                                            true,
		`{"v":1,"event":"progress","backup":"free text"}`:                                                false,
		`{"v":1,"event":"progress","backup":"` + first + `"}`:                                            false,
		`{"v":1,"event":"progress","manifest_sha256":"free text"}`:                                       false,
		`{"v":1,"event":"progress","manifest_sha256":"` + sum + `"}`:                                     false,
		`{"v":1,"event":"progress","invocation_id":"free text"}`:                                         false,
		`{"v":1,"event":"progress","files":-1}`:                                                          false,
		`{"v":1,"event":"progress","bytes":-1}`:                                                          false,
		`{"v":1,"event":"progress","bytes":9007199254740991}`:                                            true, // what the agent can still send
		`{"v":1,"event":"progress","bytes":9007199254740992}`:                                            false,
		`{"v":1,"event":"progress","files":9007199254740992}`:                                            false,
		`{"v":1,"event":"progress","complete":true}`:                                                     false,
		`{"v":1,"event":"failed","error":"storage_full"}`:                                                true,
		`{"v":1,"event":"failed","error":"storage_full","backup":"` + first + `"}`:                       false,
		`{"v":1,"event":"failed","error":"storage_full","manifest_sha256":"free text"}`:                  false,
		`{"v":1,"event":"failed","error":"unsent_backup_waiting"}`:                                       true,
		`{"v":1,"event":"failed","error":"unsent_backup_waiting","backup":"` + first + `"}`:              true,
		`{"v":1,"event":"failed","error":"unsent_backup_waiting","backup":"../` + first + `"}`:           false,
		`{"v":1,"event":"failed","error":"unsent_backup_waiting","backup":"` + first + `.not-complete"}`: false,
	} {
		if _, got := ParseLine(line); got != ok {
			t.Errorf("%s: %v", line, got)
		}
	}
}
