package helper

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"time"
)

// Cred is the identity of the process on the other end of a connection.
type Cred struct{ UID, GID, PID uint32 }

// PeerFunc tells who is on the other end of a connection. PeerCred (SO_PEERCRED) is the real one;
// unit tests fake it because a net.Pipe has no kernel credentials.
type PeerFunc func(net.Conn) (Cred, error)

// Server answers helper requests. Build it with NewServer.
type Server struct {
	Version  string
	AgentUID uint32   // the only caller served
	Peer     PeerFunc // default: PeerCred
	Log      *slog.Logger

	ReadTimeout time.Duration // to receive the request
	WorkTimeout time.Duration // from the request to the end of the work; the reply then has replyTimeout
	MaxConns    int

	files      fileReader
	dirs       dirLister
	dockerSock string
	systemctl  string
	libDir     string // /lib, a link to /usr/lib on a merged system
	service    serviceCtl
	logs       logCtl
	slots      chan struct{}
}

func NewServer(cfg Config, version string, agentUID uint32, log *slog.Logger) *Server {
	allow := expandPatterns(cfg.AllowPaths)
	s := &Server{
		Version: version, AgentUID: agentUID, Peer: PeerCred, Log: log,
		ReadTimeout: 5 * time.Second, WorkTimeout: 20 * time.Second, MaxConns: 16,
		files:      fileReader{patterns: allow},
		dirs:       dirLister{patterns: dirPatterns(append(append([]string(nil), allow...), expandPatterns(cfg.AllowLogPaths)...))},
		dockerSock: cfg.DockerSocket,
		systemctl:  findSystemctl(),
		libDir:     "/lib",
	}
	s.service = serviceCtl{allowUnits: cfg.AllowUnits, allowContainers: cfg.AllowContainers, systemctl: s.systemctl, dockerSock: cfg.DockerSocket, closed: ClosedDir}
	s.logs = logCtl{allowUnits: cfg.AllowLogUnits, allowContainers: cfg.AllowLogContainers, files: fileReader{patterns: expandPatterns(cfg.AllowLogPaths)}, journalctl: findJournalctl(), dockerSock: cfg.DockerSocket}
	return s
}

// Serve accepts connections until ctx ends or the listener fails. Each connection is one request.
func (s *Server) Serve(ctx context.Context, ln net.Listener) error {
	s.slots = make(chan struct{}, s.MaxConns)
	go func() { <-ctx.Done(); ln.Close() }()
	for {
		conn, err := ln.Accept()
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			return err
		}
		select {
		case s.slots <- struct{}{}:
			go func() {
				defer func() { <-s.slots }()
				s.handle(ctx, conn)
			}()
		default: // every slot is busy: do not queue unbounded work behind a slow client
			conn.SetWriteDeadline(time.Now().Add(time.Second))
			reply(conn, fail(CodeBusy, "too many connections"))
			conn.Close()
		}
	}
}

// replyTimeout is how long the answer to a finished request may take to write.
const replyTimeout = 5 * time.Second

func reply(conn net.Conn, r Response) { json.NewEncoder(conn).Encode(r) }

func (s *Server) handle(ctx context.Context, conn net.Conn) {
	defer conn.Close()
	start := time.Now()
	// Who is calling comes first, before one byte of the request is read.
	cred, err := s.Peer(conn)
	if err != nil || cred.UID != s.AgentUID {
		conn.SetWriteDeadline(time.Now().Add(time.Second))
		reply(conn, fail(CodeForbiddenPeer, "caller is not the agent user"))
		s.Log.Warn("refused peer", "uid", cred.UID, "pid", cred.PID, "peer_error", err)
		return
	}
	conn.SetDeadline(start.Add(s.ReadTimeout))
	req, rerr := readRequest(conn)
	if rerr != nil {
		conn.SetWriteDeadline(time.Now().Add(time.Second)) // the read deadline may be what failed
		reply(conn, fail(CodeBadRequest, rerr.Error()))
		s.Log.Warn("bad request", "uid", cred.UID, "reason", rerr.Error())
		return
	}
	conn.SetDeadline(start.Add(s.WorkTimeout))
	wctx, cancel := context.WithDeadline(ctx, start.Add(s.WorkTimeout))
	defer cancel()
	resp := s.dispatch(wctx, req)
	conn.SetWriteDeadline(time.Now().Add(replyTimeout)) // the work may have used up its own limit: the answer still goes out
	reply(conn, resp)
	outcome := "ok"
	if !resp.OK {
		outcome = resp.Error
	}
	s.Log.Info("request", "type", req.Type, "uid", cred.UID, "outcome", outcome, "target", target(req), "ms", time.Since(start).Milliseconds())
}

// target is what the log says about a request: hostile text, so it is only ever logged quoted.
func target(r Request) string {
	if r.Unit != "" && r.Type != TypeFileRead { // for a drop-in, the log names the file
		return r.Unit
	}
	if r.Container != "" {
		return r.Container
	}
	return r.Path
}

var errTooLarge = errors.New("request is larger than the limit")

// readRequest reads one JSON object of at most MaxRequestBytes. Unknown fields are refused.
func readRequest(conn net.Conn) (Request, error) {
	lr := &io.LimitedReader{R: conn, N: MaxRequestBytes + 1}
	dec := json.NewDecoder(lr)
	dec.DisallowUnknownFields()
	var req Request
	if err := dec.Decode(&req); err != nil {
		if lr.N <= 0 {
			return Request{}, errTooLarge
		}
		return Request{}, errors.New("not a valid request")
	}
	return req, nil
}

func (s *Server) dispatch(ctx context.Context, req Request) Response {
	switch req.Type {
	case TypeStatus:
		return Response{OK: true, Version: s.Version}
	case TypeFileRead:
		read := s.files.read
		if req.Unit != "" { // a drop-in of that unit
			read = func(path string) ([]byte, *Error) { return s.readDropIn(ctx, req.Unit, path) }
		}
		data, err := read(req.Path)
		if err != nil {
			return fail(err.Code, err.Message)
		}
		return Response{OK: true, Data: data}
	case TypeDockerGet:
		return dockerGet(ctx, s.dockerSock, req)
	case TypeSystemdShow:
		return systemdShow(ctx, s.systemctl, req)
	case TypeDirList:
		entries, count, err := s.dirs.list(req.Path)
		if err != nil {
			return fail(err.Code, err.Message)
		}
		return Response{OK: true, Entries: entries, Count: count, Truncated: count > len(entries)}
	case TypeSystemdList:
		return systemdList(ctx, s.systemctl, req)
	case TypeServiceRestart, TypeServiceStart, TypeServiceStop, TypeDockerRestart, TypeDockerStart, TypeDockerStop:
		return s.service.run(ctx, req)
	case TypeJobMemory:
		return s.service.memory(ctx, req)
	case TypeDockerLogs, TypeJournalRead, TypeFileTail:
		return s.logs.run(ctx, req)
	}
	return fail(CodeRefused, UnknownType)
}
