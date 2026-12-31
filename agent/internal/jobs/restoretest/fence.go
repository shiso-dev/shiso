package restoretest

import (
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"unsafe"

	"golang.org/x/sys/unix"
)

// waysOut names what is open although the unit says that it is closed. The unit is not trusted: systemd starts a job
// also when the server cannot give it a network of its own, and leaves out every line that it is too old to know.
func waysOut(port int, closed []string) (open []string) {
	found := func(format string, a ...any) { open = append(open, fmt.Sprintf(format, a...)) }

	// Before anything is sent: an address that is reserved for examples. Without a way there the kernel says so at once.
	for _, a := range []string{"192.0.2.1:9", "[2001:db8::1]:9"} {
		if c, err := net.Dial("udp", a); err == nil {
			c.Close()
			found("the network: there is a way to %s", a)
		}
	}
	devices, err := os.ReadFile("/proc/net/dev")
	if err != nil {
		found("the network: its devices cannot be read")
	}
	for _, line := range strings.Split(string(devices), "\n") {
		if name, _, ok := strings.Cut(line, ":"); ok && strings.TrimSpace(name) != "lo" {
			found("the network: the device %s is there", strings.TrimSpace(name))
		}
	}
	if c, err := net.Dial("tcp", fmt.Sprintf("127.0.0.1:%d", port)); err == nil {
		c.Close()
		found("the network: a PostgreSQL answers on port %d", port)
	}

	// Files that are sockets are no part of the network.
	if fd, err := unix.Socket(unix.AF_UNIX, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0); err == nil {
		unix.Close(fd)
		found("unix sockets: they can be made")
	}
	if pair, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_DGRAM|unix.SOCK_CLOEXEC, 0); err == nil {
		unix.Close(pair[0])
		unix.Close(pair[1])
		found("unix sockets: pairs of them can be made") // and one of a pair can be connected to something else
	}
	var params [120]byte // struct io_uring_params
	if fd, _, e := unix.Syscall(unix.SYS_IO_URING_SETUP, 1, uintptr(unsafe.Pointer(&params[0])), 0); e == 0 {
		unix.Close(int(fd))
		found("unix sockets: they can be made through io_uring")
	}
	if _, err := unix.KeyctlGetKeyringID(unix.KEY_SPEC_PROCESS_KEYRING, false); !errors.Is(err, unix.EPERM) && !errors.Is(err, unix.ENOSYS) {
		found("keys: those of the kernel can be used")
	}

	for _, p := range closed {
		if f, err := os.Open(p); err == nil {
			f.Close()
			found("files: %s can be opened", p)
		}
	}
	// Every server with this job has them, and no unit of a test binds them.
	if _, err := os.Stat("/etc/systemd"); !errors.Is(err, os.ErrNotExist) {
		found("files: those of the whole server are there")
	}
	if _, err := os.Stat("/proc/1"); !errors.Is(err, os.ErrNotExist) {
		found("processes: those of the server are there")
	}
	if os.Getuid() == 0 {
		found("rights: this job runs as root")
	}
	return open
}

// Source is what is mounted where path lies: its place in its own filesystem. systemd follows links when it binds a
// folder, and a user of the server may have put one in its place since the administrator said yes.
func Source(path string) (string, error) { return SourceIn("/proc/self/mountinfo", path) }

// SourceIn is Source by the table of mounts in this file.
func SourceIn(table, path string) (string, error) {
	mounts, err := Mounts(table)
	if err != nil {
		return "", err
	}
	return source(mounts, path)
}

// Mount is a line of the server's table of mounts: at At lies what the filesystem Disk has at Root.
type Mount struct{ Disk, Root, At string }

func Mounts(table string) ([]Mount, error) {
	text, err := os.ReadFile(table)
	return mountsIn(string(text)), err
}

func mountsIn(text string) (all []Mount) {
	for line := range strings.Lines(text) {
		if f := strings.Fields(line); len(f) >= 5 { // number, parent, device, root in the filesystem, mount point, ...
			all = append(all, Mount{f[2], f[3], strings.TrimSuffix(f[4], "/")})
		}
	}
	return all
}

// Place is path in the way that is the same for every name a mount gives it: its disk, and where it lies there.
func (m Mount) Place(path string) string {
	return strings.TrimSuffix(filepath.Join("/", m.Disk, m.Root, strings.TrimPrefix(path, m.At)), "/")
}

// On is the mount on which path lies.
func On(mounts []Mount, path string) (on Mount) {
	for _, m := range mounts {
		if (path == m.At || strings.HasPrefix(path, m.At+"/")) && len(m.At) >= len(on.At) { // the last one covers the others
			on = m
		}
	}
	return on
}

func source(mounts []Mount, path string) (string, error) {
	m := On(mounts, path)
	if m.Root == "" {
		return "", fmt.Errorf("%s is on no disk", path)
	}
	return filepath.Join(m.Root, strings.TrimPrefix(path, m.At)), nil
}
