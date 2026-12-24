package discover

import (
	"fmt"
	"regexp"
	"sort"
	"strings"
	"unicode"
)

// odooFields is D1's allow-list for odoo.conf, plus list_db (F2 expects it; it carries no secret) and
// what tells which ports a web proxy may lead to.
var odooFields = []string{"addons_path", "data_dir", "db_host", "db_port", "db_user", "db_name", "dbfilter", "list_db", "http_port", "proxy_mode",
	"gevent_port", "longpolling_port", "xmlrpc_port", "workers"}

// ParseOptions reads the [options] section of an Odoo configuration (ConfigParser rules: `key = value`,
// `#` and `;` comments, indented lines continue the value). It returns every key; callers pick fields
// with configFields and must never forward the map.
func ParseOptions(data []byte) map[string]string {
	opts := map[string]string{}
	in, last := false, ""
	for _, raw := range strings.Split(string(data), "\n") {
		line := strings.TrimRight(raw, "\r")
		trimmed := strings.TrimSpace(line)
		switch {
		case trimmed == "" || trimmed[0] == '#' || trimmed[0] == ';':
		case strings.HasPrefix(trimmed, "["):
			in, last = strings.EqualFold(trimmed, "[options]"), ""
		case !in:
		case line[0] == ' ' || line[0] == '\t':
			if last != "" {
				opts[last] += "\n" + trimmed
			}
		default:
			k, v, ok := strings.Cut(line, "=")
			if !ok {
				continue
			}
			last = strings.ToLower(strings.TrimSpace(k))
			opts[last] = strings.TrimSpace(v)
		}
	}
	return opts
}

var (
	sectionLine = regexp.MustCompile(`^\[[^\]]+\]$`)
	optionLine  = regexp.MustCompile(`^[A-Za-z0-9_.-]+[ \t]*=`)
)

// CheckOptions is an error when ParseOptions can leave out, or take for something else, what Odoo reads in [options]:
// a colon in place of the sign, options that are all indented, an option that comes twice, a [DEFAULT], whose options
// count in every section. It names the line and not what stands there, which can be a password.
func CheckOptions(data []byte) error {
	in, value, sections, seen := false, false, 0, map[string]bool{}
	for i, line := range strings.Split(string(data), "\n") {
		line = strings.TrimSuffix(line, "\r")
		trimmed := strings.TrimSpace(line)
		ok := !strings.ContainsFunc(line, func(r rune) bool { return unicode.IsControl(r) && r != '\t' })
		switch {
		case !ok || trimmed == "" || trimmed[0] == '#' || trimmed[0] == ';':
		case strings.HasPrefix(trimmed, "[DEFAULT]"): // in this spelling only
			return fmt.Errorf("line %d begins [DEFAULT], which Odoo reads as options too: move what is below it to [options]", i+1)
		case trimmed[0] == '[':
			if in, value = trimmed == "[options]", false; in {
				sections++
			}
			ok = line[0] == '[' && sectionLine.MatchString(trimmed) && sections < 2 && (in || !strings.EqualFold(trimmed, "[options]"))
		case !in:
		case line[0] == ' ' || line[0] == '\t':
			ok = value // it goes on with the option above it
		default:
			key := strings.ToLower(strings.TrimRight(strings.TrimSuffix(optionLine.FindString(line), "="), " \t"))
			ok, value = key != "" && !seen[key], true
			seen[key] = true
		}
		if !ok {
			return fmt.Errorf("line %d cannot be read for certain: write each option of [options] once, as name = value, from the start of the line", i+1)
		}
	}
	return nil
}

// configFields is what leaves the host from a configuration: the allow-listed fields (addons_path as
// a list), and every secret-named key as {"present": <non-empty>}. Values are trimmed to 512 bytes.
func configFields(opts map[string]string) (fields M, addons []string, secrets M) {
	fields, secrets = M{}, M{}
	for _, k := range odooFields {
		v, ok := opts[k]
		if !ok {
			continue
		}
		if k == "addons_path" {
			for _, p := range strings.Split(v, ",") {
				if p = strings.TrimSpace(p); p != "" && len(addons) < 32 {
					addons = append(addons, p)
				}
			}
			fields[k] = anys(addons, 32)
			continue
		}
		fields[k] = trim(v, 512)
	}
	keys := make([]string, 0, len(opts))
	for k := range opts {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		if secretName.MatchString(k) && len(secrets) < 32 {
			secrets[trim(k, 64)] = present(opts[k] != "")
		}
	}
	return fields, addons, secrets
}
