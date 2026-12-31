package jobs

import (
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"syscall"
	"testing"
)

// Two environments copy to one folder. The kernel decides what their users may do, so this needs real users: it runs
// as root and is skipped else.
func TestTheSecondEnvironmentWorksAndCannotReadTheFirstOnes(t *testing.T) {
	if os.Getuid() != 0 {
		t.Skip("needs root, to run as two users")
	}
	base, err := os.MkdirTemp("/srv", "copies-apart") // every parent is root's and open to pass
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(base) })
	if err := os.Chmod(base, 0o750); err != nil { // closed to other users, as a disk of backups is
		t.Fatal(err)
	}
	s := server{}
	as := func(uid int, script string) error {
		cmd := exec.Command("sh", "-c", script)
		cmd.SysProcAttr = &syscall.SysProcAttr{Credential: &syscall.Credential{Uid: uint32(uid), Gid: uint32(uid)}}
		return cmd.Run()
	}
	for environment, uid := range map[string]int{"7": 2007, "8": 2008} {
		who := strconv.Itoa(uid)
		if err := s.ownCopies(base, environment, who, who); err != nil {
			t.Fatal(err)
		}
		own := filepath.Join(base, "e"+environment)
		if err := as(uid, "mkdir "+own+"/store && echo sealed > "+own+"/store/a && cat "+own+"/store/a"); err != nil {
			t.Fatal("environment", environment, "cannot work in its folder:", err)
		}
	}
	for _, script := range []string{"cat " + base + "/e7/store/a", "ls " + base + "/e7", "echo x > " + base + "/e7/b", "rm -r " + base + "/e7", "mkdir " + base + "/e9"} {
		if as(2008, script) == nil {
			t.Error("the second environment may:", script)
		}
	}
}
