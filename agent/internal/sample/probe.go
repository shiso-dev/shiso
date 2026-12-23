package sample

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"
)

const (
	MaxProbes    = 200
	MaxBodyBytes = 64 << 10 // how much of a body the business check reads
	MaxExpect    = 128
)

// ProbeTimeout limits one probe, helper calls included. A variable only so that a test can shorten it.
var ProbeTimeout = 5 * time.Second

// Kinds of probe.
const (
	KindHTTP      = "http"
	KindTCP       = "tcp"
	KindUnit      = "unit"
	KindContainer = "container"
)

// These mirror docs/protocol/schemas/heartbeat-response.json; a test compares them with it.
var (
	idRe        = regexp.MustCompile(`^[A-Za-z0-9_-]{1,40}$`)
	targetRe    = regexp.MustCompile(`^[^\x00-\x1f\x7f\s]+$`)
	unitRe      = regexp.MustCompile(`^[A-Za-z0-9@._-]+\.service$`)
	containerRe = regexp.MustCompile(`^[a-f0-9]{12,64}$`)
)

// Probe is one entry of the platform's list.
type Probe struct {
	ID     string `json:"id"`
	Kind   string `json:"kind"`
	Target string `json:"target"`
	Method string `json:"method,omitempty"`
	Expect string `json:"expect,omitempty"`
}

// Valid is the schema check plus the target shape of each kind. Unknown fields make it invalid.
func (p Probe) valid() bool {
	if !idRe.MatchString(p.ID) || len(p.Target) > 512 || !targetRe.MatchString(p.Target) || len(p.Expect) > MaxExpect {
		return false
	}
	if p.Method != "" && p.Method != "GET" && p.Method != "HEAD" || p.Method == "HEAD" && p.Expect != "" {
		return false // a HEAD has no body to check
	}
	if p.Expect != "" && p.Kind != KindHTTP {
		return false
	}
	switch p.Kind {
	case KindHTTP:
		u, err := url.Parse(p.Target)
		return err == nil && (u.Scheme == "http" || u.Scheme == "https") && u.Host != "" && u.User == nil
	case KindTCP:
		host, port, err := net.SplitHostPort(p.Target)
		return err == nil && host != "" && port != ""
	case KindUnit:
		return unitRe.MatchString(p.Target)
	case KindContainer:
		return containerRe.MatchString(p.Target)
	}
	return false
}

// Allowlist is the host's own list of probes (decision 0155, design point 7), by id. The platform
// can only choose from it by id: kind, target, method and the checked text are written here and
// nowhere else. One line each: `id kind target [method=HEAD] [expect=text to the end of the line]`.
type Allowlist map[string]Probe

// parseLine reads one line of the host file.
func parseLine(line string) (Probe, error) {
	line, expect, hasExpect := strings.Cut(line, " expect=")
	f := strings.Fields(line)
	if len(f) < 3 || len(f) > 4 {
		return Probe{}, errors.New("expected: id kind target [method=GET|HEAD] [expect=text]")
	}
	p := Probe{ID: f[0], Kind: f[1], Target: f[2]}
	if len(f) == 4 {
		m, ok := strings.CutPrefix(f[3], "method=")
		if !ok {
			return Probe{}, errors.New("the fourth field must be method=GET or method=HEAD")
		}
		p.Method = m
	}
	if hasExpect {
		p.Expect = expect
	}
	if !p.valid() {
		return Probe{}, errors.New("not a valid probe")
	}
	return p, nil
}

// LoadAllowlist reads the file. A missing file is an empty list: the agent probes nothing. A line
// that does not parse is an error naming its line number, so a typo is never half-applied.
func LoadAllowlist(path string) (Allowlist, error) {
	f, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return Allowlist{}, nil
	}
	if err != nil {
		return nil, err
	}
	info, err := f.Stat()
	if err != nil {
		return nil, err
	}
	if info.Mode().Perm()&0o022 != 0 { // whoever can write this file chooses what the agent probes
		return nil, fmt.Errorf("%s is writable by its group or by others (mode %o); it must be root:root 0644", path, info.Mode().Perm())
	}
	defer f.Close()
	list := Allowlist{}
	sc := bufio.NewScanner(f)
	for n := 1; sc.Scan(); n++ {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		p, err := parseLine(line)
		if err != nil {
			return nil, fmt.Errorf("%s line %d: %w", path, n, err)
		}
		if _, dup := list[p.ID]; dup || p.ID == "host" {
			return nil, fmt.Errorf("%s line %d: the id %q is used twice or reserved", path, n, p.ID)
		}
		list[p.ID] = p
	}
	return list, sc.Err()
}

// ValidID is the shape of a probe id.
func ValidID(id string) bool { return idRe.MatchString(id) }

// Answers returns a check that the probe `id` of the host's own list is answered, by the rule health
// uses: HTTP 200 to 399, or a TCP connection. nil when the list cannot be read or has no such HTTP or
// TCP probe, so there is nothing to ask.
func Answers(path, id string) func(context.Context) bool {
	list, err := LoadAllowlist(path)
	if err != nil {
		return nil
	}
	switch p := list[id]; p.Kind {
	case KindHTTP:
		return func(ctx context.Context) bool {
			status := HTTPProbe(ctx, p)["http_status"]
			return status >= 200 && status < 400
		}
	case KindTCP:
		return func(ctx context.Context) bool { return TCPProbe(ctx, p)["tcp_ok"] == 1 }
	}
	return nil
}

// Accepted counts what Accept turned away, for the agent's log.
type Accepted struct {
	Probes  []Probe
	Invalid int // not valid against the schema, or too many
	Refused int // valid, but not on the host's own list
}

// Accept turns the platform's list of `{id}` into the host's own probes. An entry with any other
// field, a bad id or too many entries is invalid; an id the host file does not have is refused.
func Accept(raw []json.RawMessage, allowed Allowlist, refuse func(id string)) Accepted {
	var out Accepted
	for i, r := range raw {
		var e struct {
			ID string `json:"id"`
		}
		dec := json.NewDecoder(bytes.NewReader(r))
		dec.DisallowUnknownFields()
		if i >= MaxProbes || dec.Decode(&e) != nil || !idRe.MatchString(e.ID) {
			out.Invalid++
		} else if p, ok := allowed[e.ID]; !ok {
			out.Refused++
			refuse(e.ID)
		} else {
			out.Probes = append(out.Probes, p)
		}
	}
	return out
}

// Result is the numbers of one probe, named as in sample.json without the owner prefix.
type Result map[string]int64

// HTTPProbe is the `http.probe` building block (class "safe"): one GET or HEAD, no redirect
// followed, no body kept. With `expect` it reads at most MaxBodyBytes and reports only match or
// no match (`check_ok`).
func HTTPProbe(ctx context.Context, p Probe) Result {
	ctx, cancel := context.WithTimeout(ctx, ProbeTimeout)
	defer cancel()
	method := p.Method
	if method == "" {
		method = http.MethodGet
	}
	req, err := http.NewRequestWithContext(ctx, method, p.Target, nil)
	res := Result{"http_status": 0}
	if err != nil {
		return res
	}
	start := time.Now()
	resp, err := httpClient.Do(req)
	if err != nil {
		return res
	}
	defer resp.Body.Close()
	res["http_status"], res["http_ms"] = int64(resp.StatusCode), time.Since(start).Milliseconds()
	if p.Expect != "" {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, MaxBodyBytes))
		res["check_ok"] = b2i(bytes.Contains(body, []byte(p.Expect)))
	}
	return res
}

var httpClient = &http.Client{
	Transport:     &http.Transport{Proxy: nil, DisableKeepAlives: true},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

// TCPProbe is the `tcp.probe` building block: connect and close; reachable or not, and how long.
func TCPProbe(ctx context.Context, p Probe) Result {
	d := net.Dialer{Timeout: ProbeTimeout}
	start := time.Now()
	conn, err := d.DialContext(ctx, "tcp", p.Target)
	if err != nil {
		return Result{"tcp_ok": 0}
	}
	conn.Close()
	return Result{"tcp_ok": 1, "tcp_ms": time.Since(start).Milliseconds()}
}

func b2i(b bool) int64 {
	if b {
		return 1
	}
	return 0
}
