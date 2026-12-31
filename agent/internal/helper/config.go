package helper

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
)

// Config is /etc/shiso-agent/helper.toml, the helper's allow-list. The file is real TOML in the
// subset decision 0031 describes: one `key = "string"` or `key = ["a", "b"]` per line, # comments.
type Config struct {
	AllowPaths   []string // glob patterns (filepath.Match) the canonical file path must match
	DockerSocket string
	AgentUser    string // the only user the helper serves

	// Service control: exact unit names and container names that may be restarted, started
	// and stopped. Default none.
	AllowUnits, AllowContainers []string

	// Log reading: exact units and container names whose log may be read (default none; being
	// here allows no control), and the log file patterns.
	AllowLogUnits, AllowLogContainers []string
	AllowLogPaths                     []string
}

// DefaultAllowPaths is also written by platform/fleet/agents/scripts/install.sh (a test keeps the two equal). The
// sites-available and letsencrypt/archive patterns are the canonical targets of the links in
// sites-enabled and letsencrypt/live, which is what the allow-list judges. privkey*.pem matches nothing.
var DefaultAllowPaths = []string{
	"/etc/odoo*/*.conf", "/etc/systemd/system/*.service", "/lib/systemd/system/*.service",
	"/etc/nginx/sites-enabled/*", "/etc/nginx/sites-available/*", "/etc/nginx/conf.d/*.conf", "/etc/caddy/Caddyfile",
	"/etc/letsencrypt/live/*/cert.pem", "/etc/letsencrypt/archive/*/cert[0-9]*.pem", "/etc/cron.d/*", "/etc/crontab",
	// What a stock Nginx includes: without these SHISO cannot tell that it knows every site.
	"/etc/nginx/nginx.conf", "/etc/nginx/mime.types", "/etc/nginx/proxy_params", "/etc/nginx/snippets/*.conf",
	"/etc/nginx/modules-enabled/*.conf", "/usr/share/nginx/modules-available/*.conf", "/etc/letsencrypt/options-ssl-nginx.conf",
}

var (
	lineRe  = regexp.MustCompile(`^([a-z_]+)\s*=\s*(.+?)\s*(?:#.*)?$`)
	strRe   = regexp.MustCompile(`^"([^"\\]*)"$`)
	itemRe  = regexp.MustCompile(`"([^"\\]*)"`)
	arrayRe = regexp.MustCompile(`^\[\s*(?:"[^"\\]*"\s*(?:,\s*"[^"\\]*"\s*)*,?\s*)?\]$`)
	userRe  = regexp.MustCompile(`^[a-z_][a-z0-9_-]{0,31}$`)
)

// DefaultAllowLogPaths are the log files file.tail may read: the standard Debian and Ubuntu layouts of
// PostgreSQL, Nginx, Caddy and Traefik. Only file.tail uses them; file.read does not. Key and
// credential files are refused by name whatever a pattern says (logs.go).
var DefaultAllowLogPaths = []string{
	"/var/log/postgresql/*.log", "/var/log/postgresql/*.log.1", "/var/log/nginx/*.log", "/var/log/nginx/*.log.1",
	"/var/log/caddy/*.log", "/var/log/caddy/*.log.1", "/var/log/traefik/*.log", "/var/log/traefik/*.log.1",
}

func defaults() Config {
	return Config{AllowPaths: DefaultAllowPaths, AllowLogPaths: DefaultAllowLogPaths, DockerSocket: DefaultDocker, AgentUser: "shiso-agent"}
}

// LoadConfig reads the file after checking, on the opened descriptor, that it is a regular file
// owned by root that nobody else can write: whoever edits the allow-list controls what root reads.
// A missing file means the defaults.
func LoadConfig(path string) (Config, error) {
	f, err := os.Open(path)
	if os.IsNotExist(err) {
		return defaults(), nil
	}
	if err != nil {
		return Config{}, err
	}
	defer f.Close()
	fi, err := f.Stat()
	if err != nil {
		return Config{}, err
	}
	st, ok := fi.Sys().(*syscall.Stat_t)
	if !ok || !fi.Mode().IsRegular() || st.Uid != 0 || fi.Mode().Perm()&0o022 != 0 {
		return Config{}, fmt.Errorf("%s must be a regular file owned by root and not writable by group or others", path)
	}
	text, err := io.ReadAll(io.LimitReader(f, 64<<10+1))
	if err != nil || len(text) > 64<<10 {
		return Config{}, fmt.Errorf("%s: cannot read it, or it is larger than 64 KiB", path)
	}
	c, err := ParseConfig(string(text))
	if err != nil {
		return Config{}, fmt.Errorf("%s: %w", path, err)
	}
	return c, nil
}

// ParseConfig parses the text; keys left out keep their defaults.
func ParseConfig(text string) (Config, error) {
	c := defaults()
	seen := map[string]bool{}
	for i, line := range strings.Split(text, "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		m := lineRe.FindStringSubmatch(line)
		if m == nil {
			return Config{}, fmt.Errorf("line %d: not a `key = value` line", i+1)
		}
		key, value := m[1], m[2]
		if seen[key] {
			return Config{}, fmt.Errorf("line %d: %s given twice", i+1, key)
		}
		seen[key] = true
		switch key {
		case "allow_paths", "allow_log_paths":
			if !arrayRe.MatchString(value) {
				return Config{}, fmt.Errorf("line %d: %s is a one-line array of strings", i+1, key)
			}
			var patterns []string
			for _, it := range itemRe.FindAllStringSubmatch(value, -1) {
				if err := checkPattern(it[1]); err != nil {
					return Config{}, fmt.Errorf("line %d: %w", i+1, err)
				}
				patterns = append(patterns, it[1])
			}
			if key == "allow_paths" {
				c.AllowPaths = patterns
			} else {
				c.AllowLogPaths = patterns
			}
		case "allow_units", "allow_containers", "allow_log_units", "allow_log_containers":
			items, err := exactList(key, value)
			if err != nil {
				return Config{}, fmt.Errorf("line %d: %w", i+1, err)
			}
			switch key {
			case "allow_units":
				c.AllowUnits = items
			case "allow_log_units":
				c.AllowLogUnits = items
			case "allow_log_containers":
				c.AllowLogContainers = items
			default:
				c.AllowContainers = items
			}
		case "docker_socket", "agent_user":
			s := strRe.FindStringSubmatch(value)
			if s == nil {
				return Config{}, fmt.Errorf("line %d: %s is a string", i+1, key)
			}
			if key == "docker_socket" {
				if !filepath.IsAbs(s[1]) || filepath.Clean(s[1]) != s[1] {
					return Config{}, fmt.Errorf("line %d: docker_socket must be a clean absolute path", i+1)
				}
				c.DockerSocket = s[1]
			} else {
				if !userRe.MatchString(s[1]) {
					return Config{}, fmt.Errorf("line %d: agent_user is not a user name", i+1)
				}
				c.AgentUser = s[1]
			}
		default:
			return Config{}, fmt.Errorf("line %d: unknown key %s", i+1, strconv.Quote(key))
		}
	}
	return c, nil
}

// checkPattern: absolute, already clean (so no `..`), and a valid glob.
func checkPattern(p string) error {
	if !filepath.IsAbs(p) || filepath.Clean(p) != p {
		return fmt.Errorf("pattern %q must be a clean absolute path", p)
	}
	if _, err := filepath.Match(p, "/"); err != nil {
		return fmt.Errorf("pattern %q: %w", p, err)
	}
	return nil
}

// expandPatterns adds, for each pattern, the same pattern with its literal leading directories
// resolved. The canonical path of /lib/systemd/system/ssh.service is /usr/lib/systemd/system/... on a
// merged-/usr system (Debian 12, Ubuntu 24.04), where /lib is a link; without this the default
// allow-list could read none of the vendor unit files. Only the part before the first glob
// character is resolved, once, at start-up, from the root-owned config; a file's own links are
// still resolved and matched on every request.
func expandPatterns(patterns []string) []string {
	out := append([]string(nil), patterns...)
	for _, p := range patterns {
		cut := strings.IndexAny(p, `*?[\`)
		if cut < 0 {
			cut = len(p)
		}
		dir := p[:strings.LastIndex(p[:cut], "/")+1]
		if dir == "" || dir == "/" {
			continue
		}
		if real, err := filepath.EvalSymlinks(dir); err == nil && real != filepath.Clean(dir) {
			out = append(out, filepath.Join(real, p[len(dir):]))
		}
	}
	return out
}

// exactList reads the unit and container lists: a one-line array of exact names, never a
// pattern. A unit on the refusal list stops the helper at start, even though it is also refused
// again on every request.
func exactList(key, value string) ([]string, error) {
	if !arrayRe.MatchString(value) {
		return nil, fmt.Errorf("%s is a one-line array of strings", key)
	}
	var out []string
	for _, it := range itemRe.FindAllStringSubmatch(value, -1) {
		switch {
		case (key == "allow_units" || key == "allow_log_units") && !checkUnitName(it[1]):
			return nil, fmt.Errorf("%s: %q is not an exact unit name ending in .service", key, it[1])
		case key == "allow_units" && unitRefused(it[1]):
			return nil, fmt.Errorf("%s: %q is on the helper's refusal list", key, it[1])
		case (key == "allow_containers" || key == "allow_log_containers") && !ValidContainerName(it[1]):
			return nil, fmt.Errorf("%s: %q is not an exact container name", key, it[1])
		}
		out = append(out, it[1])
	}
	return out, nil
}

// EditUnits puts a unit into allow_units and allow_log_units of helper.toml's text, or takes it out, and
// leaves everything else as it is. It answers an error for a text the helper would not start with.
func EditUnits(text, unit string, allow bool) (string, error) {
	return edit(text, []string{"allow_units", "allow_log_units"}, nil, unit, allow)
}

// EditList is EditUnits for one of the two lists: "allow_units" or "allow_log_units".
func EditList(text, key, unit string, allow bool) (string, error) {
	return edit(text, []string{key}, nil, unit, allow)
}

// AllowPath adds a pattern to allow_paths in helper.toml's text. Without that key the defaults count, and
// writing the key ends that: they are written with it.
func AllowPath(text, pattern string) (string, error) {
	return edit(text, []string{"allow_paths"}, DefaultAllowPaths, pattern, true)
}

func edit(text string, keys, defaults []string, item string, allow bool) (string, error) {
	if _, err := ParseConfig(text); err != nil {
		return "", err
	}
	for _, key := range keys {
		lines, found := strings.Split(text, "\n"), false
		for i, line := range lines {
			m := lineRe.FindStringSubmatchIndex(line)
			if m == nil || line[m[2]:m[3]] != key {
				continue
			}
			found = true
			var items []string
			for _, it := range itemRe.FindAllStringSubmatch(line[m[4]:m[5]], -1) {
				if it[1] != item {
					items = append(items, it[1])
				}
			}
			if listed := strings.Contains(line[m[4]:m[5]], strconv.Quote(item)); listed != allow {
				if allow {
					items = append(items, item)
				}
				lines[i] = line[:m[4]] + stringArray(items) + line[m[5]:]
			}
		}
		text = strings.Join(lines, "\n")
		if !found && allow {
			text = strings.TrimLeft(strings.TrimRight(text, "\n")+"\n", "\n") + key + " = " + stringArray(append(slices.Clone(defaults), item)) + "\n"
		}
	}
	_, err := ParseConfig(text)
	return text, err
}

func stringArray(items []string) string {
	quoted := make([]string, len(items))
	for i, it := range items {
		quoted[i] = strconv.Quote(it)
	}
	return "[" + strings.Join(quoted, ", ") + "]"
}
