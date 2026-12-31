package jobs

import (
	"context"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"syscall"

	"golang.org/x/sys/unix"
)

// freeDisk is what is free, in MB, on the disk on which the PostgreSQL of the list keeps its data. Odoo's user cannot
// ask that: PostgreSQL shows its folder to administrators only. So root asks the kernel who answers behind the socket,
// and measures the folder that process works in. ok is false for another server, and when nobody can say.
// shortcut: a database in a tablespace on another disk is not seen; ask PostgreSQL for its tablespaces when one does.
func (s server) freeDisk(ctx context.Context, l List) (mb int64, ok bool) {
	if !filepath.IsAbs(l.Socket) {
		return 0, false
	}
	postgres, err := s.postgresUser(ctx)
	if err != nil {
		return 0, false
	}
	mb, err = within(readLimit, func() (int64, error) {
		conn, err := net.DialTimeout("unix", s.at(fmt.Sprintf("%s/.s.PGSQL.%d", l.Socket, l.Port)), readLimit)
		if err != nil {
			return 0, err
		}
		defer conn.Close()
		peer, err := peerOf(conn.(*net.UnixConn))
		if err != nil || strconv.Itoa(int(peer.Uid)) != postgres.uid || peer.Uid == 0 && s.uid == 0 {
			return 0, fmt.Errorf("another than PostgreSQL's user answers: %v", err)
		}
		folder := s.at("/proc/" + strconv.Itoa(int(peer.Pid)) + "/cwd")
		if _, err := os.Stat(folder + "/PG_VERSION"); err != nil {
			return 0, err
		}
		var disk unix.Statfs_t
		if err := unix.Statfs(folder, &disk); err != nil {
			return 0, err
		}
		return int64(disk.Bavail) * int64(disk.Bsize) >> 20, nil
	})
	return mb, err == nil
}

// peerOf is what the kernel says about whoever listens on the other side.
func peerOf(conn *net.UnixConn) (*syscall.Ucred, error) {
	raw, err := conn.SyscallConn()
	if err != nil {
		return nil, err
	}
	var peer *syscall.Ucred
	var failed error
	if err := raw.Control(func(fd uintptr) {
		peer, failed = syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
	}); err != nil {
		return nil, err
	}
	return peer, failed
}
