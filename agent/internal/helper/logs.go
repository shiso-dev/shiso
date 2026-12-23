package helper

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"syscall"
)

// Log reading (decision 0170): three fixed, read-only requests. The helper returns raw
// bytes to the agent on the same host; redaction, bounds and search are the agent's (agent/internal/logs).
const (
	MaxLogLines = 5000    // most lines one docker.logs or journal.read may ask for
	MaxLogBytes = 4 << 20 // most bytes one log reply carries
)

var (
	logCursorRe = regexp.MustCompile(`^[A-Za-z0-9=;_.:+-]{1,512}$`)
	// A key or credential file is refused by its name, whatever pattern matched it.
	secretFileRe = regexp.MustCompile(`(?i)privkey|\.key|\.pem|id_rsa|id_ed25519|credential|secret|shadow|htpasswd|\.env|token|passwd|\.p12|\.pfx`)
)

// logCtl serves docker.logs, journal.read and file.tail. allowUnits is allow_log_units and
// allowContainers is allow_log_containers: neither lets anything be restarted or stopped.
type logCtl struct {
	allowUnits, allowContainers []string
	files                       fileReader // patterns are the log patterns, not allow_paths
	journalctl, dockerSock      string
}

var journalctlCandidates = []string{"/usr/bin/journalctl", "/bin/journalctl"}

func findJournalctl() string {
	for _, p := range journalctlCandidates {
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	return journalctlCandidates[0]
}

func (c logCtl) run(ctx context.Context, req Request) Response {
	switch req.Type {
	case TypeDockerLogs:
		return c.docker(ctx, req)
	case TypeJournalRead:
		return c.journal(ctx, req)
	}
	return c.tail(req)
}

// only is true when every request field outside `allowed` is empty.
func only(req Request, allowed ...string) bool {
	set := map[string]bool{}
	for _, a := range allowed {
		set[a] = true
	}
	for name, used := range map[string]bool{
		"path": req.Path != "", "method": req.Method != "", "unit": req.Unit != "", "container": req.Container != "",
		"properties": len(req.Properties) != 0, "since": req.Since != 0, "until": req.Until != 0, "limit": req.Limit != 0,
		"cursor": req.Cursor != "", "offset": req.Offset != 0,
	} {
		if used && !set[name] {
			return false
		}
	}
	return true
}

func (c logCtl) timeRangeOK(req Request) bool {
	return req.Since >= 0 && req.Until >= 0 && (req.Until == 0 || req.Until >= req.Since) && req.Since < 1<<40 && req.Until < 1<<40
}

func (c logCtl) docker(ctx context.Context, req Request) Response {
	if !only(req, "container", "since", "until", "limit") || req.Limit < 1 || req.Limit > MaxLogLines || !c.timeRangeOK(req) {
		return fail(CodeRefused, "container or range not allowed")
	}
	id, refusal := resolveContainer(ctx, c.dockerSock, c.allowContainers, req.Container)
	if refusal != nil {
		return fail(refusal.Code, refusal.Message)
	}
	// Over the byte cap the oldest lines are left out, never the newest: ask again for half as many.
	for limit := req.Limit; ; limit /= 2 {
		resp := c.dockerLines(ctx, id, req, limit)
		if resp.Error != CodeTooLarge || limit == 1 || req.Until > 0 {
			resp.Truncated = resp.Truncated || resp.OK && limit < req.Limit
			return resp
		}
	}
}

func (c logCtl) dockerLines(ctx context.Context, id string, req Request, limit int) Response {
	tail := strconv.Itoa(limit)
	if req.Until > 0 { // the Engine takes the tail of the whole log, and leaves out what is after until then
		tail = "all"
	}
	url := "http://docker/containers/" + id + "/logs?stdout=1&stderr=1&timestamps=1&tail=" + tail
	if req.Since > 0 {
		url += "&since=" + strconv.FormatInt(req.Since, 10)
	}
	if req.Until > 0 {
		url += "&until=" + strconv.FormatInt(req.Until, 10)
	}
	hreq, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return fail(CodeRefused, "container or range not allowed")
	}
	hresp, err := dockerClient(c.dockerSock).Do(hreq)
	if err != nil {
		return fail(CodeUnavailable, "cannot reach the Docker Engine")
	}
	defer hresp.Body.Close()
	switch hresp.StatusCode {
	case http.StatusOK:
	case http.StatusNotFound:
		return fail(CodeNotFound, "the container does not exist")
	default:
		return fail(CodeUnavailable, fmt.Sprintf("the Docker Engine answered %d", hresp.StatusCode))
	}
	var data []byte
	cut := false
	if req.Until > 0 {
		data, cut, err = newestEntries(hresp.Body, limit)
	} else if data, err = io.ReadAll(io.LimitReader(hresp.Body, MaxLogBytes+1)); len(data) > MaxLogBytes {
		err = errTooLarge
	}
	if errors.Is(err, errTooLarge) {
		return fail(CodeTooLarge, fmt.Sprintf("the log reply is larger than %d bytes", MaxLogBytes))
	}
	if err != nil {
		return fail(CodeUnavailable, "cannot read the Docker Engine response")
	}
	return Response{OK: true, Status: hresp.StatusCode, Data: data, Generation: containerGeneration(id), Truncated: cut}
}

// newestEntries reads the Engine's stream to its end and keeps the newest entries: at most limit,
// within MaxLogBytes. cut says that older ones were left out. It is for a range that ends at until;
// without one, asking for fewer lines is much faster than reading them all.
func newestEntries(stream io.Reader, limit int) (data []byte, cut bool, err error) {
	r := bufio.NewReaderSize(stream, 32<<10)
	head, _ := r.Peek(8)
	framed := len(head) == 8 && head[0] <= 2 && head[1] == 0 && head[2] == 0 && head[3] == 0
	var kept [][]byte
	size := 0
	for {
		entry, err := nextEntry(r, framed)
		if err != nil && err != io.EOF {
			return nil, false, err
		}
		if len(entry) > 0 {
			kept, size = append(kept, entry), size+len(entry)
		}
		for len(kept) > limit || size > MaxLogBytes {
			size, cut = size-len(kept[0]), true
			kept[0], kept = nil, kept[1:]
		}
		if err == io.EOF {
			return bytes.Join(kept, nil), cut, nil
		}
	}
}

// nextEntry is one frame (an 8-byte header with the stream and the length, then the text) or, from a
// container with a terminal, one line, a long one in pieces.
func nextEntry(r *bufio.Reader, framed bool) ([]byte, error) {
	if !framed {
		line, err := r.ReadSlice('\n')
		if err == bufio.ErrBufferFull {
			err = nil
		}
		return bytes.Clone(line), err
	}
	head, err := r.Peek(8)
	if len(head) == 0 {
		return nil, err
	}
	if err == io.EOF {
		return nil, io.ErrUnexpectedEOF
	}
	if err != nil {
		return nil, err
	}
	n := int64(binary.BigEndian.Uint32(head[4:])) + 8
	if n > MaxLogBytes {
		return nil, errTooLarge
	}
	entry := make([]byte, n)
	_, err = io.ReadFull(r, entry)
	return entry, err
}

// JournalFields is all that journal.read answers of an entry, besides journalctl's own __CURSOR and times:
// the others take hundreds of bytes an entry. The last three tell a job's own lines from systemd's and from
// those of another run (recipes/backup.go).
const JournalFields = "MESSAGE,PRIORITY,_LINE_BREAK,_STREAM_ID,_SYSTEMD_UNIT,_SYSTEMD_INVOCATION_ID,_TRANSPORT"

func (c logCtl) journal(ctx context.Context, req Request) Response {
	if !checkUnitName(req.Unit) || !contains(c.allowUnits, req.Unit) || !only(req, "unit", "since", "until", "limit", "cursor") ||
		req.Limit < 1 || req.Limit > MaxLogLines || !c.timeRangeOK(req) || (req.Cursor != "" && (req.Cursor[0] == '-' || !logCursorRe.MatchString(req.Cursor))) {
		return fail(CodeRefused, "unit, cursor or range not allowed")
	}
	// --all: without it a message over 4,096 bytes is null.
	args := []string{"--no-pager", "--all", "--output=json", "--output-fields=" + JournalFields, "--utc", "--unit=" + req.Unit}
	if req.Since > 0 && req.Cursor == "" { // journalctl refuses a time and a cursor together (systemd: only one of --cursor, --after-cursor, --since)
		args = append(args, "--since=@"+strconv.FormatInt(req.Since, 10))
	}
	if req.Until > 0 {
		args = append(args, "--until=@"+strconv.FormatInt(req.Until, 10))
	}
	if req.Cursor != "" {
		args = append(args, "--after-cursor="+req.Cursor) // forward from the cursor; the byte cap bounds it
	} else {
		args = append(args, "--reverse", "--lines="+strconv.Itoa(req.Limit)) // newest first: the byte cap drops the oldest
	}
	cmd := exec.CommandContext(ctx, c.journalctl, args...)
	cmd.Env = []string{"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C"}
	out := &capped{max: MaxLogBytes}
	cmd.Stdout, cmd.Stderr = out, &capped{max: 4 << 10}
	if err := cmd.Run(); err != nil && !out.over { // a cap hit may kill the writer's pipe: that is not a failure
		return fail(CodeUnavailable, "journalctl failed or the journal is not readable")
	}
	data := out.buf.Bytes()
	if out.over { // keep whole lines only
		data = data[:bytes.LastIndexByte(data, '\n')+1]
	}
	if req.Cursor == "" {
		lines := bytes.SplitAfter(data, []byte("\n"))
		slices.Reverse(lines)
		data = bytes.Join(lines, nil)
	}
	return Response{OK: true, Data: data, Truncated: out.over}
}

// generation says which file a path is: device and inode. A rotation makes a new one.
func generation(fi os.FileInfo) string {
	if st, ok := fi.Sys().(*syscall.Stat_t); ok {
		return fmt.Sprintf("%d-%d", st.Dev, st.Ino)
	}
	return ""
}

// containerGeneration says which container a name was, without giving its ID away: a recreated
// one has another.
func containerGeneration(id string) string {
	sum := sha256.Sum256([]byte(id))
	return hex.EncodeToString(sum[:8])
}

func (c logCtl) tail(req Request) Response {
	if !only(req, "path", "offset", "limit") || req.Limit < 1 || req.Limit > MaxLogBytes || req.Offset < -1 {
		return fail(CodeRefused, notAllowed)
	}
	if secretFileRe.MatchString(filepath.Base(req.Path)) {
		return fail(CodeRefused, notAllowed)
	}
	f, fi, err := c.files.open(req.Path)
	if err != nil {
		return fail(err.Code, err.Message)
	}
	defer f.Close()
	if real, rerr := os.Readlink(fmt.Sprintf("/proc/self/fd/%d", f.Fd())); rerr != nil || secretFileRe.MatchString(filepath.Base(real)) {
		return fail(CodeRefused, notAllowed) // a link named like a log that leads to a key file
	}
	size, start := fi.Size(), req.Offset
	if start == -1 {
		start = max(size-int64(req.Limit), 0)
	}
	resp := Response{OK: true, Size: size, Start: start, Generation: generation(fi)}
	if start >= size {
		return resp
	}
	buf := make([]byte, min(int64(req.Limit), size-start))
	n, rerr := f.ReadAt(buf, start)
	if rerr != nil && rerr != io.EOF {
		return fail(CodeUnavailable, "cannot read the file")
	}
	resp.Data = buf[:n]
	return resp
}
