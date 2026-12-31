package fetch

// Folders that hold no file are folders all the same: Git walks every one of them.

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"strings"
	"testing"
)

func TestFoldersWithoutAFileCountToTheLimitOfAList(t *testing.T) {
	folder := t.TempDir()
	git1 := func(input string, args ...string) string {
		cmd := exec.Command("git", append([]string{"--git-dir=" + folder, "-c", "user.name=Test", "-c", "user.email=test@example.com"}, args...)...)
		cmd.Stdin, cmd.Env = strings.NewReader(input), append(os.Environ(), "HOME="+folder, "GIT_CONFIG_NOSYSTEM=1")
		out, err := cmd.Output()
		ok(t, err)
		return strings.TrimSpace(string(out))
	}
	git1("", "init", "-q", "--bare")
	tree := git1("", "mktree")
	for range 2 { // ten folders in ten folders, and no file
		var entries strings.Builder
		for i := range 10 {
			entries.WriteString("040000 tree " + tree + "\t" + string(rune('a'+i)) + "\n")
		}
		tree = git1(entries.String(), "mktree")
	}
	commit := git1("", "commit-tree", "-m", "x", tree)
	g := &git{copy: folder, work: folder, programs: SystemPrograms, over: func() error { return nil }}

	_, err := g.list(context.Background(), commit, &room{left: mostVersion, listed: maxListed - 50*entryBytes})
	var failed *Failure
	if !errors.As(err, &failed) || failed.Word != tooManyFiles {
		t.Error("110 folders in room for 50:", err)
	}
	r := &room{left: mostVersion}
	entries, err := g.list(context.Background(), commit, r)
	ok(t, err)
	if len(entries) != 0 || r.left != mostVersion || r.listed < 110*entryBytes {
		t.Errorf("%d entries, %d listed, %d bytes of the disk", len(entries), r.listed, mostVersion-r.left)
	}
}
