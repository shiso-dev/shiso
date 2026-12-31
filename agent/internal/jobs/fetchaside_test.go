package jobs

import (
	"context"
	"io"
	"os"
	"strconv"
	"strings"
	"testing"
)

// A move to another SHISO removes each job by its own command, so the fetch job has one too.
func TestAFetchJobCanBeRemovedByItsName(t *testing.T) {
	t.Setenv("PATH", os.Getenv("PATH")) // Command sets it
	err := Command(context.Background(), []string{"remove", "fetch", "--name", "e41"}, strings.NewReader(""), io.Discard)
	if err == nil || err.Error() == usage { // it gets as far as asking who runs it
		t.Errorf("%v", err)
	}
	for _, args := range [][]string{{"remove", "fetch", "--name", "acme"}, {"remove", "fetch", "--name", "e41x"}, {"allow", "fetch", "--name", "e41"}} {
		if err := Command(context.Background(), args, strings.NewReader(""), io.Discard); err == nil || err.Error() != usage {
			t.Errorf("%v: %v", args, err)
		}
	}
}

// A fetch job whose user cannot be deleted keeps its unit, so that the command can be run again.
func TestARemovalOfAFetchJobThatStopsCanBeRunAgain(t *testing.T) {
	w := allowedWorld(t)
	w.fails = "userdel"
	if err := w.s.removeFetch(context.Background(), 41); err == nil {
		t.Fatal("no error")
	}
	if _, err := os.Lstat(w.s.at(fetchFile41)); err != nil {
		t.Error("the unit is gone:", err)
	}
	if _, err := os.Lstat(w.s.at(fetchStore41)); !os.IsNotExist(err) {
		t.Error("the code stays")
	}
}

// The fetch job's user has its own group and no other: also not one that only its unit gives.
func TestAFetchUserWithAnotherGroupIsRefused(t *testing.T) {
	w := allowedWorld(t)
	other := strconv.Itoa(os.Getgid() + 1)
	w.write("/etc/systemd/system/"+fetchUnit41, strings.Replace(w.read(fetchFile41), "[Service]", "[Service]\nSupplementaryGroups="+other, 1))
	w.units[fetchUnit41] = map[string]string{"Id": fetchUnit41, "User": fetchUser41, "SupplementaryGroups": other}
	w.refuses("a group of the unit", "group", argsOf())
}

// Removing it by its name asks first, as every command that writes.
func TestARemovalOfAFetchJobAsksFirst(t *testing.T) {
	w := allowedWorld(t)
	before := w.tree()
	if err := w.s.removeFetchAlone(context.Background(), 41, strings.NewReader("no\n"), io.Discard); err == nil || w.tree() != before {
		t.Errorf("a no changed something: %v", err)
	}
	if err := w.s.removeFetchAlone(context.Background(), 41, strings.NewReader("yes\n"), io.Discard); err != nil {
		t.Fatal(err)
	}
	if w.read(fetchFile41) != "" {
		t.Error("the unit stays")
	}
}
