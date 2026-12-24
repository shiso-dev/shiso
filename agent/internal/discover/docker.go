package discover

import (
	"context"
	"encoding/json"
	"strings"
)

const maxContainers = 128

// The slices of the Docker Engine documents the probes read; decoding into types (not a map)
// keeps numbers integers and everything else unread.
type dockerListed struct {
	ID     string            `json:"Id"`
	Names  []string          `json:"Names"`
	Image  string            `json:"Image"`
	State  string            `json:"State"`
	Labels map[string]string `json:"Labels"`
	Ports  []struct {
		IP          string `json:"IP"`
		PrivatePort int64  `json:"PrivatePort"`
		PublicPort  int64  `json:"PublicPort"`
		Type        string `json:"Type"`
	} `json:"Ports"`
	NetworkSettings struct {
		Networks map[string]json.RawMessage `json:"Networks"`
	} `json:"NetworkSettings"`
}

type dockerInspected struct {
	Name   string `json:"Name"`
	Config struct {
		Image      string            `json:"Image"`
		Env        []string          `json:"Env"`
		Cmd        []string          `json:"Cmd"`
		Entrypoint []string          `json:"Entrypoint"`
		Labels     map[string]string `json:"Labels"`
		WorkingDir string            `json:"WorkingDir"`
		Hostname   string            `json:"Hostname"`
	} `json:"Config"`
	HostConfig struct {
		ExtraHosts []string `json:"ExtraHosts"`
		Links      []string `json:"Links"`
	} `json:"HostConfig"`
	NetworkSettings struct {
		Networks map[string]struct {
			Aliases             []string `json:"Aliases"`
			DNSNames            []string `json:"DNSNames"`
			IPAddress           string   `json:"IPAddress"`
			IPPrefixLen         int      `json:"IPPrefixLen"`
			Gateway             string   `json:"Gateway"`
			GlobalIPv6Address   string   `json:"GlobalIPv6Address"`
			GlobalIPv6PrefixLen int      `json:"GlobalIPv6PrefixLen"`
			IPv6Gateway         string   `json:"IPv6Gateway"`
		} `json:"Networks"`
	} `json:"NetworkSettings"`
	State struct {
		Status string `json:"Status"`
	} `json:"State"`
	Mounts []struct {
		Type        string `json:"Type"`
		Source      string `json:"Source"`
		Destination string `json:"Destination"`
		Mode        string `json:"Mode"`
		RW          bool   `json:"RW"`
	} `json:"Mounts"`
}

// listContainers is GET /containers/json?all=true. A Podman socket answers the same API; it is
// reported as unsupported by name rather than half understood.
func listContainers(ctx context.Context, env Env) ([]dockerListed, outcome, bool) {
	status, body, err := env.H.DockerGet(ctx, "/version")
	if err != nil {
		return nil, classify(err, "", kindExact), false
	}
	var v struct {
		Components []struct{ Name string } `json:"Components"`
	}
	if status != 200 || json.Unmarshal(body, &v) != nil {
		return nil, outcome{status: StatusError, detail: "docker_bad_reply"}, false
	}
	for _, c := range v.Components {
		if strings.Contains(strings.ToLower(c.Name), "podman") {
			return nil, outcome{status: StatusUnsupported, detail: "podman"}, false
		}
	}
	status, body, err = env.H.DockerGet(ctx, "/containers/json?all=true")
	if err != nil {
		return nil, classify(err, "", kindExact), false
	}
	var list []dockerListed
	if status != 200 || json.Unmarshal(body, &list) != nil {
		return nil, outcome{status: StatusError, detail: "docker_bad_reply"}, false
	}
	return list, outcome{status: StatusOK}, true
}

func inspect(ctx context.Context, env Env, id string) (dockerInspected, bool) {
	var d dockerInspected
	status, body, err := env.H.DockerGet(ctx, "/containers/"+id+"/json")
	if err != nil || status != 200 || json.Unmarshal(body, &d) != nil {
		return d, false
	}
	return d, true
}

func containerName(l dockerListed) string {
	if len(l.Names) == 0 {
		return ""
	}
	return strings.TrimPrefix(l.Names[0], "/")
}
