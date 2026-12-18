package helper

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"os/exec"
	"regexp"
	"strings"
)

// Service control (M06-7, decisions 0155 and 0170). Six fixed requests, one per core recipe step,
// and no generic one: restart, start and stop of an adopted unit, and of an adopted container.
// What may be touched is decided here, from the root-owned helper.toml, never by the caller.

// serviceUnitRe is the unit name of a request or of allow_units: exact, no `@`, no `%`, no `/`.
var serviceUnitRe = regexp.MustCompile(`^[A-Za-z0-9._-]+\.service$`)

// containerRe is a full container ID. A prefix or a name could resolve to another container in Docker.
// dockerStopSeconds is Docker's own stop timeout for stop and restart: half the helper's 20 s limit.
const dockerStopSeconds = "10"

var containerRe = regexp.MustCompile(`^[a-f0-9]{64}$`)

// refusedUnitNames are units the helper never touches, even if allow_units names them. The match
// is on the name without `.service`: exact names, plus the two prefixes below.
var refusedUnitNames = map[string]bool{
	"sshd": true, "ssh": true, "cron": true, "crond": true, "dbus": true, "dbus-broker": true,
	"docker": true, "containerd": true,
	// firewall, network and tunnel units: stopping one opens the host or locks the operators out
	"firewalld": true, "ufw": true, "nftables": true, "iptables": true, "networking": true,
	"cloudflared": true, "tailscaled": true, "dropbear": true, "polkit": true,
}

// refusedUnitPrefixes cover systemd itself (`systemd`, `systemd-*`), the agent's own units
// (`shiso-agent`, `shiso-agent-helper`, ...), network and VPN families, and the `dbus-org.*` aliases
// of systemd's own daemons.
var refusedUnitPrefixes = []string{"systemd", "shiso-agent", "NetworkManager", "openvpn", "wg-quick", "dbus-org."}

// checkUnitName says whether a unit name has the shape allow_units and requests use.
func checkUnitName(u string) bool {
	return len(u) <= 256 && serviceUnitRe.MatchString(u) && u[0] != '-' && !strings.Contains(u, "..")
}

func unitRefused(u string) bool {
	base := strings.TrimSuffix(u, ".service")
	if refusedUnitNames[base] {
		return true
	}
	for _, p := range refusedUnitPrefixes {
		if strings.HasPrefix(base, p) {
			return true
		}
	}
	return false
}

// serviceCtl holds what the helper was started with; it is read once from helper.toml.
type serviceCtl struct {
	allowUnits, allowContainers []string
	systemctl, dockerSock       string
}

var serviceVerbs = map[string]string{
	TypeServiceRestart: "restart", TypeServiceStart: "start", TypeServiceStop: "stop",
	TypeDockerRestart: "restart", TypeDockerStart: "start", TypeDockerStop: "stop",
}

func contains(list []string, s string) bool {
	for _, v := range list {
		if v == s {
			return true
		}
	}
	return false
}


func (c serviceCtl) run(ctx context.Context, req Request) Response {
	verb := serviceVerbs[req.Type]
	if verb == "" {
		return fail(CodeRefused, "unknown request type")
	}
	if strings.HasPrefix(req.Type, "docker.") {
		return c.container(ctx, verb, req)
	}
	return c.unit(ctx, verb, req)
}

func (c serviceCtl) unit(ctx context.Context, verb string, req Request) Response {
	if req.Path != "" || req.Method != "" || req.Container != "" || len(req.Properties) != 0 {
		return fail(CodeRefused, "this request takes a unit and nothing else")
	}
	u := req.Unit
	if !checkUnitName(u) || unitRefused(u) || !contains(c.allowUnits, u) {
		return fail(CodeRefused, "unit not allowed")
	}
	// The refusal list is also applied to the unit systemd resolves the name to (review F2).
	if resolved, err := c.resolve(ctx, u); err != nil {
		return fail(CodeUnavailable, "cannot read the unit's identity")
	} else if resolved != "" {
		return fail(CodeRefused, resolved)
	}
	// --no-block: the agent waits for the state it wants, so this call cannot outlast the helper's own limit.
	cmd := exec.CommandContext(ctx, c.systemctl, "--no-pager", "--no-ask-password", "--no-block", verb, "--", u)
	cmd.Env = []string{"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C"}
	cmd.Stdout, cmd.Stderr = &capped{max: 4 << 10}, &capped{max: 4 << 10}
	if err := cmd.Run(); err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			return fail(CodeUnavailable, fmt.Sprintf("systemctl exited with status %d", exit.ExitCode()))
		}
		return fail(CodeUnavailable, "cannot run systemctl")
	}
	return Response{OK: true}
}

func (c serviceCtl) container(ctx context.Context, verb string, req Request) Response {
	if req.Path != "" || req.Method != "" || req.Unit != "" || len(req.Properties) != 0 {
		return fail(CodeRefused, "this request takes a container and nothing else")
	}
	id := req.Container
	if !containerRe.MatchString(id) || !contains(c.allowContainers, id) {
		return fail(CodeRefused, "container not allowed")
	}
	// The URL is built from the validated ID and a fixed verb; no body. Docker waits up to its own
	// stop timeout (default 10 s, or the container's own) before it answers a stop or restart, so a
	// fixed `t` keeps the call below WorkTimeout (review F5). The caller never supplies it.
	url := "http://docker/containers/" + id + "/" + verb
	if verb != "start" {
		url += "?t=" + dockerStopSeconds
	}
	hreq, err := http.NewRequestWithContext(ctx, http.MethodPost, url, nil)
	if err != nil {
		return fail(CodeRefused, "container not allowed")
	}
	hresp, err := dockerClient(c.dockerSock).Do(hreq)
	if err != nil {
		return fail(CodeUnavailable, "cannot reach the Docker Engine")
	}
	hresp.Body.Close()
	switch hresp.StatusCode {
	case http.StatusNoContent, http.StatusNotModified: // done, or already in that state
		return Response{OK: true, Status: hresp.StatusCode}
	case http.StatusNotFound:
		return fail(CodeNotFound, "the container does not exist")
	}
	return fail(CodeUnavailable, fmt.Sprintf("the Docker Engine answered %d", hresp.StatusCode))
}

// resolve asks systemd for the unit's Id and all its names. It returns a refusal text when the name
// is an alias (Id differs, so allow_units must name the real unit) or when the Id or any name is on
// the refusal list; "" when the unit may be acted on. The error is "could not ask systemd".
func (c serviceCtl) resolve(ctx context.Context, u string) (string, error) {
	cmd := exec.CommandContext(ctx, c.systemctl, "--no-pager", "--no-ask-password", "show", "--property=Id,Names", "--", u)
	cmd.Env = []string{"PATH=/usr/sbin:/usr/bin:/sbin:/bin", "LANG=C"}
	out := &capped{max: 4 << 10}
	cmd.Stdout = out
	if err := cmd.Run(); err != nil {
		return "", err
	}
	var id string
	var names []string
	for _, line := range strings.Split(out.buf.String(), "\n") {
		if v, ok := strings.CutPrefix(line, "Id="); ok {
			id = v
		} else if v, ok := strings.CutPrefix(line, "Names="); ok {
			names = strings.Fields(v)
		}
	}
	if id != u {
		return "unit not allowed: name the unit itself, not an alias", nil
	}
	for _, n := range append(names, id) {
		if unitRefused(n) {
			return "unit not allowed", nil
		}
	}
	return "", nil
}
