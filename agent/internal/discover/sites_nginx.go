package discover

import (
	"context"
	"errors"
	"path"
	"regexp"
	"slices"
	"strings"
)

const (
	acmePath    = "/.well-known/acme-challenge/" // what Let's Encrypt asks for: no visitor's page
	maxTargets  = 16
	maxIncludes = 8 // how deep files may include each other

	maxNginxFiles = 4 * maxFiles
	// all directives with every file and snippet in each place where it is included: files that include
	// the next one many times would take the agent hours
	maxDirectives = 100_000
)

var errNotRead = errors.New("not read")

// nginxFile is a file of the configuration. One that was not read has no name.
type nginxFile struct {
	name  string
	block []nginxDirective
}

// nginxTree reads Nginx's configuration with everything it includes.
type nginxTree struct {
	ctx       context.Context
	env       Env
	pr        probes
	files     map[string][]nginxDirective
	open      []string            // the files being read, to stop at one that includes itself
	upstreams map[string][]string // a name in small letters -> the servers of every block of that name
	weights   map[string]int      // the directives of each file, with what it includes
	placed    int                 // the directives of all includes so far
	errorPage bool                // an error_page for all sites: `return 404` may then lead anywhere
}

func (t *nginxTree) unread(what string) { t.pr.skip("nginx", what) }

// add parses one file and reads what it includes.
func (t *nginxTree) add(file string, data []byte) nginxFile {
	ds, whole := parseNginxFile(data)
	if !whole {
		t.unread("a part of " + file)
	}
	t.open = append(t.open, file)
	t.expand(file, ds)
	t.open = t.open[:len(t.open)-1]
	t.files[file], t.weights[file] = ds, t.weight(ds)
	return nginxFile{file, ds}
}

func (t *nginxTree) weight(ds []nginxDirective) (n int) {
	for _, d := range ds {
		n += 1 + t.weight(d.block)
		for _, f := range d.included {
			n += t.weights[f.name]
		}
	}
	return n
}

func (t *nginxTree) expand(file string, ds []nginxDirective) {
	for i := range ds {
		switch d := &ds[i]; {
		case d.name == "stream": // its visitors are in no log SHISO knows, and it may use Nginx's ports
			t.unread("stream in " + file)
			d.block = nil
		case strings.Contains(d.name, "_by_lua"):
			t.unread("a script in " + file)
		case d.name == "include" && len(d.args) > 0:
			d.included = t.include(d.args[0])
			d.missed = slices.ContainsFunc(d.included, func(f nginxFile) bool { return f.name == "" })
		default:
			t.expand(file, d.block)
		}
	}
}

// include reads the files a pattern names. One that is not read is named and has no name here.
func (t *nginxTree) include(pattern string) []nginxFile {
	if !path.IsAbs(pattern) {
		pattern = path.Join("/etc/nginx", pattern)
	}
	files, dir := []string{pattern}, path.Dir(pattern)
	if strings.ContainsAny(dir, "*?[") || strings.Contains(pattern, "[") { // not understood: several folders, or a set like [!a]
		t.unread(pattern)
		return []nginxFile{{}}
	}
	if strings.ContainsAny(pattern, "*?") {
		l, err := t.env.H.ListDir(t.ctx, dir)
		if isDirAbsent(err, dir) {
			return nil // a pattern that fits nothing is no error for Nginx either
		}
		if err != nil || l.Truncated {
			t.unread(pattern)
			return []nginxFile{{}}
		}
		files = nil
		for _, e := range l.Entries {
			if ok, _ := path.Match(path.Base(pattern), e.Name); ok {
				files = append(files, path.Join(dir, e.Name))
			}
		}
	}
	var out []nginxFile
	for _, f := range files {
		if t.placed += t.weights[f]; t.placed > maxDirectives {
			t.unread(f)
			out = append(out, nginxFile{})
			continue
		}
		if ds, known := t.files[f]; known {
			out = append(out, nginxFile{f, ds})
			continue
		}
		var data []byte
		err := errNotRead
		if len(t.files) < maxNginxFiles && len(t.open) <= maxIncludes && !slices.Contains(t.open, f) {
			data, err = t.env.H.ReadFile(t.ctx, f)
		}
		if err != nil {
			t.unread(f)
			out = append(out, nginxFile{})
			continue
		}
		out = append(out, t.add(f, data))
	}
	return out
}

// all adds to the files of the usual folders nginx.conf and what the files include outside a site, and
// notes what counts for every site.
func (t *nginxTree) all(files []nginxFile) []nginxFile {
	seen, out := map[string]bool{}, []nginxFile{}
	for queue := append(files, t.include("/etc/nginx/nginx.conf")...); len(queue) > 0; queue = queue[1:] {
		f := queue[0]
		if f.name == "" || seen[f.name] {
			continue
		}
		seen[f.name] = true
		out = append(out, f)
		queue = append(queue, t.note(f.block)...)
	}
	return out
}

// note collects the upstreams and the error pages of all sites, and returns the included files.
func (t *nginxTree) note(ds []nginxDirective) (included []nginxFile) {
	for _, d := range ds {
		switch d.name {
		case "server": // a site
		case "error_page":
			t.errorPage = true
		case "upstream":
			if len(d.args) > 0 {
				name := strings.ToLower(d.args[0])
				t.upstreams[name] = append(t.upstreams[name], upstreamServers(d.block)...)
			}
		default:
			included = append(append(included, d.included...), t.note(d.block)...)
		}
	}
	return included
}

// eachNginx calls f for every directive, also those inside blocks and included files.
func eachNginx(ds []nginxDirective, f func(d nginxDirective)) {
	for _, d := range ds {
		f(d)
		eachNginx(d.block, f)
		for _, i := range d.included {
			eachNginx(i.block, f)
		}
	}
}

// upstreamParts are the directives of an upstream block that do not say where it leads.
var upstreamParts = words(`zone keepalive keepalive_requests keepalive_timeout keepalive_time ip_hash least_conn least_time
	random hash sticky queue ntlm resolver resolver_timeout`)

func words(s string) map[string]bool {
	out := map[string]bool{}
	for _, w := range strings.Fields(s) {
		out[w] = true
	}
	return out
}

func upstreamServers(ds []nginxDirective) []string {
	var out []string
	eachNginx(ds, func(d nginxDirective) {
		switch {
		case d.name == "server" && len(d.args) > 0:
			out = append(out, address(d.args[0]))
		case d.missed || d.name != "include" && !upstreamParts[d.name]:
			out = append(out, "unknown")
		}
	})
	return out
}

var schemeRe = regexp.MustCompile(`^[a-zA-Z][a-zA-Z0-9+]*://`)

// address is the host and port of a target, never its path or a user name.
func address(target string) string {
	a := schemeRe.ReplaceAllString(target, "")
	if strings.HasPrefix(a, "unix:") || strings.HasPrefix(a, "unix/") {
		return "unix:"
	}
	if i := strings.IndexAny(a, "/?"); i >= 0 {
		a = a[:i]
	}
	if a == "" || len(a) > 256 || userInfoRe.MatchString(target) {
		return "unknown"
	}
	return a
}

// targetList is the list without repetition; what does not fit in it is said, never dropped.
func targetList(all []string) []any {
	var out []string
	for _, a := range all {
		if !slices.Contains(out, a) {
			out = append(out, a)
		}
	}
	if len(out) > maxTargets {
		out[maxTargets-1] = "more"
	}
	return anys(out, maxTargets)
}

// targets are the addresses a server block passes requests to, the names of upstreams replaced.
func (t *nginxTree) targets(server nginxDirective) []string {
	var out []string
	eachNginx(server.block, func(d nginxDirective) {
		switch {
		case strings.HasSuffix(d.name, "_pass") && len(d.args) > 0:
			a := address(d.args[0])
			if servers, named := t.upstreams[strings.ToLower(a)]; named {
				if len(servers) == 0 {
					servers = []string{"unknown"}
				}
				out = append(out, servers...)
			} else {
				out = append(out, a)
			}
		case d.missed:
			out = append(out, "unknown")
		}
	})
	return out
}

func serverNames(server nginxDirective) []string {
	names := collect(server.block, "server_name", true)
	eachNginx(server.block, func(d nginxDirective) {
		for _, f := range d.included {
			names = append(names, collect(f.block, "server_name", true)...)
		}
	})
	return names
}

// quietParts are the directives that change nothing about where a visitor ends when the block only
// answers. Everything that is not on this list may serve something.
var quietParts = words(`listen server_name server_tokens access_log error_log log_not_found log_subrequest http2 http3 add_header expires
	charset default_type etag merge_slashes underscores_in_headers keepalive_timeout client_max_body_size client_body_timeout
	client_header_timeout client_header_buffer_size large_client_header_buffers send_timeout resolver resolver_timeout gzip
	ssl_certificate ssl_certificate_key ssl_trusted_certificate ssl_client_certificate ssl_password_file ssl_protocols ssl_ciphers
	ssl_prefer_server_ciphers ssl_session_cache ssl_session_timeout ssl_session_tickets ssl_session_ticket_key ssl_dhparam
	ssl_ecdh_curve ssl_stapling ssl_stapling_verify ssl_stapling_file ssl_verify_client ssl_verify_depth ssl_crl ssl_early_data
	ssl_buffer_size ssl_conf_command ssl_reject_handshake`)

// passParts and passPrefixes are what else a block may hold that hands every request on: nothing here
// answers a request itself. A folder of files counts only where a path is not handed on.
var (
	passParts = words(`root index set break allow internal types sendfile tcp_nopush tcp_nodelay set_real_ip_from real_ip_header
		real_ip_recursive absolute_redirect port_in_redirect server_name_in_redirect more_set_headers more_clear_headers`)
	passPrefixes = []string{"proxy_", "fastcgi_", "uwsgi_", "scgi_", "grpc_", "gzip", "brotli", "ssl_", "auth_", "limit_req", "limit_conn",
		"limit_rate", "client_", "keepalive_", "sub_filter", "open_file_cache", "modsecurity"}
)

func passes(name string) bool {
	return passParts[name] || slices.ContainsFunc(passPrefixes, func(p string) bool { return strings.HasPrefix(name, p) })
}

// staticParts are what Certbot's own path may hold: files of this server.
var staticParts = words(`root alias default_type allow auth_basic access_log log_not_found`)

var (
	serverNameRe = regexp.MustCompile(`://\$server_name\b`)

	hostRe     = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)
	hostPortRe = regexp.MustCompile(`^([^:]*)(?::(\d{1,5}))?$`)
	refusalRe  = regexp.MustCompile(`^4\d\d$`)
	redirectRe = regexp.MustCompile(`^30[12378]$`)
	// everyPathRe are the patterns that fit every request, slashRe those whose first group begins with the slash.
	everyPathRe = regexp.MustCompile(`^(?:\^?/?|\^?\(?/?\.\*\)?\$?|\^?/\(\.\*\)\$?)$`)
	slashRe     = regexp.MustCompile(`^\^\(/?\.\*\)\$?$`)
	// the variables that begin with a slash, so that they cannot change the host before them
	nginxPathRe  = regexp.MustCompile(`\$(?:request_uri|uri)\b`)
	nginxGroupRe = regexp.MustCompile(`\$(?:(?:request_uri|uri)\b|1)`)
)

// redirectHost is the host a redirect leads to: "$host" for the same name, else the name (and a port
// that is not the usual one). same is how the proxy writes the visitor's own host, slash fits what
// stands for a path. "" says that the host is not certain: with an "@", or a port that is no number, a
// part of a password may stand in its place.
func redirectHost(to, same string, slash *regexp.Regexp) string {
	scheme, rest, ok := strings.Cut(to, "://")
	scheme = strings.ToLower(scheme)
	if !ok || strings.Contains(rest, "@") || scheme != "http" && scheme != "https" && scheme != "$scheme" {
		return ""
	}
	end := len(rest)
	if i := strings.IndexAny(rest, "/?#"); i >= 0 {
		end = i
	}
	if at := slash.FindStringIndex(rest[:end]); at != nil {
		end = at[0]
	}
	parts := hostPortRe.FindStringSubmatch(rest[:end])
	if parts == nil {
		return ""
	}
	host, port := parts[1], parts[2]
	if host == same {
		host = "$host"
	} else if !hostRe.MatchString(host) || host == "_" {
		return ""
	}
	if port == "" || scheme == "https" && port == "443" || scheme == "http" && port == "80" {
		return host
	}
	return host + ":" + port
}

// answers is what a part of a server block does when it only answers: the hosts it sends to (none:
// it refuses), whether it answers every request, and ok when nothing in it can do anything else.
type answers struct {
	hosts  []string
	always bool
	ok     bool
}

// onlyPasses says that a block hands on, redirects or refuses every request. When it has several
// names, a redirect to another one may be all that one of them does.
func (a answers) onlyPasses(names []string) bool {
	return a.ok && a.always && (len(names) < 2 || !slices.ContainsFunc(a.hosts, func(host string) bool {
		return host != "$host" && !slices.ContainsFunc(names, func(n string) bool {
			return strings.EqualFold(schemeRe.ReplaceAllString(n, ""), host)
		})
	}))
}

// answer reads one level of a server block. first is the first name of the site. With pass, handing
// a request on is an answer too.
func answer(ds []nginxDirective, first string, inServer, pass bool) answers {
	a := answers{ok: true}
	to := func(target string, slash *regexp.Regexp) bool {
		h := redirectHost(serverNameRe.ReplaceAllLiteralString(target, "://"+first), "$host", slash)
		if h == "" {
			return false
		}
		a.hosts = append(a.hosts, h)
		return true
	}
	for _, d := range ds {
		ok := false
		switch {
		case quietParts[d.name]:
			ok = true
		case pass && strings.HasSuffix(d.name, "_pass") && len(d.args) > 0:
			ok, a.always = true, true
		case pass && passes(d.name):
			ok = true
		case pass && d.name == "deny":
			ok = true
			allowed := false
			eachNginx(ds, func(o nginxDirective) { allowed = allowed || o.name == "allow" })
			a.always = a.always || len(d.args) == 1 && d.args[0] == "all" && !allowed
		case pass && d.name == "limit_except":
			ok = answer(d.block, first, false, pass).ok
		case pass && d.name == "error_page" && len(d.args) > 1:
			// a path of this site: it is judged like the others
			to := d.args[len(d.args)-1]
			ok = strings.HasPrefix(to, "/") || strings.HasPrefix(to, "@")
		case pass && d.name == "return" && len(d.args) == 2 && redirectRe.MatchString(d.args[0]) && strings.HasPrefix(d.args[1], "/"):
			ok, a.always = true, true
		case pass && d.name == "rewrite" && len(d.args) > 1 && strings.HasPrefix(d.args[1], "/"):
			ok = true
		case d.name == "return" && len(d.args) == 1 && !refusalRe.MatchString(d.args[0]):
			ok, a.always = to(d.args[0], nginxPathRe), true
		case d.name == "return" && len(d.args) > 0 && refusalRe.MatchString(d.args[0]):
			ok, a.always = true, true
		case d.name == "return" && len(d.args) == 2 && redirectRe.MatchString(d.args[0]):
			ok, a.always = to(d.args[1], nginxPathRe), true
		case d.name == "rewrite" && (len(d.args) == 2 || len(d.args) == 3 && (d.args[2] == "permanent" || d.args[2] == "redirect")):
			slash := nginxPathRe
			if slashRe.MatchString(d.args[0]) {
				slash = nginxGroupRe
			}
			ok = to(d.args[1], slash)
			a.always = a.always || everyPathRe.MatchString(d.args[0])
		case d.name == "include" && !d.missed:
			ok = true
			for _, f := range d.included {
				in := answer(f.block, first, inServer, pass)
				a.hosts, a.always, ok = append(a.hosts, in.hosts...), a.always || in.always, ok && in.ok
			}
		case d.name == "if":
			in := answer(d.block, first, false, pass)
			a.hosts, ok = append(a.hosts, in.hosts...), in.ok
		case d.name == "location" && (inServer || pass):
			at := strings.TrimPrefix(strings.Join(d.args, " "), "^~ ")
			if at == acmePath && onlyFiles(d.block) {
				ok = true
				break
			}
			in := answer(d.block, first, false, pass)
			a.hosts, ok = append(a.hosts, in.hosts...), in.ok && in.always
			a.always = a.always || inServer && at == "/"
		}
		a.ok = a.ok && ok
	}
	return a
}

func onlyFiles(ds []nginxDirective) bool {
	return !slices.ContainsFunc(ds, func(d nginxDirective) bool {
		return !staticParts[d.name] && !(d.name == "try_files" && len(d.args) > 0 && d.args[len(d.args)-1] == "=404")
	})
}

// site adds to a route of one server block where it leads, or that it only answers.
func (t *nginxTree) site(route M, server nginxDirective, file string) {
	names := serverNames(server)
	if len(names) > maxTargets {
		t.unread("more than 16 names in " + file)
	}
	if len(names) == 0 {
		names = []string{"_"}
	}
	route["server_names"] = anys(names, maxTargets)
	if to := t.targets(server); len(to) > 0 {
		if !answer(server.block, names[0], true, true).onlyPasses(names) {
			to = append(to, "unknown")
		}
		route["upstreams"] = targetList(to)
	}
	a := answer(server.block, names[0], true, false)
	if hosts := targetList(a.hosts); a.ok && a.always && !t.errorPage && !slices.Contains(hosts, any("more")) {
		route["redirects"] = hosts
	}
}
