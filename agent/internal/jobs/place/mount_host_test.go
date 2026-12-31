//go:build realhost

package place

// As root on a host of its own: a file system mounted inside a release is not emptied with it, and a record that
// is somebody else's removes nothing.

import (
	"os"
	"slices"
	"testing"

	"golang.org/x/sys/unix"
)

func TestAMountInsideAReleaseIsNeverEmptied(t *testing.T) {
	if os.Getuid() != 0 {
		t.Fatal("this test mounts, so it runs as root")
	}
	t.Run("another file system", func(t *testing.T) {
		mountInside(t, func(at string) error { return unix.Mount("tmpfs", at, "tmpfs", 0, "size=1m") })
	})
	t.Run("a folder of the same file system", func(t *testing.T) {
		from := t.TempDir()
		mountInside(t, func(at string) error { return unix.Mount(from, at, "", unix.MS_BIND, "") })
	})
}

func mountInside(t *testing.T, mount func(at string) error) {
	g := newRig(t)
	old, a := g.place(1)
	want(t, a, Placed, "")
	code := g.root + "/env/releases/" + old + "/code"
	ok(t, os.Chmod(code, 0o700))
	ok(t, os.Mkdir(code+"/data", 0o755))
	ok(t, mount(code+"/data"))
	t.Cleanup(func() { unix.Unmount(code+"/data", unix.MNT_DETACH) })
	ok(t, os.WriteFile(code+"/data/kept", []byte("a client's"), 0o600))
	_, a = g.place(2)
	// The release may have its name of "being removed" by now.
	for _, at := range []string{code, g.root + "/env/releases/" + going + "/code"} {
		if _, err := os.Lstat(at); err == nil {
			t.Cleanup(func() { unix.Unmount(at+"/data", unix.MNT_DETACH) })
			if text, err := os.ReadFile(at + "/data/kept"); err != nil || string(text) != "a client's" {
				t.Errorf("what is mounted inside the release was emptied: %v", err)
			}
			want(t, a, Refused, cannotWrite)
			return
		}
	}
	t.Error("the release with the mount is gone")
}

func TestHostARecordOfTheReleasesInUseThatIsNotRootsRemovesNothing(t *testing.T) {
	if os.Getuid() != 0 {
		t.Fatal("this test changes owners, so it runs as root")
	}
	g := newRig(t)
	old, a := g.place(1)
	want(t, a, Placed, "")
	ok(t, os.Chown(g.root+"/records/inuse.json", 65534, 65534))
	_, a = g.place(2)
	want(t, a, Refused, badState)
	if there := g.there(); !slices.Equal(there, []string{old}) {
		t.Error("there:", there)
	}
}
