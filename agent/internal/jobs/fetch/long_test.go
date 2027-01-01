package fetch

import (
	"bytes"
	"fmt"
	"os/exec"
	"strings"
	"testing"
)

// gitSaid runs Git in dir and answers with what it printed.
func gitSaid(t *testing.T, dir, stdin string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-c", "user.name=Test", "-c", "user.email=test@example.com"}, args...)...)
	cmd.Dir, cmd.Stdin = dir, strings.NewReader(stdin)
	var said bytes.Buffer
	cmd.Stderr = &said
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, said.String())
	}
	return strings.TrimSpace(string(out))
}

// A submodule's paths are its folder and what lies in it: the limits hold for the whole. One repository holds the
// commits of both, and no file is checked out.
func TestTheFolderOfASubmoduleCountsToItsPaths(t *testing.T) {
	deep := strings.Repeat(strings.Repeat("d", 250)+"/", 15) // 3,765 bytes
	var many []string
	for i := range 18_000 {
		many = append(many, fmt.Sprintf("f%d", i))
	}
	for _, c := range []struct {
		name, word string
		files      []string
	}{
		{"together too long for the list", tooManyFiles, many},
		{"one path longer than Linux has", badTree, []string{strings.Repeat("e", 200) + "/" + strings.Repeat("f", 200)}},
	} {
		t.Run(c.name, func(t *testing.T) {
			dir := t.TempDir()
			gitSaid(t, dir, "", "init", "-q")
			blob := gitSaid(t, dir, "1", "hash-object", "-w", "--stdin")
			commit := func(entries ...string) string {
				gitSaid(t, dir, "", "read-tree", "--empty")
				gitSaid(t, dir, strings.Join(entries, "\n")+"\n", "update-index", "--index-info")
				return gitSaid(t, dir, "", "commit-tree", "-m", "x", gitSaid(t, dir, "", "write-tree"))
			}
			var files []string
			for _, f := range c.files {
				files = append(files, "100644 "+blob+"\t"+f)
			}
			module := commit(files...)
			gitSaid(t, dir, "", "update-ref", "refs/heads/module", module)
			folder := deep + "web"
			modules := gitSaid(t, dir, section("m", folder, "git@host:module.git"), "hash-object", "-w", "--stdin")
			main := commit("100644 "+modules+"\t.gitmodules", "160000 "+module+"\t"+folder)
			list := Allowed{Repository: "git@host:main.git", Submodules: []string{"git@host:module.git"}}
			err := writeFrom(t, dir+"/.git", main, list, t.TempDir(), mostVersion)
			if err == nil || err.Error() != c.word {
				t.Errorf("got %v, want %s", err, c.word)
			}
		})
	}
}
