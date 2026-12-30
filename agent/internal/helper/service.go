package helper

import (
	"context"
	"encoding/json"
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

// ownComposeProject is SHISO's own Compose project (deploy/prod/compose.yaml).
const ownComposeProject = "shiso-prod"

// dockerStopSeconds is Docker's own stop timeout for stop and restart: half the helper's 20 s limit.
const dockerStopSeconds = "10"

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

// The units SHISO itself makes on a server. A job, shiso-job-<kind>-<name>, does one thing and ends
// (a backup, a restore, writing files). A kind has no hyphen, so two jobs never share a name. A staging
// copy's own Odoo, shiso-copy-<id>, is a service like any other.
const jobPrefix = "shiso-job-"

var (
	jobUnitRe  = regexp.MustCompile(`^` + jobPrefix + `[a-z]+-[a-z0-9][a-z0-9-]{0,39}\.service$`)
	copyUnitRe = regexp.MustCompile(`^shiso-copy-[a-z0-9][a-z0-9-]{0,39}\.service$`)
)

// IsJobUnit: the unit belongs to SHISO's jobs, well named or not.
func IsJobUnit(u string) bool { return strings.HasPrefix(u, jobPrefix) }

// verbRefused is the refusal list for one verb. A job is started and nothing else: a stop could cut a
// restore or a file write in half. Any other unit of SHISO's is refused. These two rules hold for every
// request, not for the configuration: a list that names such a unit must not keep the helper from
// starting after an update.
func verbRefused(verb, u string) bool {
	if unitRefused(u) {
		return true
	}
	return strings.HasPrefix(u, "shiso-") && !copyUnitRe.MatchString(u) && !(verb == "start" && jobUnitRe.MatchString(u))
}

// unitMemoryMB is the memory that the unit of each kind of job has, in jobs/unit.go and
// jobs/restoretest.go. SHISO may ask for less and never for more.
var unitMemoryMB = map[string]int{"backup": 2048, "transfer": 2048, "restoretest": 1024}

// serviceCtl holds what the helper was started with; it is read once from helper.toml.
type serviceCtl struct {
	allowUnits, allowContainers []string
	systemctl, dockerSock       string
	closed                      string // ClosedDir; the tests have another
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
	if !checkUnitName(u) || verbRefused(verb, u) || !contains(c.allowUnits, u) {
		return fail(CodeRefused, UnitNotAllowed)
	}
	// The refusal list is also applied to the unit systemd resolves the name to (review F2).
	if resolved, err := c.resolve(ctx, verb, u); err != nil {
		return fail(CodeUnavailable, "cannot read the unit's identity")
	} else if resolved != "" {
		return fail(CodeRefused, resolved)
	}
	if refusal := c.refuseClosed(verb, "systemd:"+u); refusal != nil {
		return *refusal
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
	id, refusal := resolveContainer(ctx, c.dockerSock, c.allowContainers, req.Container)
	if refusal != nil {
		return fail(refusal.Code, refusal.Message)
	}
	// SHISO's own containers are never touched, even when allow_containers names one.
	var doc struct {
		Config struct{ Labels map[string]string }
	}
	if own := engineGet(ctx, c.dockerSock, "/containers/"+id+"/json"); own.Status != http.StatusOK || json.Unmarshal(own.Data, &doc) != nil {
		return fail(CodeUnavailable, "cannot read the container's labels")
	} else if doc.Config.Labels["com.docker.compose.project"] == ownComposeProject {
		return fail(CodeRefused, "container not allowed: it belongs to SHISO")
	}
	if refusal := c.refuseClosed(verb, "docker:"+req.Container); refusal != nil {
		return *refusal
	}
	// The URL is built from the ID the Engine gave and a fixed verb; no body. Docker waits up to its own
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
		return Response{OK: true, Status: hresp.StatusCode, Data: []byte(id)}
	case http.StatusNotFound: // it existed a moment ago; the caller asks again, the new one is not touched
		return fail(CodeNotFound, "the container was replaced; ask again")
	}
	return fail(CodeUnavailable, fmt.Sprintf("the Docker Engine answered %d", hresp.StatusCode))
}

// resolve asks systemd for the unit's Id and all its names. It returns a refusal text when the name
// is an alias (Id differs, so allow_units must name the real unit) or when the Id or any name is on
// the refusal list for this verb; "" when the unit may be acted on. The error is "could not ask systemd".
func (c serviceCtl) resolve(ctx context.Context, verb, u string) (string, error) {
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
		return UnitNotAllowed + ": name the unit itself, not an alias", nil
	}
	for _, n := range append(names, id) {
		if verbRefused(verb, n) {
			return UnitNotAllowed, nil
		}
	}
	return "", nil
}
