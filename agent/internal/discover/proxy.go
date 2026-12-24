package discover

import (
	"regexp"
	"sort"
	"strings"
)

// nginxDirective is one directive of an Nginx configuration: a name, its arguments and, for a
// block, its children.
type nginxDirective struct {
	name  string
	args  []string
	block []nginxDirective

	included []nginxFile // of an include: what was read
	missed   bool        // of an include: something was not
}

const maxNginxDepth = 16

// parseNginx is a tolerant tokenizer for the Nginx configuration language: words, quoted strings,
// `;`, `{`, `}` and `#` comments. Anything it cannot place is skipped; it never fails and never
// echoes the text.
func parseNginx(data []byte) []nginxDirective {
	ds, _ := parseNginxFile(data)
	return ds
}

// parseNginxFile also says whether everything had its place.
func parseNginxFile(data []byte) ([]nginxDirective, bool) {
	whole := true
	var (
		stack   [][]nginxDirective // children collected at each open level
		heads   []nginxDirective   // the block-owning directive of each open level
		words   []string
		current []nginxDirective
	)
	flush := func() {
		if len(words) > 0 {
			current = append(current, nginxDirective{name: words[0], args: append([]string{}, words[1:]...)})
		}
		words = nil
	}
	s := string(data)
	for i := 0; i < len(s); {
		c := s[i]
		switch {
		case c == ' ' || c == '\t' || c == '\r' || c == '\n':
			i++
		case c == '#':
			for i < len(s) && s[i] != '\n' {
				i++
			}
		case c == ';':
			flush()
			i++
		case c == '{':
			if len(stack) < maxNginxDepth {
				head := nginxDirective{}
				if len(words) > 0 {
					head = nginxDirective{name: words[0], args: append([]string{}, words[1:]...)}
				}
				heads = append(heads, head)
				stack = append(stack, current)
				current = []nginxDirective{} // an empty block is a block
			} else {
				whole = false
			}
			words = nil
			i++
		case c == '}':
			n := len(stack)
			whole = whole && n > 0 && len(words) == 0
			words = nil
			if n > 0 {
				head := heads[n-1]
				head.block = current
				current, stack, heads = append(stack[n-1], head), stack[:n-1], heads[:n-1]
			}
			i++
		case c == '"' || c == '\'':
			j := i + 1
			for j < len(s) && s[j] != c {
				if s[j] == '\\' {
					j++
				}
				j++
			}
			if j >= len(s) {
				j, whole = len(s), false
			}
			words = append(words, s[i+1:j])
			i = j + 1
		default:
			j := i
			for j < len(s) && !strings.ContainsRune(" \t\r\n;{}", rune(s[j])) {
				j++
			}
			words = append(words, s[i:j])
			i = j
		}
	}
	whole = whole && len(stack) == 0 && len(words) == 0
	for len(stack) > 0 { // unbalanced: keep what was read
		n := len(stack)
		head := heads[n-1]
		head.block = current
		current, stack, heads = append(stack[n-1], head), stack[:n-1], heads[:n-1]
	}
	return current, whole
}

// nginxServers returns one entry per `server` block, wherever it sits (inside http, for example):
// the fields D1 allows and nothing else (never ssl_certificate_key).
func nginxServers(ds []nginxDirective) []M {
	var out []M
	for _, d := range serverBlocks(ds) {
		out = append(out, M{
			"server_names":    anys(collect(d.block, "server_name", true), 16),
			"listen":          anys(collect(d.block, "listen", false), 16),
			"proxy_pass":      passTargets(collect(d.block, "proxy_pass", false)),
			"ssl_certificate": anys(collect(d.block, "ssl_certificate", false), 8),
		})
	}
	return out
}

// userInfoRe fits a user name before the host, also with a password that has a slash in it.
var userInfoRe = regexp.MustCompile(`^((?:[a-zA-Z][a-zA-Z0-9+.-]*://)?)(?:[^/?]*|[^/?:]*:.*)@`)

// passTargets are the targets of a proxy as written, without a user name, a password or a token.
func passTargets(targets []string) []any {
	out := make([]string, len(targets))
	for i, t := range targets {
		t = userInfoRe.ReplaceAllString(t, "${1}[redacted]@")
		host := len(schemeRe.FindString(t)) // RedactText would take the port of a host named "auth" for a value
		if q := strings.IndexByte(t, '?'); q >= 0 && q+1 < len(t) {
			t = t[:q] + "?[redacted]" // a secret there can have any name
		}
		if path := strings.IndexAny(t[host:], "/?"); path >= 0 {
			t = t[:host+path] + RedactText(t[host+path:])
		}
		out[i] = t
	}
	return anys(out, 16)
}

func serverBlocks(ds []nginxDirective) []nginxDirective {
	var out []nginxDirective
	for _, d := range ds {
		if d.name == "server" && d.block != nil {
			out = append(out, d)
			continue
		}
		out = append(out, serverBlocks(d.block)...)
	}
	return out
}

// collect gathers a directive's arguments through nested blocks (a proxy_pass sits in a location).
// all keeps every argument (server_name lists names); otherwise only the first.
func collect(ds []nginxDirective, name string, all bool) []string {
	var out []string
	for _, d := range ds {
		if d.name == name && len(d.args) > 0 {
			if all {
				out = append(out, d.args...)
			} else {
				out = append(out, d.args[0])
			}
		}
		out = append(out, collect(d.block, name, all)...)
	}
	return out
}

// caddyDefault is a variable of a Caddyfile with the value it has when nobody sets it.
var caddyDefault = regexp.MustCompile(`\{\$([^:{}\s]+):[^{}\n]*\}`)

type caddySite struct{ addresses, upstreams []string }

// parseCaddy reads a Caddyfile line by line with brace depth: a line ending in `{` at depth 0 is a
// site (its comma- or space-separated addresses); the global options block `{` and a snippet
// `(name) {` are skipped; a `reverse_proxy` inside a site gives its upstreams (matchers such as
// /api/* or @name are not upstreams). Directive nesting beyond the site is flattened.
func parseCaddy(data []byte) []caddySite {
	var sites []caddySite
	depth, skip := 0, false
	for _, raw := range strings.Split(string(data), "\n") {
		line := strings.TrimSpace(raw)
		if i := strings.Index(line, " #"); i >= 0 {
			line = strings.TrimSpace(line[:i])
		}
		if line == "" || line[0] == '#' {
			continue
		}
		switch {
		case depth == 0 && strings.HasSuffix(line, "{"):
			head := strings.TrimSpace(strings.TrimSuffix(line, "{"))
			skip = head == "" || strings.HasPrefix(head, "(")
			if !skip {
				sites = append(sites, caddySite{addresses: splitAddresses(head)})
			}
			depth++
		case line == "}":
			if depth > 0 {
				depth--
			}
		case depth >= 1 && !skip:
			f := strings.Fields(line)
			if f[0] == "reverse_proxy" {
				for _, u := range f[1:] {
					if u != "{" && !strings.ContainsAny(u[:1], "/@*{") {
						sites[len(sites)-1].upstreams = append(sites[len(sites)-1].upstreams, u)
					}
				}
			}
			if strings.HasSuffix(line, "{") {
				depth++
			}
		case depth >= 1 && strings.HasSuffix(line, "{"):
			depth++
		}
	}
	return sites
}

func splitAddresses(head string) []string {
	return strings.FieldsFunc(head, func(r rune) bool { return r == ',' || r == ' ' || r == '\t' })
}

var (
	traefikLabelRe = regexp.MustCompile(`^traefik\.(?:http|tcp)\.(routers|services)\.([^.]+)\.(.+)$`)
	hostRuleRe     = regexp.MustCompile(`Host\(([^)]*)\)`)
	backtickRe     = regexp.MustCompile("`([^`]*)`")
)

// traefikRouters turns one container's Traefik labels into router entries: the rule and the host
// names in its Host() matchers, the entrypoints, the certificate resolver and the service port
// (the router's own service, or the only service the labels define). Only these labels are read.
func traefikRouters(labels map[string]string) []M {
	routers := map[string]map[string]string{}
	ports := map[string]string{}
	for k, v := range labels {
		m := traefikLabelRe.FindStringSubmatch(k)
		if m == nil {
			continue
		}
		switch {
		case m[1] == "routers":
			if routers[m[2]] == nil {
				routers[m[2]] = map[string]string{}
			}
			routers[m[2]][m[3]] = v
		case m[3] == "loadbalancer.server.port":
			ports[m[2]] = v
		}
	}
	names := make([]string, 0, len(routers))
	for name := range routers {
		names = append(names, name)
	}
	sort.Strings(names)
	var out []M
	for _, name := range names {
		r := routers[name]
		port := ""
		if svc := r["service"]; svc != "" {
			port = ports[svc]
		} else if len(ports) == 1 {
			for _, p := range ports {
				port = p
			}
		}
		var hosts []string
		for _, h := range hostRuleRe.FindAllStringSubmatch(r["rule"], -1) {
			for _, b := range backtickRe.FindAllStringSubmatch(h[1], -1) {
				hosts = append(hosts, b[1])
			}
		}
		out = append(out, M{
			"router": trim(name, 128), "rule": trim(ruleText(r["rule"]), 512), "hosts": anys(hosts, 16),
			"entrypoints": trim(r["entrypoints"], 256), "cert_resolver": trim(r["tls.certresolver"], 128), "service_port": trim(port, 16),
		})
	}
	return out
}
