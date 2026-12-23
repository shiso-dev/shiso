package helper

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

func TestConfigDefaultsAndParsing(t *testing.T) {
	c, err := ParseConfig("# nothing set\n")
	if err != nil || strings.Join(c.AllowPaths, " ") != strings.Join(DefaultAllowPaths, " ") ||
		c.DockerSocket != DefaultDocker || c.AgentUser != "shiso-agent" {
		t.Fatalf("defaults: %+v %v", c, err)
	}
	c, err = ParseConfig(`allow_paths = ["/etc/odoo*/*.conf", "/srv/odoo/conf/*.conf"]  # two
docker_socket = "/run/docker.sock"
agent_user = "svc-agent"
`)
	if err != nil || len(c.AllowPaths) != 2 || c.AllowPaths[1] != "/srv/odoo/conf/*.conf" ||
		c.DockerSocket != "/run/docker.sock" || c.AgentUser != "svc-agent" {
		t.Fatalf("parsed: %+v %v", c, err)
	}
	if c, err = ParseConfig(`allow_paths = []`); err != nil || len(c.AllowPaths) != 0 {
		t.Fatalf("an empty list allows nothing: %+v %v", c, err)
	}
}

func TestConfigRefusesWhatItDoesNotUnderstand(t *testing.T) {
	for _, text := range []string{
		`allow_paths = ["etc/odoo/*.conf"]`,                                  // relative
		`allow_paths = ["/etc/odoo/../shadow"]`,                              // not clean
		`allow_paths = ["/etc/odoo/[.conf"]`,                                 // bad glob
		`allow_paths = ["/etc/a/*.conf",]x`,                                  // junk after the array
		`allow_paths = "/etc/odoo/*.conf"`,                                   // not an array
		`allow_paths = ["/a/*.conf"]` + "\n" + `allow_paths = ["/b/*.conf"]`, // twice
		`allow_path = ["/a/*.conf"]`,                                         // unknown key
		`docker_socket = "docker.sock"`,
		`agent_user = "Root User"`,
		`agent_user = 7`,
		`[section]`,
		`allow_paths = ["/a\\b"]`,
	} {
		if _, err := ParseConfig(text); err == nil {
			t.Errorf("accepted %q", text)
		}
	}
}

func TestLoadConfigChecksTheFilesOwnerAndMode(t *testing.T) {
	dir := t.TempDir()
	if c, err := LoadConfig(filepath.Join(dir, "missing.toml")); err != nil || c.AgentUser != "shiso-agent" {
		t.Fatalf("a missing file means the defaults: %+v %v", c, err)
	}
	p := filepath.Join(dir, "helper.toml")
	os.WriteFile(p, []byte(`agent_user = "x"`), 0o644)
	if os.Geteuid() != 0 {
		if _, err := LoadConfig(p); err == nil {
			t.Fatal("a file not owned by root was accepted")
		}
		return
	}
	if c, err := LoadConfig(p); err != nil || c.AgentUser != "x" {
		t.Fatalf("root-owned 0644: %+v %v", c, err)
	}
	os.Chmod(p, 0o664)
	if _, err := LoadConfig(p); err == nil {
		t.Fatal("a group-writable file was accepted")
	}
}

// install.sh writes the default allow-list as text; it must stay the list the helper uses when the
// file is missing.
func TestInstallScriptWritesTheDefaultAllowList(t *testing.T) {
	script, err := os.ReadFile("../../../platform/fleet/agents/scripts/install.sh")
	if err != nil {
		t.Skip("install.sh is not next to the module")
	}
	m := regexp.MustCompile(`(?m)^allow_paths = .*$`).Find(script)
	c, err := ParseConfig(string(m))
	if err != nil || strings.Join(c.AllowPaths, " ") != strings.Join(DefaultAllowPaths, " ") {
		t.Fatalf("install.sh default %q differs from DefaultAllowPaths (%v)", m, err)
	}
}

// `job allow` changes its own unit in the two lists and not one byte more, and what it writes is a file
// this helper and an older one can read.
func TestEditingTheUnitLists(t *testing.T) {
	const unit = "shiso-job-backup-acme.service"
	before := "# mine\nallow_paths = [\"/etc/x/*.conf\"]\nallow_units = [ \"odoo.service\" ] # adopted\n\nagent_user = \"shiso-agent\""
	after, err := EditUnits(before, unit, true)
	if err != nil {
		t.Fatal(err)
	}
	want := "# mine\nallow_paths = [\"/etc/x/*.conf\"]\nallow_units = [\"odoo.service\", \"" + unit + "\"] # adopted\n\nagent_user = \"shiso-agent\"\nallow_log_units = [\"" + unit + "\"]\n"
	if after != want {
		t.Errorf("got\n%s\nwant\n%s", after, want)
	}
	if twice, err := EditUnits(after, unit, true); err != nil || twice != after {
		t.Errorf("twice: %v\n%s", err, twice)
	}
	c, err := ParseConfig(after)
	if err != nil || len(c.AllowUnits) != 2 || len(c.AllowLogUnits) != 1 {
		t.Errorf("%+v %v", c, err)
	}
	gone, err := EditUnits(after, unit, false)
	if want := strings.Replace(strings.Replace(after, ", \""+unit+"\"", "", 1), "[\""+unit+"\"]", "[]", 1); err != nil || gone != want {
		t.Errorf("removed: %v\n%s", err, gone)
	}
	if _, err := EditUnits("allow_units = [\"sshd.service\"]\n", unit, true); err == nil {
		t.Error("a file the helper does not start with was changed")
	}
}
