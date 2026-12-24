package discover

import (
	"context"
	"strconv"
	"strings"
	"sync"

	"github.com/shiso-dev/shiso/agent/internal/helper"
)

const (
	maxUnits       = 64
	showProperties = "Id,LoadState,ActiveState,SubState,UnitFileState,FragmentPath,MainPID,User"
)

var unitProps = strings.Split(showProperties, ",")

// Systemd is `discover.systemd`: the service units whose name mentions odoo or whose main process
// runs odoo-bin, with their states, the user, the main PID and, from
// /proc/<pid>/cmdline, the interpreter (argv[0], not verified) and the configuration path of the
// command line. The command line is reported without option values. `listens` are the ports the
// service really has: what its configuration says may be another program's.
func Systemd(ctx context.Context, env Env) (M, error) {
	pr := probes{}
	pr.ok("units")
	pr.ok("cmdline")
	units := newCap(maxUnits)
	list, err := env.H.ListUnits(ctx)
	if err != nil {
		pr.note("units", classify(err, "", kindExact))
	}
	listening := sync.OnceValues(func() ([]listener, error) { return listeners(env) })
	for _, u := range list.Units {
		if helper.IsJobUnit(u.Name) { // it may carry an Odoo service's name
			continue
		}
		if !strings.Contains(strings.ToLower(u.Name), "odoo") && !runsOdooBin(ctx, env, u.Name) {
			continue
		}
		if len(units.items) >= maxUnits {
			units.count++
			continue
		}
		units.add(unitEntry(ctx, env, pr, u.Name, listening))
	}
	out, ferr := fit(func() M {
		return M{"units": units.value(), "services_known": int64(list.Count), "services_truncated": list.Truncated, "probes": pr.value()}
	}, units)
	return out, ferr
}

func unitEntry(ctx context.Context, env Env, pr probes, name string, listening func() ([]listener, error)) M {
	e := M{"unit": name}
	text, err := env.H.SystemdShow(ctx, name, unitProps...)
	if err != nil {
		o := classify(err, "", kindExact)
		pr.note("units", o)
		e["status"], e["detail"] = o.status, o.detail
		return e
	}
	e["status"] = StatusOK
	props := map[string]string{}
	for _, line := range strings.Split(text, "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			props[k] = v
		}
	}
	for field, key := range map[string]string{"load_state": "LoadState", "active_state": "ActiveState", "sub_state": "SubState",
		"unit_file_state": "UnitFileState", "fragment_path": "FragmentPath", "user": "User"} {
		e[field] = trim(props[key], 256)
	}
	pid, _ := strconv.ParseInt(props["MainPID"], 10, 64)
	e["main_pid"] = pid
	if pid <= 0 {
		return e
	}
	raw, err := env.Cmdline(pid)
	if err != nil {
		pr.note("cmdline", outcome{status: StatusError, detail: "proc_unreadable"})
		e["process_status"] = StatusError
		return e
	}
	e["process_status"] = StatusOK
	// The variables of the unit's own file; one that cannot be read is an ordinary server, no failed probe.
	file, _ := env.H.ReadFile(ctx, props["FragmentPath"])
	set := variableOptions(strings.Split(string(file), "\n"))
	argv := strings.Split(strings.TrimRight(string(raw), "\x00"), "\x00")
	process := describeArgv(argv, set...)
	addUnitDatabase(process, argv, string(file))
	e["process"] = process
	if env.Proc == nil {
		return e
	}
	all, err := listening()
	if err == nil {
		var ports []any
		if ports, err = portsOf(env, pid, all); err == nil {
			e["listens"] = ports
			return e
		}
	}
	pr.note("cmdline", outcome{status: StatusError, detail: "proc_unreadable"})
	return e
}

// runsOdooBin: the unit's main process has odoo-bin on its command line (OPS-14). A unit that
// cannot be read is not an Odoo service; it raises no probe, since it was never asked about.
func runsOdooBin(ctx context.Context, env Env, name string) bool {
	text, err := env.H.SystemdShow(ctx, name, "MainPID")
	if err != nil {
		return false
	}
	_, v, _ := strings.Cut(text, "MainPID=")
	pid, _ := strconv.ParseInt(strings.TrimSpace(strings.SplitN(v, "\n", 2)[0]), 10, 64)
	if pid <= 0 {
		return false
	}
	raw, err := env.Cmdline(pid)
	return err == nil && strings.Contains(string(raw), "odoo-bin")
}
