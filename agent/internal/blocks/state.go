package blocks

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
)

// State is what a state read reports about a unit or a container. Since changes whenever the
// service is started again, which is how a restart is told from "nothing happened yet".
type State struct {
	Active  bool   `json:"active"`  // running
	Settled bool   `json:"settled"` // not changing (not activating, deactivating, restarting)
	Raw     string `json:"state"`   // systemd ActiveState/SubState or the container's status, as reported
	Since   string `json:"since"`
	ID      string `json:"-"` // of the container that has the name now; not part of an output
}

func (s State) Map() map[string]any {
	return map[string]any{"active": s.Active, "settled": s.Settled, "state": s.Raw, "since": s.Since}
}

func showUnit(ctx context.Context, h Host, a map[string]any) (map[string]any, error) {
	st, err := UnitState(ctx, h, a["unit"].(string))
	return st.Map(), err
}

func inspectContainer(ctx context.Context, h Host, a map[string]any) (map[string]any, error) {
	st, err := ContainerState(ctx, h, a["container"].(string))
	m := st.Map()
	m["id"] = st.ID
	return m, err
}

// UnitState reads ActiveState, SubState and ActiveEnterTimestamp: nothing that holds a secret.
func UnitState(ctx context.Context, h Host, unit string) (State, error) {
	out, err := h.SystemdShow(ctx, unit, "ActiveState", "SubState", "ActiveEnterTimestamp")
	if err != nil {
		return State{}, err
	}
	kv := map[string]string{}
	for _, line := range strings.Split(out, "\n") {
		if k, v, ok := strings.Cut(line, "="); ok {
			kv[k] = strings.TrimSpace(v)
		}
	}
	active := kv["ActiveState"]
	if active == "" {
		return State{}, fmt.Errorf("systemd did not report a state for the unit")
	}
	return State{Active: active == "active", Settled: active == "active" || active == "inactive" || active == "failed",
		Raw: active + "/" + kv["SubState"], Since: kv["ActiveEnterTimestamp"]}, nil
}

// containerID is the ID a name has now, from the Engine's list: docker.get inspects by ID only.
func containerID(ctx context.Context, h Host, name string) (string, error) {
	status, body, err := h.DockerGet(ctx, "/containers/json?all=true")
	if err != nil {
		return "", err
	}
	var list []struct {
		Id    string
		Names []string
	}
	if status != 200 || json.Unmarshal(body, &list) != nil {
		return "", fmt.Errorf("the Docker Engine did not list its containers (%d)", status)
	}
	for _, c := range list {
		if slices.Contains(c.Names, "/"+name) {
			return c.Id, nil
		}
	}
	return "", fmt.Errorf("the container does not exist")
}

// ContainerState reads only State.Status and State.StartedAt of the inspect document: its Config.Env
// is never decoded, so a secret there cannot reach an output.
func ContainerState(ctx context.Context, h Host, name string) (State, error) {
	id, err := containerID(ctx, h, name)
	if err != nil {
		return State{}, err
	}
	status, body, err := h.DockerGet(ctx, "/containers/"+id+"/json")
	if err != nil {
		return State{}, err
	}
	if status != 200 {
		return State{}, fmt.Errorf("the Docker Engine answered %d", status)
	}
	var doc struct {
		State struct{ Status, StartedAt string }
	}
	if err := json.Unmarshal(body, &doc); err != nil || doc.State.Status == "" {
		return State{}, fmt.Errorf("the Docker Engine reply has no state")
	}
	s := doc.State.Status
	return State{Active: s == "running", Settled: s != "restarting" && s != "removing", Raw: s, Since: doc.State.StartedAt, ID: id}, nil
}
