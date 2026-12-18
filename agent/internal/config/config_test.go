package config

import (
	"os"
	"path/filepath"
	"testing"
)

func TestParse(t *testing.T) {
	good := `# SHISO agent
platform_url = "https://shiso.example.com"   # no path
key_path = "/tmp/k"
`
	c, err := Parse(good)
	if err != nil {
		t.Fatal(err)
	}
	want := Config{PlatformURL: "https://shiso.example.com", KeyPath: "/tmp/k", StateDir: defaultStateDir, AutoUpdate: true, ProbeTargets: DefaultProbeTargets}
	if c != want {
		t.Fatalf("got %+v, want %+v", c, want)
	}
	if c, err = Parse(`platform_url = "http://127.0.0.1:8000/"`); err != nil || c.PlatformURL != "http://127.0.0.1:8000" {
		t.Fatalf("loopback http: %+v %v", c, err)
	}
	if c, _ = Parse("platform_url = \"https://a.b\"\nprobe_targets_path = \"/x/targets\""); c.ProbeTargets != "/x/targets" {
		t.Fatalf("probe_targets_path %q", c.ProbeTargets)
	}
	// The key lives in the state directory unless told otherwise.
	if c, _ = Parse("platform_url = \"https://a.b\"\nstate_dir = \"/srv/s\""); c.KeyPath != "/srv/s/agent.key" {
		t.Fatalf("default key path %q", c.KeyPath)
	}
	for name, in := range map[string]string{
		"missing url":     `state_dir = "/x"`,
		"plain http":      `platform_url = "http://shiso.example.com"`,
		"url with path":   `platform_url = "https://shiso.example.com/prefix"`,
		"unknown key":     "platform_url = \"https://a.b\"\nsurprise = \"1\"",
		"agent_id moved":  "platform_url = \"https://a.b\"\nagent_id = \"x\"", // enrolment keeps it in the state directory
		"not a string":    "platform_url = 5",
		"bare words":      "platform_url https://a.b",
		"auto_update yes": "platform_url = \"https://a.b\"\nauto_update = \"yes\"",
	} {
		if _, err := Parse(in); err == nil {
			t.Errorf("%s: Parse must fail", name)
		}
	}
}

func TestResolveCreatesOrChecksTheConfig(t *testing.T) {
	path := filepath.Join(t.TempDir(), "etc", "agent.toml")
	c, err := Resolve(path, "https://shiso.example.com/")
	if err != nil || c.PlatformURL != "https://shiso.example.com" {
		t.Fatalf("create: %+v %v", c, err)
	}
	if got, err := Load(path); err != nil || got.PlatformURL != c.PlatformURL {
		t.Fatalf("written file does not load: %+v %v", got, err)
	}
	if _, err := Resolve(path, "https://shiso.example.com"); err != nil {
		t.Fatalf("same URL must be accepted: %v", err)
	}
	if _, err := Resolve(path, "https://other.example.com"); err == nil {
		t.Fatal("a URL that differs from the config must be refused")
	}
	if got, err := Resolve(path, ""); err != nil || got.PlatformURL != c.PlatformURL {
		t.Fatalf("no URL means the config: %+v %v", got, err)
	}
	if _, err := Resolve(filepath.Join(t.TempDir(), "missing.toml"), ""); !os.IsNotExist(err) {
		t.Fatalf("no URL and no file must fail with not-exist, got %v", err)
	}
	if _, err := Resolve(filepath.Join(t.TempDir(), "x.toml"), "http://shiso.example.com"); err == nil {
		t.Fatal("plain http to a non-loopback host must be refused")
	}
}

func TestAutoUpdateIsOnUnlessTurnedOff(t *testing.T) {
	if c, err := Parse(`platform_url = "https://a.b"`); err != nil || !c.AutoUpdate {
		t.Fatalf("default: %+v %v", c, err)
	}
	if c, err := Parse("platform_url = \"https://a.b\"\nauto_update = \"off\""); err != nil || c.AutoUpdate {
		t.Fatalf("off: %+v %v", c, err)
	}
	if c, err := Parse("platform_url = \"https://a.b\"\nauto_update = \"on\""); err != nil || !c.AutoUpdate {
		t.Fatalf("on: %+v %v", c, err)
	}
}
