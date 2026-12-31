package jobs

// What was typed before a question appeared does not answer it.

import (
	"io"
	"os"
	"strconv"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

// terminal is a pseudo terminal: what is written to the first file is typed at the second.
func terminal(t *testing.T) (keys, tty *os.File) {
	t.Helper()
	keys, err := os.OpenFile("/dev/ptmx", os.O_RDWR|unix.O_NOCTTY, 0)
	if err != nil {
		t.Skip(err)
	}
	t.Cleanup(func() { keys.Close() })
	fd := int(keys.Fd())
	if err := unix.IoctlSetPointerInt(fd, unix.TIOCSPTLCK, 0); err != nil {
		t.Fatal(err)
	}
	n, err := unix.IoctlGetInt(fd, unix.TIOCGPTN)
	if err != nil {
		t.Fatal(err)
	}
	if tty, err = os.OpenFile("/dev/pts/"+strconv.Itoa(n), os.O_RDWR|unix.O_NOCTTY, 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { tty.Close() })
	return keys, tty
}

type onPrompt func()

func (f onPrompt) Write(b []byte) (int, error) { f(); return len(b), nil }

func TestAYesTypedBeforeTheQuestionIsThrownAway(t *testing.T) {
	keys, tty := terminal(t)
	if _, err := keys.WriteString("yes\n"); err != nil {
		t.Fatal(err)
	}
	for waiting := []unix.PollFd{{Fd: int32(tty.Fd()), Events: unix.POLLIN}}; ; {
		if n, _ := unix.Poll(waiting, int(time.Second/time.Millisecond)); n == 1 {
			break
		}
		t.Fatal("nothing was typed")
	}
	if err := confirmed(tty, onPrompt(func() { keys.WriteString("no\n") })); err == nil {
		t.Error("the yes from before the question counted")
	}
}

func TestAYesThroughAPipeCounts(t *testing.T) {
	read, write, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer read.Close()
	write.WriteString("yes\n")
	write.Close()
	if err := confirmed(read, io.Discard); err != nil {
		t.Error(err)
	}
}
