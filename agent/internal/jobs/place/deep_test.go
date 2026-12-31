package place

import (
	"encoding/binary"
	"os"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

// opens counts how often a folder that is watched was opened since the last call.
func opens(t *testing.T, watch int) (n int) {
	t.Helper()
	buf := make([]byte, 1<<20)
	for {
		read, err := unix.Read(watch, buf)
		if err == unix.EAGAIN {
			return n
		}
		ok(t, err)
		for at := 0; at < read; {
			mask, name := binary.NativeEndian.Uint32(buf[at+4:]), binary.NativeEndian.Uint32(buf[at+12:])
			if mask&unix.IN_Q_OVERFLOW != 0 {
				t.Fatal("too many events to count")
			}
			if mask&unix.IN_OPEN != 0 && name == 0 { // the folder itself, not what lies in it
				n++
			}
			at += unix.SizeofInotifyEvent + int(name)
		}
	}
}

// Writing a tree costs what it holds, not what it holds times its depth: nothing is reached from the top again. The top
// folder of a chain of 1,000 is opened once for each pass over the tree, not once for each folder below it.
func TestADeepTreeIsNotWalkedFromTheTopAgain(t *testing.T) {
	g := newRig(t)
	const depth = 1000
	files := map[string]string{}
	for i := 100; i <= depth; i += 100 {
		files["d"+strings.Repeat("/d", i-1)+"/f"] = "1"
	}
	number := g.fetched(commit, files)
	watch, err := unix.InotifyInit1(unix.IN_NONBLOCK)
	ok(t, err)
	defer unix.Close(watch)
	watched := false
	g.job.step = func(at string) {
		if !watched && strings.HasPrefix(at, "copy d/") {
			watched = true
			// The close of each open lies between two of them, so the kernel does not count them as one.
			_, err := unix.InotifyAddWatch(watch, g.root+"/env/releases/"+placing+"/code/d", unix.IN_OPEN|unix.IN_CLOSE)
			ok(t, err)
		}
	}
	want(t, g.ask(request(commit, commit, number)), Placed, "")
	if n := opens(t, watch); !watched || n > 10 {
		t.Errorf("the top folder was opened %d times", n)
	}
	code := g.root + "/env/releases/" + commit + "/code/d"
	info, err := os.Stat(code)
	ok(t, err)
	if info.Mode().Perm() != folderMode {
		t.Errorf("mode %v", info.Mode())
	}
}
