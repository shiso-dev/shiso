package copydb

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"time"
)

// Loopback in place of a socket folder: for a process that may not use socket files.
const Loopback = "127.0.0.1"

// ServerDir is ClientDir for a cluster of our own: only the versions whose server is installed count. Its packages put it
// beside the client programs of the same version.
func ServerDir(major int) (string, error) {
	var dirs []string
	for _, p := range ClientDirs {
		files, _ := filepath.Glob(p + "/postgres")
		for _, f := range files {
			dirs = append(dirs, filepath.Dir(f))
		}
	}
	dir, err := ClientDir(dirs, major)
	if err != nil {
		return "", &Error{Code: "postgres_missing", Major: major, Detail: "the programs of a PostgreSQL server are not on this server"}
	}
	return dir, nil
}

// Cluster is a PostgreSQL of our own: made for one use, with the programs of this server, and deleted after it.
type Cluster struct {
	Superuser Conn
	server    *exec.Cmd
	log       Tail
	folder    string
}

// StartCluster makes an empty cluster in the new folder data, and answers when it takes connections. host is the
// folder of its one socket, or Loopback. Whoever reaches it is its superuser without a password: a socket folder has to
// be closed to others, and Loopback is for a process with a network of its own.
func StartCluster(ctx context.Context, bin, data, host string) (*Cluster, error) {
	if err := tool(ctx, bin, nil, "initdb", "-D", data, "-U", "postgres", "--auth=trust", "--encoding=UTF8", "--locale=C", "--no-sync"); err != nil {
		return nil, err
	}
	sockets, addresses := host, ""
	if host == Loopback {
		sockets, addresses = "", host
	}
	c := &Cluster{Superuser: Conn{Host: host, Port: 5432, Role: "postgres", Name: "postgres"}, folder: data}
	c.server = exec.CommandContext(ctx, filepath.Join(bin, "postgres"), "-D", data, "-p", "5432", "-c", "unix_socket_directories="+sockets,
		"-c", "listen_addresses="+addresses, "-c", "fsync=off", "-c", "jit=off", "-c", "dynamic_shared_memory_type=mmap", "-c", "autovacuum=off")
	c.server.Env, c.server.Stderr = []string{"LC_ALL=C", "PATH=/usr/bin:/bin"}, &c.log
	if err := Start(c.server); err != nil {
		return nil, toolFailed("postgres", err, nil)
	}
	s, err := c.Superuser.Open(ctx, bin, checkApp)
	for deadline := time.Now().Add(time.Minute); err != nil; s, err = c.Superuser.Open(ctx, bin, checkApp) {
		if ctx.Err() != nil || time.Now().After(deadline) {
			c.Stop() // first, so that nobody writes the log any more
			return nil, toolFailed("postgres", err, c.log.b)
		}
		time.Sleep(100 * time.Millisecond)
	}
	s.Close()
	return c, nil
}

// Stop ends the server with all its processes and deletes what it stored.
func (c *Cluster) Stop() error {
	c.server.Process.Signal(os.Interrupt) // fast shutdown: it takes its own processes with it
	c.server.Wait()
	return os.RemoveAll(c.folder)
}

// tool runs one of PostgreSQL's programs to its end.
func tool(ctx context.Context, bin string, stdin *os.File, name string, args ...string) error {
	var stderr Tail
	cmd := exec.CommandContext(ctx, filepath.Join(bin, name), args...)
	if stdin != nil {
		cmd.Stdin = stdin
	}
	cmd.Env, cmd.Stderr = []string{"LC_ALL=C", "PATH=/usr/bin:/bin"}, &stderr
	if err := run(cmd); err != nil {
		return toolFailed(name, err, stderr.b)
	}
	return nil
}

func toolFailed(what string, err error, out []byte) error {
	return &Error{Code: "restore_failed", Detail: fmt.Sprintf("%s: %v: %s", what, err, out)}
}
