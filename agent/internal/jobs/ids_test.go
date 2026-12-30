package jobs

import (
	"errors"
	"os"
	"os/user"
	"strconv"
	"testing"
)

// A user or group number that does not fit 32 bits is an error, never cut: 4294967296 is not root's 0.
func TestANumberOfAUserOrGroupIsNeverCut(t *testing.T) {
	s := server{root: t.TempDir(), uid: os.Getuid(), gid: os.Getgid()}
	for text, want := range map[string]error{
		"4294967296": strconv.ErrRange,
		"-1":         strconv.ErrSyntax,
		"":           strconv.ErrSyntax,
		"root":       strconv.ErrSyntax,
	} {
		for what, err := range map[string]error{
			"reaches, user":    reaches(&user.User{Uid: text, Gid: "0", Username: "root"}, s.root),
			"reaches, group":   reaches(&user.User{Uid: "0", Gid: text, Username: "root"}, s.root),
			"ownFolder, user":  s.ownFolder("/f", text, strconv.Itoa(s.gid), 0o700),
			"ownFolder, group": s.ownFolder("/f", strconv.Itoa(s.uid), text, 0o700),
		} {
			if !errors.Is(err, want) {
				t.Errorf("%s %q: %v, want %v", what, text, err, want)
			}
		}
	}
	if err := s.ownFolder("/f", strconv.Itoa(s.uid), strconv.Itoa(s.gid), 0o700); err != nil {
		t.Errorf("a good number: %v", err)
	}
}
