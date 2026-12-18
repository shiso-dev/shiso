// Package config reads /etc/shiso-agent/agent.toml. The file is real TOML, restricted to flat
// `key = "string"` lines and # comments, which is all three settings need (decision 0028). The
// agent ID is not in it: enrolment stores that in the state directory (package state).
package config

import (
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
)

const (
	DefaultPath         = "/etc/shiso-agent/agent.toml"
	defaultStateDir     = "/var/lib/shiso-agent"
	DefaultProbeTargets = "/etc/shiso-agent/probe-targets"
)

type Config struct {
	PlatformURL          string // https://host[:port], no path (the signed request target must reach Django unchanged)
	KeyPath              string // default: agent.key in StateDir, so a hardened unit needs to write only there
	StateDir             string
	AutoUpdate           bool   // auto_update = "on" (default) | "off": whether the agent checks for and stages releases
	ProbeTargets         string // probe_targets_path: the host's own list of probe targets (package sample)
	ShutdownGraceSeconds int    // shutdown_grace_seconds: shortens the stop grace for running effects; 0 = the longest task timeout
}

var lineRe = regexp.MustCompile(`^([a-z_]+)\s*=\s*"([^"\\]*)"\s*(#.*)?$`)

func Load(path string) (Config, error) {
	text, err := os.ReadFile(path)
	if err != nil {
		return Config{}, err
	}
	c, err := Parse(string(text))
	if err != nil {
		return Config{}, fmt.Errorf("%s: %w", path, err)
	}
	return c, nil
}

// Resolve is Load for `enroll`, which may be given the platform URL on the command line. With no
// URL it is Load. With one, a config file that exists must agree with it, and a missing file is
// created (mode 0644; it holds nothing secret) so that `run` finds the same URL afterwards.
func Resolve(path, platformURL string) (Config, error) {
	c, err := Load(path)
	if platformURL == "" {
		return c, err
	}
	want, perr := Parse(fmt.Sprintf("platform_url = %q", platformURL))
	if perr != nil {
		return Config{}, perr
	}
	switch {
	case err == nil && c.PlatformURL != want.PlatformURL:
		return Config{}, fmt.Errorf("--url %s differs from platform_url %s in %s", want.PlatformURL, c.PlatformURL, path)
	case err == nil:
		return c, nil
	case !errors.Is(err, os.ErrNotExist):
		return Config{}, err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return Config{}, err
	}
	if err := os.WriteFile(path, []byte(fmt.Sprintf("platform_url = %q\n", want.PlatformURL)), 0o644); err != nil {
		return Config{}, err
	}
	return want, nil
}

func Parse(text string) (Config, error) {
	c := Config{StateDir: defaultStateDir, AutoUpdate: true, ProbeTargets: DefaultProbeTargets}
	for n, line := range strings.Split(text, "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		m := lineRe.FindStringSubmatch(line)
		if m == nil {
			return Config{}, fmt.Errorf("line %d: expected key = \"value\"", n+1)
		}
		switch m[1] {
		case "platform_url":
			c.PlatformURL = m[2]
		case "key_path":
			c.KeyPath = m[2]
		case "auto_update":
			switch m[2] {
			case "on", "off":
				c.AutoUpdate = m[2] == "on"
			default:
				return Config{}, fmt.Errorf("line %d: auto_update must be \"on\" or \"off\"", n+1)
			}
		case "state_dir":
			c.StateDir = m[2]
		case "shutdown_grace_seconds":
			secs, err := strconv.Atoi(m[2])
			if err != nil || secs <= 0 {
				return Config{}, fmt.Errorf("line %d: shutdown_grace_seconds must be a positive whole number", n+1)
			}
			c.ShutdownGraceSeconds = secs
		case "probe_targets_path":
			c.ProbeTargets = m[2]
		default:
			return Config{}, fmt.Errorf("line %d: unknown key %q", n+1, m[1])
		}
	}
	if c.KeyPath == "" {
		c.KeyPath = filepath.Join(c.StateDir, "agent.key")
	}
	u, err := url.Parse(c.PlatformURL)
	switch {
	case err != nil || u.Host == "":
		return Config{}, fmt.Errorf("platform_url %q is not a URL", c.PlatformURL)
	case u.Path != "" && u.Path != "/" || u.RawQuery != "" || u.User != nil:
		return Config{}, fmt.Errorf("platform_url must be scheme://host[:port] only")
	case u.Scheme != "https" && !(u.Scheme == "http" && isLoopback(u.Hostname())):
		return Config{}, fmt.Errorf("platform_url must be https (plain http only for localhost development)")
	}
	c.PlatformURL = strings.TrimSuffix(c.PlatformURL, "/")
	return c, nil
}

func isLoopback(host string) bool {
	return host == "localhost" || host == "127.0.0.1" || host == "::1"
}
