package fetch

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

const (
	SystemPrograms     = "/usr/bin:/bin"
	SystemCertificates = "/etc/ssl/certs/ca-certificates.crt"
)

// Missing names what this job needs and the server lacks. The set-up of the job asks too.
func Missing(folders, certificates string) (names []string) {
	for _, name := range []string{"git", "ssh", "ssh-agent"} {
		if find(folders, name) == "" {
			names = append(names, name)
		}
	}
	if info, err := os.Stat(certificates); err != nil || !info.Mode().IsRegular() {
		names = append(names, "certificates")
	}
	return names
}

func find(folders, name string) string {
	for _, folder := range filepath.SplitList(folders) {
		path := filepath.Join(folder, name)
		if info, err := os.Stat(path); err == nil && info.Mode().IsRegular() && info.Mode()&0o111 != 0 {
			return path
		}
	}
	return ""
}

// running are the programs that this process started and has not waited for.
var running struct {
	sync.Mutex
	pids  map[int]bool
	alone bool // nothing but this package starts programs here, so every other child is a stray
}

// protect closes this process to others of its user, because the keys of all repositories lie in its memory while Git
// runs as the same user. And it makes every orphan below it its own child, to end it.
func protect() error {
	if err := errors.Join(unix.Prctl(unix.PR_SET_DUMPABLE, 0, 0, 0, 0), unix.Prctl(unix.PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)); err != nil {
		return err
	}
	running.Lock()
	running.alone = true
	running.Unlock()
	return nil
}

// starter is the one thread that starts programs. It never ends, or the kernel would end them with it (Pdeathsig). It
// takes no new rights, and neither do they: with those of its group ssh-agent would outlive this process.
var starter = sync.OnceValues(func() (chan<- func(), error) {
	work, ready := make(chan func()), make(chan error)
	go func() {
		runtime.LockOSThread()
		ready <- unix.Prctl(unix.PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
		for f := range work {
			f()
		}
	}()
	return work, <-ready
})

func start(cmd *exec.Cmd) error {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true, Pdeathsig: syscall.SIGKILL}
	work, err := starter()
	if err != nil {
		return err
	}
	done := make(chan error)
	work <- func() {
		running.Lock()
		defer running.Unlock()
		err := cmd.Start()
		if err == nil {
			if running.pids == nil {
				running.pids = map[int]bool{}
			}
			running.pids[cmd.Process.Pid] = true
		}
		done <- err
	}
	return <-done
}

// end ends a program with its group, then whatever left the group and lost its parent. Somebody else waits for the
// program itself.
func end(cmd *exec.Cmd) {
	unix.Kill(-cmd.Process.Pid, unix.SIGKILL)
	running.Lock()
	defer running.Unlock()
	for running.alone && anyChild() {
		found := strays()
		if len(found) == 0 {
			return
		}
		for _, pid := range found {
			unix.Kill(pid, unix.SIGKILL)
			unix.Wait4(pid, nil, 0, nil)
		}
	}
}

func waited(cmd *exec.Cmd) {
	running.Lock()
	delete(running.pids, cmd.Process.Pid)
	running.Unlock()
}

// anyChild: without one there is no stray, and the look through all processes of the server is saved, which would
// follow every call of Git.
func anyChild() bool {
	err := unix.Waitid(unix.P_ALL, 0, nil, unix.WEXITED|unix.WNOHANG|unix.WNOWAIT, nil)
	return !errors.Is(err, unix.ECHILD)
}

// strays are the children of this process that it did not start: Git itself never leaves any.
func strays() (pids []int) {
	stats, _ := filepath.Glob("/proc/[0-9]*/stat")
	for _, name := range stats {
		b, err := os.ReadFile(name)
		if err != nil {
			continue
		}
		pid, _ := strconv.Atoi(filepath.Base(filepath.Dir(name)))
		fields := strings.Fields(string(b[bytes.LastIndexByte(b, ')')+1:]))
		if len(fields) > 1 && fields[1] == strconv.Itoa(os.Getpid()) && !running.pids[pid] {
			pids = append(pids, pid)
		}
	}
	return pids
}

// follow starts a program, hands its output to read, and waits for its end, for the end of ctx, or until over says why
// it may not go on. Nothing that it started is left.
func follow(ctx context.Context, cmd *exec.Cmd, over func() error, read func(io.Reader) error) error {
	out, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	cmd.WaitDelay = 5 * time.Second
	if err := start(cmd); err != nil {
		return err
	}
	type result struct{ read, wait error }
	done := make(chan result, 1)
	go func() {
		var r result
		if r.read = read(out); r.read != nil {
			unix.Kill(-cmd.Process.Pid, unix.SIGKILL)
		}
		io.Copy(io.Discard, out)
		r.wait = cmd.Wait()
		done <- r
	}()
	defer waited(cmd)
	// shortcut: the size is looked at five times a second, so a fast host passes the limit by what it sends in that
	// time; a quota on the store if that ever matters.
	tick := time.NewTicker(200 * time.Millisecond)
	defer tick.Stop()
	for {
		select {
		case r := <-done:
			end(cmd)
			if r.read != nil {
				return r.read
			}
			if err := over(); err != nil { // it can have been quicker than the ticks
				return err
			}
			return r.wait
		case <-ctx.Done():
			end(cmd)
			<-done
			return context.Cause(ctx)
		case <-tick.C:
			if err := over(); err != nil {
				end(cmd)
				<-done
				return err
			}
		}
	}
}
