package discover

import (
	"regexp"
	"slices"
	"strings"
)

const caddyFile = "/etc/caddy/Caddyfile"

var (
	caddyPathRe     = regexp.MustCompile(`\{(?:uri|path|http\.request\.uri|http\.request\.uri\.path)\}`)
	caddyRefusalRe  = regexp.MustCompile(`^4\d\d$`)
	caddyRedirectRe = regexp.MustCompile(`^(?:30[12378]|temporary|permanent)$`)
	caddyNames      = strings.NewReplacer("{http.request.host}", "{host}", "{http.request.scheme}", "$scheme", "{scheme}", "$scheme")
	// caddyQuiet and caddyStatic are what quietParts and staticParts are for Nginx.
	caddyQuiet  = words("tls log log_skip skip_log header encode bind")
	caddyStatic = words("root file_server header try_files")
	// caddyPass is what passParts is, caddyProxy the options of a reverse_proxy that serve nothing.
	caddyPass  = words(`root request_header request_body basic_auth basicauth rewrite uri method vars map tracing log_append log_name forward_auth`)
	caddyProxy = words(`to dynamic fail_duration max_fails flush_interval request_buffers response_buffers trusted_proxies header_up
		header_down method rewrite transport verbose_logs`)
	// caddyGlobal are the global options that serve sites or read more files.
	caddyGlobal = words("import layer4")
)

// caddyTree reads a Caddyfile into the shape of an Nginx configuration: a name, its arguments and a
// block. whole is false when a line has a form this reader does not know (a heredoc, a text over
// several lines, a brace that is not at the end).
func caddyTree(data []byte) (top []nginxDirective, whole bool) {
	whole = true
	stack := []*nginxDirective{{}}
	for _, line := range strings.Split(string(data), "\n") {
		f, ok := caddyFields(line)
		whole = whole && ok
		if len(f) == 0 {
			continue
		}
		last := stack[len(stack)-1]
		if f[0] == "}" {
			whole = whole && len(f) == 1 && len(stack) > 1
			if len(stack) > 1 {
				stack = stack[:len(stack)-1]
				up := stack[len(stack)-1]
				up.block = append(up.block, *last)
			}
			continue
		}
		opens := f[len(f)-1] == "{"
		if opens {
			f = f[:len(f)-1]
		}
		whole = whole && !slices.Contains(f, "{") && !slices.Contains(f, "}")
		d := nginxDirective{}
		if len(f) > 0 {
			d.name, d.args = f[0], f[1:]
		}
		if opens {
			d.block = []nginxDirective{}
			stack = append(stack, &d)
		} else {
			last.block = append(last.block, d)
		}
	}
	whole = whole && len(stack) == 1
	for len(stack) > 1 {
		last, up := stack[len(stack)-1], stack[len(stack)-2]
		up.block, stack = append(up.block, *last), stack[:len(stack)-1]
	}
	return stack[0].block, whole
}

// caddyFields splits one line into words; ok is false when it goes on in the next line.
func caddyFields(line string) (f []string, ok bool) {
	for line = strings.TrimSpace(line); line != "" && line[0] != '#'; line = strings.TrimSpace(line) {
		if q := line[0]; q == '"' || q == '`' {
			end := 1
			for end < len(line) && line[end] != q {
				if line[end] == '\\' && q == '"' {
					end++
				}
				end++
			}
			if end >= len(line) {
				return append(f, line), false
			}
			f, line = append(f, line[1:end]), line[end+1:]
			continue
		}
		end := strings.IndexAny(line, " \t")
		if end < 0 {
			end = len(line)
		}
		if w := line[:end]; w == "\\" || strings.HasPrefix(w, "<<") {
			return append(f, w), false
		}
		f, line = append(f, line[:end]), line[end:]
	}
	return f, true
}

// caddyConfig is a Caddyfile: its snippets, and what was not read.
type caddyConfig struct {
	pr       probes
	snippets map[string][]nginxDirective
	placed   *int // the directives of all snippets so far
}

func (c caddyConfig) unread(what string) { c.pr.skip("caddy", what) }

// caddySites returns what each site block of parseCaddy does. When the two read the file differently,
// nothing is certain.
func caddySites(data []byte, pr probes) []M {
	c := caddyConfig{pr, map[string][]nginxDirective{}, new(int)}
	top, whole := caddyTree(data)
	if !whole {
		c.unread("a part of " + caddyFile)
	}
	var sites []nginxDirective
	for _, d := range top {
		switch {
		case d.block == nil && d.name == "import" && len(d.args) > 0:
			c.unread("import " + d.args[0])
		case d.block == nil:
			c.unread("a line outside a site")
		case d.name == "":
			for _, o := range d.block {
				if caddyGlobal[o.name] {
					c.unread(o.name)
				}
			}
		case strings.HasPrefix(d.name, "("):
			c.snippets[strings.Trim(d.name, "()")] = d.block
		default:
			if strings.Contains(d.name+strings.Join(d.args, ""), "{") {
				c.unread(d.name) // the names are known only when Caddy starts
			}
			if len(splitAddresses(d.name+" "+strings.Join(d.args, " "))) > maxTargets {
				c.unread("more than 16 names in " + caddyFile)
			}
			sites = append(sites, d)
		}
	}
	known := parseCaddy(data)
	out := make([]M, len(known))
	if !slices.EqualFunc(known, sites, func(k caddySite, s nginxDirective) bool {
		return slices.Equal(k.addresses, splitAddresses(s.name+" "+strings.Join(s.args, " ")))
	}) {
		c.unread("a part of " + caddyFile)
		return out
	}
	for i, s := range sites {
		block, whole := c.expand(s.block, 0)
		m := M{}
		if to := caddyTargets(block); len(to) > 0 {
			if !whole || !caddyAnswer(block, true).onlyPasses(known[i].addresses) {
				to = append(to, "unknown")
			}
			m["upstreams"] = targetList(to)
		}
		a := caddyAnswer(block, false)
		if hosts := targetList(a.hosts); whole && a.ok && a.always && !slices.Contains(hosts, any("more")) {
			m["redirects"] = hosts
		}
		out[i] = m
	}
	return out
}

// expand puts the snippets of the same file in the place of their import. whole is false when an
// import is not one of them. Only the first word of an import is named: the others may be secrets.
func (c caddyConfig) expand(ds []nginxDirective, depth int) (out []nginxDirective, whole bool) {
	whole = true
	for _, d := range ds {
		if *c.placed++; *c.placed > maxDirectives {
			c.unread("a part of " + caddyFile)
			return out, false
		}
		if d.name != "import" {
			in, ok := c.expand(d.block, depth)
			d.block, whole = in, whole && ok
			out = append(out, d)
			continue
		}
		name := ""
		if len(d.args) > 0 {
			name = d.args[0]
		}
		snippet, known := c.snippets[name]
		if !known || d.block != nil || depth >= maxIncludes {
			c.unread("import " + name)
			whole = false
			continue
		}
		in, ok := c.expand(snippet, depth+1)
		out, whole = append(out, in...), whole && ok
	}
	return out, whole
}

// caddyArgs are the arguments without a matcher; every is false when a matcher limits the directive.
func caddyArgs(d nginxDirective) (args []string, every bool) {
	if len(d.args) == 0 {
		return nil, true
	}
	if m := d.args[0]; m == "*" {
		return d.args[1:], true
	} else if strings.HasPrefix(m, "/") || strings.HasPrefix(m, "@") {
		return d.args[1:], false
	}
	return d.args, true
}

// caddyTargets are the addresses a site passes requests to.
func caddyTargets(ds []nginxDirective) (out []string) {
	for _, d := range ds {
		switch {
		case d.name == "reverse_proxy" || d.name == "php_fastcgi" || d.name == "forward_auth":
			args, _ := caddyArgs(d)
			for _, s := range d.block {
				switch s.name {
				case "to":
					args = append(slices.Clone(args), s.args...)
				case "dynamic":
					args = append(slices.Clone(args), "{dynamic}")
				}
			}
			if len(args) == 0 {
				out = append(out, "unknown")
			}
			for _, a := range args {
				out = append(out, caddyAddress(a))
			}
		case d.name == "invoke" || strings.HasPrefix(d.name, "{"): // a named route, or a text known only when Caddy starts
			out = append(out, "unknown")
		}
		out = append(out, caddyTargets(d.block)...)
	}
	return out
}

func caddyAddress(a string) string {
	if strings.Contains(a, "{") {
		return "unknown"
	}
	if a = address(a); strings.HasPrefix(a, ":") {
		return "127.0.0.1" + a
	}
	return a
}

func caddyProxyPart(d nginxDirective) bool {
	return caddyProxy[d.name] || strings.HasPrefix(d.name, "lb_") || strings.HasPrefix(d.name, "health_") ||
		strings.HasPrefix(d.name, "unhealthy_") || strings.HasPrefix(d.name, "stream_")
}

// caddyAnswer reads one level of a site block, as answer does for Nginx.
func caddyAnswer(ds []nginxDirective, pass bool) answers {
	a := answers{ok: true}
	for _, d := range ds {
		args, every := caddyArgs(d)
		ok := false
		switch {
		case caddyQuiet[d.name]:
			ok = true
		case d.name == "handle" && len(d.args) == 1 && d.args[0] == acmePath+"*" && !slices.ContainsFunc(d.block, func(s nginxDirective) bool {
			return !caddyStatic[s.name] || s.block != nil
		}):
			ok = true
		case pass && (caddyPass[d.name] || strings.HasPrefix(d.name, "@")):
			ok = true
		case pass && d.name == "reverse_proxy":
			ok = !slices.ContainsFunc(d.block, func(s nginxDirective) bool { return !caddyProxyPart(s) })
			a.always = a.always || every
		case pass && (d.name == "handle" || d.name == "handle_path" || d.name == "route"):
			in := caddyAnswer(d.block, pass)
			a.hosts, ok = append(a.hosts, in.hosts...), in.ok && in.always
			a.always = a.always || every && in.always
		case !every && !pass:
		case d.name == "handle" && len(args) == 0:
			in := caddyAnswer(d.block, pass)
			a.hosts, a.always, ok = append(a.hosts, in.hosts...), a.always || in.always, in.ok
		case d.name == "abort" && len(args) == 0:
			ok, a.always = true, a.always || every
		case d.name == "respond" && len(args) > 0:
			ok, a.always = caddyRefusalRe.MatchString(args[len(args)-1]), a.always || every
		case d.name == "redir" && (len(args) == 1 || len(args) == 2 && caddyRedirectRe.MatchString(args[1])):
			host := redirectHost(caddyNames.Replace(args[0]), "{host}", caddyPathRe)
			ok, a.always, a.hosts = host != "", a.always || every, append(a.hosts, host)
		}
		a.ok = a.ok && ok
	}
	return a
}
