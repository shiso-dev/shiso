package jobs

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func TestAReaderComesAndGoes(t *testing.T) {
	const nobody = aclNobody
	private := []aclEntry{{aclOwner, 6, nobody}, {aclGroup, 0, nobody}, {aclOther, 0, nobody}}
	others := []aclEntry{{aclOwner, 7, nobody}, {aclUser, 5, 7}, {aclUser, 7, 900}, {aclGroup, 5, nobody}, {aclNamedGroup, 5, 33}, {aclMask, 5, nobody}, {aclOther, 0, nobody}}
	for name, before := range map[string][]aclEntry{"a private file": private, "a folder with a list of its own": others} {
		shared, err := withReader(before, 41, 4)
		if err != nil {
			t.Fatal(name, err)
		}
		if again, err := withReader(shared, 41, 4); err != nil || !slices.Equal(again, shared) {
			t.Errorf("%s, twice: %v %v", name, again, err)
		}
		// Everybody else has what he had: the entries are the same, and no mask is wider than before.
		if left, changed := withoutReader(shared, 41); !changed || !slices.Equal(left, before) {
			t.Errorf("%s: %v became %v", name, before, left)
		}
	}
	want := []aclEntry{{aclOwner, 6, nobody}, {aclUser, 4, 41}, {aclGroup, 0, nobody}, {aclMask, 4, nobody}, {aclOther, 0, nobody}}
	if got, _ := withReader(private, 41, 4); !slices.Equal(got, want) {
		t.Errorf("%v", got)
	}
	// chmod changes the mask and not the entry of the group. What it took away stays away.
	open := []aclEntry{{aclOwner, 6, nobody}, {aclGroup, 4, nobody}, {aclOther, 0, nobody}}
	taken, _ := withReader(open, 41, 4)
	taken[3].Perm = 0
	if left, _ := withoutReader(taken, 41); !slices.Equal(left, private) {
		t.Errorf("chmod 0600 was undone: %v", left)
	}
	if again, err := withReader(taken, 41, 4); err != nil || !slices.Equal(again, want) {
		t.Errorf("a second time after chmod 0600: %v %v", again, err)
	}
	closed := slices.Clone(others)
	closed[5].Perm = 1
	if got, err := withReader(closed, 41, 4); err == nil {
		t.Errorf("somebody else's mask was opened: %v", got)
	}
	if _, changed := withoutReader(others, 41); changed {
		t.Error("nothing of ours was in it")
	}
}

func TestShareLeavesOut(t *testing.T) {
	folder, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	code, conf := folder+"/real/code", folder+"/real/code/odoo.conf"
	os.MkdirAll(code, 0o755)
	os.WriteFile(conf, nil, 0o600)
	os.Symlink(folder+"/real", folder+"/link")
	if err := share(folder+"/link/code", 41, []string{conf}, stored); err == nil || !strings.Contains(err.Error(), "goes through a link") {
		t.Errorf("a folder above is a link: %v", err)
	}
	// A closed file gets no entry, on a disk without access lists too.
	if err := share(code, 41, []string{conf}, stored); err != nil {
		t.Error(err)
	}
	if info, _ := os.Stat(conf); info.Mode().Perm() != 0o600 { // an entry shows as a right of the group
		t.Errorf("the closed file is open: %v", info.Mode())
	}
}
