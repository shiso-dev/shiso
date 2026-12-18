package sample

import (
	"context"
	"encoding/json"
	"strconv"
	"strings"
)

// Helper is the part of the privileged read-only helper the service probes use: the existing
// `systemd.show` and `docker.get` requests, never a new one. Only state, restart count and memory
// are asked for; no environment, command line or log.
type Helper interface {
	SystemdShow(ctx context.Context, unit string, properties ...string) (string, error)
	DockerGet(ctx context.Context, path string) (int, []byte, error)
}

// UnitProbe reads a systemd service: state (1 active), restarts, memory.
func UnitProbe(ctx context.Context, h Helper, p Probe) Result {
	ctx, cancel := context.WithTimeout(ctx, ProbeTimeout)
	defer cancel()
	out, err := h.SystemdShow(ctx, p.Target, "ActiveState", "NRestarts", "MemoryCurrent")
	if err != nil {
		return Result{"state": 0}
	}
	props := map[string]string{}
	for _, line := range strings.Split(out, "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			props[k] = strings.TrimSpace(v)
		}
	}
	res := Result{"state": b2i(props["ActiveState"] == "active")}
	if n, err := strconv.ParseInt(props["NRestarts"], 10, 64); err == nil && n >= 0 {
		res["restarts"] = n
	}
	if n, err := strconv.ParseInt(props["MemoryCurrent"], 10, 64); err == nil && n >= 0 { // "[not set]" is skipped
		res["memory_bytes"] = n
	}
	return res
}

// ContainerProbe reads a container's state (1 running) and restart count from its inspect JSON.
func ContainerProbe(ctx context.Context, h Helper, p Probe) Result {
	ctx, cancel := context.WithTimeout(ctx, ProbeTimeout)
	defer cancel()
	status, body, err := h.DockerGet(ctx, "/containers/"+p.Target+"/json")
	if err != nil || status != 200 {
		return Result{"state": 0}
	}
	var info struct {
		State struct {
			Running bool
		}
		RestartCount int64
	}
	if json.Unmarshal(body, &info) != nil {
		return Result{"state": 0}
	}
	res := Result{"state": b2i(info.State.Running)}
	if info.RestartCount >= 0 {
		res["restarts"] = info.RestartCount
	}
	return res
}
