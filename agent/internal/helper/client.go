package helper

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"time"
)

// Client is what the unprivileged agent uses. It reaches the helper over its unix socket; the
// helper decides who may ask, so the client carries no credentials.
type Client struct {
	Socket  string        // default DefaultSocket
	Timeout time.Duration // whole call, default 30 s
}

func (c Client) do(ctx context.Context, req Request) (Response, error) {
	socket, timeout := c.Socket, c.Timeout
	if socket == "" {
		socket = DefaultSocket
	}
	if timeout == 0 {
		timeout = 30 * time.Second
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	conn, err := (&net.Dialer{}).DialContext(ctx, "unix", socket)
	if err != nil {
		return Response{}, fmt.Errorf("helper not reachable: %w", err)
	}
	defer conn.Close()
	if dl, ok := ctx.Deadline(); ok {
		conn.SetDeadline(dl)
	}
	// A refused peer gets its reply before the request is read, so the write can fail with a
	// broken pipe while the refusal is already waiting to be read: read it before giving up.
	werr := json.NewEncoder(conn).Encode(req)
	var resp Response
	if err := json.NewDecoder(io.LimitReader(conn, maxReplyBytes)).Decode(&resp); err != nil {
		if werr != nil {
			return Response{}, fmt.Errorf("helper: %w", werr)
		}
		return Response{}, fmt.Errorf("helper: no valid reply: %w", err)
	}
	if !resp.OK {
		return resp, &Error{Code: resp.Error, Message: resp.Message}
	}
	return resp, nil
}

// Status returns the helper's version; the error says why it cannot be reached or why it refused.
func (c Client) Status(ctx context.Context) (string, error) {
	resp, err := c.do(ctx, Request{Type: TypeStatus})
	return resp.Version, err
}

// ReadFile returns an allow-listed file (at most 1 MiB).
func (c Client) ReadFile(ctx context.Context, path string) ([]byte, error) {
	resp, err := c.do(ctx, Request{Type: TypeFileRead, Path: path})
	return resp.Data, err
}

// ReadDropIn returns a drop-in that systemd names for the unit (at most 1 MiB).
func (c Client) ReadDropIn(ctx context.Context, unit, path string) ([]byte, error) {
	resp, err := c.do(ctx, Request{Type: TypeFileRead, Unit: unit, Path: path})
	return resp.Data, err
}

// DockerGet performs an allow-listed Docker Engine GET and returns the Engine's status and body.
func (c Client) DockerGet(ctx context.Context, path string) (int, []byte, error) {
	resp, err := c.do(ctx, Request{Type: TypeDockerGet, Path: path})
	return resp.Status, resp.Data, err
}

// SystemdShow returns `systemctl show` output for the given properties of a .service unit.
func (c Client) SystemdShow(ctx context.Context, unit string, properties ...string) (string, error) {
	resp, err := c.do(ctx, Request{Type: TypeSystemdShow, Unit: unit, Properties: properties})
	return string(resp.Data), err
}

// Listing is a directory's entries (first MaxListEntries, sorted by name) and how many there are.
type Listing struct {
	Entries   []DirEntry
	Count     int
	Truncated bool
}

// ListDir returns the names, types, sizes and modification times in an allow-listed directory.
func (c Client) ListDir(ctx context.Context, path string) (Listing, error) {
	resp, err := c.do(ctx, Request{Type: TypeDirList, Path: path})
	return Listing{resp.Entries, resp.Count, resp.Truncated}, err
}

// UnitListing is the service units systemd knows (first MaxListEntries) and how many there are.
type UnitListing struct {
	Units     []Unit
	Count     int
	Truncated bool
}

// ListUnits returns every service unit with its load, active and sub state.
func (c Client) ListUnits(ctx context.Context) (UnitListing, error) {
	resp, err := c.do(ctx, Request{Type: TypeSystemdList})
	return UnitListing{resp.Units, resp.Count, resp.Truncated}, err
}

// ServiceAction asks the helper to restart, start or stop an adopted unit. verb is "restart",
// "start" or "stop"; each maps to its own fixed request type, so there is no generic one.
func (c Client) ServiceAction(ctx context.Context, verb, unit string) error {
	typ, ok := map[string]string{"restart": TypeServiceRestart, "start": TypeServiceStart, "stop": TypeServiceStop}[verb]
	if !ok {
		return fmt.Errorf("unknown service action %q", verb)
	}
	_, err := c.do(ctx, Request{Type: typ, Unit: unit})
	return err
}

// JobMemory asks the helper to give the next run of a job this much memory, in MB. It returns what was
// set, the smaller of that and the limit of the job's unit, and that limit.
func (c Client) JobMemory(ctx context.Context, unit string, mb int) (set, limit int, err error) {
	resp, err := c.do(ctx, Request{Type: TypeJobMemory, Unit: unit, Limit: mb})
	return resp.MemoryMB, resp.LimitMB, err
}

// ContainerAction asks the helper to restart, start or stop a container by its name. It returns the
// ID the helper acted on.
func (c Client) ContainerAction(ctx context.Context, verb, name string) (string, error) {
	typ, ok := map[string]string{"restart": TypeDockerRestart, "start": TypeDockerStart, "stop": TypeDockerStop}[verb]
	if !ok {
		return "", fmt.Errorf("unknown container action %q", verb)
	}
	resp, err := c.do(ctx, Request{Type: typ, Container: name})
	return string(resp.Data), err
}
