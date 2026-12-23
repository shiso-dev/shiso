package jobs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
)

// container is what the rules need of Docker's answer; everything else in it, such as the passwords in its
// environment, is dropped.
type container struct {
	Name   string
	Config struct {
		User   string
		Labels map[string]string
	}
	HostConfig struct {
		Privileged          bool
		CapAdd              []string
		Devices             []any
		DeviceRequests      []any
		DeviceCgroupRules   []string
		PidMode, UsernsMode string
	}
	Mounts []struct {
		Source string
		RW     bool
	}
}

func (c container) name() string { return strings.TrimPrefix(c.Name, "/") }

// equalToRoot is an error when code in the container could take over the server.
func (c container) equalToRoot() error {
	user, _, _ := strings.Cut(c.Config.User, ":")
	if user == "root" || strings.Trim(user, "0") == "" {
		return fmt.Errorf("%s runs as root", c.name())
	}
	h := c.HostConfig
	if h.Privileged {
		return fmt.Errorf("%s is privileged", c.name())
	}
	for _, added := range h.CapAdd {
		if strings.TrimPrefix(strings.ToUpper(added), "CAP_") != "NET_BIND_SERVICE" {
			return fmt.Errorf("%s has the added right %s (CapAdd)", c.name(), added)
		}
	}
	if len(h.Devices)+len(h.DeviceRequests)+len(h.DeviceCgroupRules) > 0 {
		return fmt.Errorf("%s has a device of the server", c.name())
	}
	if h.PidMode == "host" {
		return fmt.Errorf("%s sees the processes of the server (PidMode)", c.name())
	}
	if h.UsernsMode == "host" {
		return fmt.Errorf("%s has the users of the server (UsernsMode)", c.name())
	}
	return c.mountsRoot()
}

func (c container) mountsRoot() error {
	compose := strings.Split(c.Config.Labels["com.docker.compose.project.config_files"], ",")
	compose = append(compose, c.Config.Labels["com.docker.compose.project.working_dir"])
	for _, m := range c.Mounts {
		if m.Source == "" { // memory, not a folder of the server
			continue
		}
		within := func(path string) bool {
			return path == m.Source || m.Source == "/" || strings.HasPrefix(path, m.Source+"/")
		}
		for _, socket := range []string{"/run/docker.sock", "/var/run/docker.sock", "/run/containerd/containerd.sock"} {
			if within(socket) {
				return fmt.Errorf("%s has the Docker socket (it mounts %s)", c.name(), m.Source)
			}
		}
		if !m.RW {
			continue
		}
		bad := inside(m.Source, "/opt/shiso") || within("/etc") || within("/opt/shiso")
		for _, path := range compose {
			bad = bad || path != "" && within(path)
		}
		for _, path := range []string{"/etc/cron.d", "/etc/cron.daily", "/etc/cron.hourly", "/etc/cron.weekly", "/etc/cron.monthly", "/etc/crontab", "/etc/systemd", "/etc/ssh", "/etc/sudoers", "/etc/sudoers.d", "/etc/shadow", "/etc/passwd", "/etc/shiso-agent"} {
			bad = bad || inside(m.Source, path)
		}
		if bad {
			return fmt.Errorf("%s mounts %s and can write there", c.name(), m.Source)
		}
	}
	return nil
}

// sharedWith names the containers that see the same files, when one of the two can write them. Equal user numbers
// alone do not count: the official images all have the same one.
func (c container) sharedWith(all []container) (shared []string) {
	for _, other := range all {
		if other.Name == c.Name {
			continue
		}
		for _, m := range c.Mounts {
			for _, n := range other.Mounts {
				if m.Source != "" && n.Source != "" && (m.RW || n.RW) && (inside(m.Source, n.Source) || inside(n.Source, m.Source)) {
					shared = append(shared, fmt.Sprintf("%s mounts %s too", other.name(), n.Source))
				}
			}
		}
	}
	return shared
}

// judgeContainer applies the rules to a container. It always ends with an error, because this version of the
// command cannot prepare one.
func (s server) judgeContainer(ctx context.Context, name string, acceptRules bool) error {
	ids, err := s.run(ctx, 0, "docker", "container", "ls", "-aq", "--no-trunc")
	if err != nil {
		return errors.New("the Docker of this server does not answer")
	}
	text, err := s.run(ctx, 0, "docker", append([]string{"container", "inspect", "--"}, strings.Fields(ids)...)...)
	var all []container
	if err != nil || json.Unmarshal([]byte(text), &all) != nil {
		return errors.New("the Docker of this server does not say what its containers are") // its own text can hold their environment
	}
	for _, c := range all {
		if c.name() != name {
			continue
		}
		if err := c.equalToRoot(); err != nil {
			return err
		}
		if shared := c.sharedWith(all); acceptRules && len(shared) > 0 {
			return fmt.Errorf("--accept-rules: the code of this environment can reach another one, so it always needs a person: %s", strings.Join(shared, "; "))
		}
		return fmt.Errorf("%s keeps the rules, but this version of the agent cannot prepare a container yet: nothing was changed", name)
	}
	return fmt.Errorf("there is no container %s", name)
}
