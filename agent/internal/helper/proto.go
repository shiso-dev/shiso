// Package helper is the privileged read-only helper (decision 0022) and the small client the
// unprivileged agent uses to talk to it. The helper runs as root, so every byte of a request is
// hostile: the server accepts a fixed set of request types and checks each against its own rules. What
// changes something on the server is in service.go.
//
// Wire format: one connection carries one request and one response, each a single JSON object.
package helper

import "fmt"

const (
	DefaultSocket = "/run/shiso-agent-helper/helper.sock"
	DefaultConfig = "/etc/shiso-agent/helper.toml"
	DefaultDocker = "/var/run/docker.sock"

	MaxRequestBytes = 8 << 10  // a request is a few hundred bytes; more is refused
	MaxFileBytes    = 1 << 20  // file.read cap (1 MiB)
	MaxDockerBytes  = 4 << 20  // docker.get response cap
	MaxSystemdBytes = 64 << 10 // systemd.show output cap
	maxReplyBytes   = 16 << 20 // what the client reads at most (base64 inflates the 4 MiB cap)
)

// Request types. Anything else is refused.
const (
	TypeStatus      = "helper.status"
	TypeFileRead    = "file.read"
	TypeDockerGet   = "docker.get"
	TypeSystemdShow = "systemd.show"
	TypeDirList     = "dir.list"
	TypeSystemdList = "systemd.list"

	// Service control (M06-7): one fixed request per core recipe step, no generic one.
	TypeServiceRestart = "odoo_service.restart"
	TypeServiceStart   = "odoo_service.start"
	TypeServiceStop    = "odoo_service.stop"
	TypeDockerRestart  = "docker.restart"
	TypeDockerStart    = "docker.start"
	TypeDockerStop     = "docker.stop"

	// The memory of the next run of one of SHISO's jobs, in service.go.
	TypeJobMemory = "job.memory"

	// Log reading: read-only, bounded, in logs.go.
	TypeDockerLogs  = "docker.logs"
	TypeJournalRead = "journal.read"
	TypeFileTail    = "file.tail"
)

// Error codes in Response.Error.
const (
	CodeBadRequest    = "bad_request"    // not valid JSON, unknown field, oversized, timed out
	CodeForbiddenPeer = "forbidden_peer" // the caller is not the agent user
	CodeRefused       = "refused"        // valid request, not on an allow-list
	CodeNotFound      = "not_found"      // allowed target does not exist
	CodeTooLarge      = "too_large"      // the file or response is over its cap
	CodeUnavailable   = "unavailable"    // Docker or systemctl did not answer
	CodeBusy          = "busy"           // too many connections
)

// Request is the only thing a client may send. Method exists only so that a non-GET docker.get
// is refused by name instead of being silently ignored.
type Request struct {
	Type       string   `json:"type"`
	Path       string   `json:"path,omitempty"`       // file.read: absolute file path; dir.list: absolute directory; docker.get: Engine API path
	Method     string   `json:"method,omitempty"`     // docker.get: absent or "GET"
	Unit       string   `json:"unit,omitempty"`       // systemd.show, odoo_service.*, job.memory; file.read: path is a drop-in of this unit
	Container  string   `json:"container,omitempty"`  // docker.restart|start|stop, docker.logs: a container name on that request's list
	Properties []string `json:"properties,omitempty"` // systemd.show

	// Log requests. Since and Until are Unix seconds; Limit is lines (docker.logs, journal.read) or
	// bytes (file.tail); Offset -1 means the last Limit bytes of the file. For job.memory Limit is MB: a
	// field of its own would make an older helper refuse the request as malformed, not as unknown.
	Since  int64  `json:"since,omitempty"`
	Until  int64  `json:"until,omitempty"`
	Limit  int    `json:"limit,omitempty"`
	Cursor string `json:"cursor,omitempty"` // journal.read
	Offset int64  `json:"offset,omitempty"` // file.tail
}

// Response is the only thing the server sends. Data is the file, the Docker response body or the
// systemctl output (base64 on the wire, as encoding/json does for []byte).
type Response struct {
	OK      bool   `json:"ok"`
	Error   string `json:"error,omitempty"`
	Message string `json:"message,omitempty"`
	Version string `json:"version,omitempty"` // helper.status
	Status  int    `json:"status,omitempty"`  // docker.get: the Engine's HTTP status
	Data    []byte `json:"data,omitempty"`    // docker.restart|start|stop: the full ID acted on

	// dir.list and systemd.list: Count is how many entries or units there were, Truncated says the
	// reply holds only the first MaxListEntries of them.
	Entries   []DirEntry `json:"entries,omitempty"`
	Units     []Unit     `json:"units,omitempty"`
	Count     int        `json:"count,omitempty"`
	Truncated bool       `json:"truncated,omitempty"`

	// file.tail: Size is the file size now, Start the offset of Data[0], Generation which file it is
	// (device and inode), so a rotation shows. docker.logs: Generation tells a recreated container. docker.logs and journal.read: Truncated says the byte cap left lines out: the oldest, or after a cursor the newest.
	Size       int64  `json:"size,omitempty"`
	Start      int64  `json:"start,omitempty"`
	Generation string `json:"generation,omitempty"`

	// job.memory, in MB: what was set, and the most that this kind of job may have.
	MemoryMB int `json:"memory_mb,omitempty"`
	LimitMB  int `json:"limit_mb,omitempty"`
}

// UnknownType is the message for a type that this helper does not know: it may be older than the agent.
const UnknownType = "unknown request type"

// UnitNotAllowed begins the message of a refusal for a unit that the server's administrator did not allow.
const UnitNotAllowed = "unit not allowed"

// Error is a refusal or failure reported by the helper.
type Error struct{ Code, Message string }

func (e *Error) Error() string { return fmt.Sprintf("helper: %s: %s", e.Code, e.Message) }

func fail(code, msg string) Response { return Response{Error: code, Message: msg} }
