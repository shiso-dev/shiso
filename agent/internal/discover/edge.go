package discover

import (
	"context"
	"crypto/x509"
	"encoding/pem"
	"maps"
	"path"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
)

const (
	maxRoutes = 128
	maxCerts  = 32
	maxJobs   = 64
	maxFiles  = 64
)

var jobRe = regexp.MustCompile(`(?i)pg_dump|odoo|restic`)

// Edge is `discover.edge`: Nginx server blocks (sites-enabled and conf.d), the Caddyfile, Traefik
// routers from container labels, the certificates the Nginx blocks name (parsed for subject, names
// and expiry; only a PEM CERTIFICATE block is ever decoded, a key file is never requested) and the
// cron and systemd timer entries that mention pg_dump, odoo or restic (evidence only, redacted).
func Edge(ctx context.Context, env Env) (M, error) {
	pr := probes{}
	for _, n := range []string{"nginx", "caddy", "traefik", "certificates", "cron", "timers"} {
		pr.ok(n)
	}
	for _, n := range []string{"nginx", "caddy", "traefik"} {
		pr.get(n).unread = map[string]bool{}
	}
	routes, certs, jobs := newCap(maxRoutes), newCap(maxCerts), newCap(maxJobs)
	certPaths := nginxRoutes(ctx, env, pr, routes)
	caddyRoutes(ctx, env, pr, routes)
	traefikRoutes(ctx, env, pr, routes)
	for _, p := range certPaths {
		certs.add(certificate(ctx, env, pr, p))
	}
	cronJobs(ctx, env, pr, jobs)
	timerJobs(ctx, env, pr, jobs)
	if err := ctx.Err(); err != nil {
		return nil, err // not a shorter list that looks like all there is
	}
	return fit(func() M {
		return M{"routes": withUnread(routes.value(), pr), "certificates": certs.value(), "jobs": jobs.value(), "probes": pr.value()}
	}, routes, certs, jobs)
}

// withUnread adds one entry for each kind of proxy that says what was not read of its configuration.
// It is a route without a name because an older platform takes unknown fields there, and refuses the
// whole scan for one in `probes`.
func withUnread(routes M, pr probes) M {
	list := slices.Clone(routes["items"].([]any))
	for _, kind := range []string{"nginx", "caddy", "traefik"} {
		list = append(list, M{"kind": kind, "server_names": []any{}, "proxy_pass": []any{}, "unread": anys(slices.Sorted(maps.Keys(pr.get(kind).unread)), 16)})
	}
	routes["items"], routes["count"] = list, routes["count"].(int64)+3
	return routes
}

// readFamily lists dir (keeping names accepted by keep) and reads each file, up to maxFiles.
func readFamily(ctx context.Context, env Env, pr probes, probe, dir string, keep func(string) bool, each func(file string, data []byte)) {
	l, err := env.H.ListDir(ctx, dir)
	if err != nil {
		if !isDirAbsent(err, dir) {
			pr.note(probe, classify(err, dir, kindDir))
		}
		return
	}
	n := 0
	for _, d := range l.Entries {
		if (d.Type != "file" && d.Type != "symlink") || !keep(d.Name) {
			continue
		}
		if n++; n > maxFiles {
			break
		}
		file := path.Join(dir, d.Name)
		data, err := env.H.ReadFile(ctx, file)
		if err != nil {
			if !isAbsent(err, file) {
				pr.note(probe, classify(err, file, kindFile))
			}
			pr.skip(probe, file)
			continue
		}
		each(file, data)
	}
	if n > maxFiles || l.Truncated {
		pr.skip(probe, "more than "+strconv.Itoa(maxFiles)+" files in "+dir)
	}
}

func nginxRoutes(ctx context.Context, env Env, pr probes, routes *capList) []string {
	t := &nginxTree{ctx: ctx, env: env, pr: pr, files: map[string][]nginxDirective{}, weights: map[string]int{}, upstreams: map[string][]string{}}
	var files []nginxFile
	for _, dir := range []string{"/etc/nginx/sites-enabled", "/etc/nginx/conf.d"} {
		keep := func(n string) bool { return dir == "/etc/nginx/sites-enabled" || strings.HasSuffix(n, ".conf") }
		readFamily(ctx, env, pr, "nginx", dir, keep, func(file string, data []byte) {
			files = append(files, t.add(file, data))
		})
	}
	var certs []string
	seen := map[string]bool{}
	for _, f := range t.all(files) {
		blocks := serverBlocks(f.block)
		for i, s := range nginxServers(f.block) {
			s["kind"], s["file"] = "nginx", trim(f.name, 256)
			t.site(s, blocks[i], f.name)
			routes.add(s)
			for _, c := range s["ssl_certificate"].([]any) {
				if p := c.(string); strings.HasPrefix(p, "/") && !seen[p] {
					seen[p] = true
					certs = append(certs, p)
				}
			}
		}
	}
	return certs
}

func caddyRoutes(ctx context.Context, env Env, pr probes, routes *capList) {
	data, err := env.H.ReadFile(ctx, caddyFile)
	if err != nil {
		if !isAbsent(err, caddyFile) {
			pr.note("caddy", classify(err, caddyFile, kindExact))
		}
		pr.skip("caddy", caddyFile)
		return
	}
	data = caddyDefault.ReplaceAll(data, []byte("{$$$1}")) // the usual value may be a secret
	does := caddySites(data, pr)
	for i, s := range parseCaddy(data) {
		r := M{"kind": "caddy", "file": caddyFile, "server_names": anys(s.addresses, 16), "proxy_pass": passTargets(s.upstreams)}
		maps.Copy(r, does[i])
		routes.add(r)
	}
}

func traefikRoutes(ctx context.Context, env Env, pr probes, routes *capList) {
	list, o, ok := listContainers(ctx, env)
	if !ok {
		pr.note("traefik", o)
		pr.skip("traefik", "the containers")
		return
	}
	if len(list) > 512 {
		pr.skip("traefik", "more than 512 containers")
		list = list[:512]
	}
	for i := range list {
		if ctx.Err() != nil {
			return
		}
		labels, clash := traefikLabels(list[i].Labels)
		if clash {
			pr.skip("traefik", "a label in two spellings")
		}
		list[i].Labels = labels
	}
	// Traefik spreads the requests of a service name over every container that has it.
	owner, shared := map[string]string{}, map[string]bool{}
	for _, l := range list {
		id := l.Labels["com.docker.compose.project"] + "/" + l.Labels["com.docker.compose.service"]
		if id == "/" {
			id = l.ID
		}
		for _, s := range ownServices(l.Labels) {
			shared[s] = shared[s] || owner[s] != "" && owner[s] != id
			owner[s] = id
		}
	}
	for _, entry := range traefikItself(ctx, env, pr, list) {
		routes.add(M{"kind": "traefik", "router": trim(entry+"@internal", 128), "rule": "", "server_names": []any{"_"}, "entrypoints": trim(entry, 256),
			"proxy_pass": []any{}, "project": "", "service": "", "redirects": []any{"$host"}})
	}
	for _, l := range list {
		if ctx.Err() != nil {
			return
		}
		for _, r := range traefikSites(l.Labels, shared, pr) {
			r["kind"] = "traefik"
			r["project"] = trim(l.Labels["com.docker.compose.project"], 128)
			r["service"] = trim(l.Labels["com.docker.compose.service"], 128)
			r["server_names"], r["proxy_pass"] = r["hosts"], []any{}
			delete(r, "hosts")
			routes.add(r)
		}
	}
}

// certificate reads one certificate named by an Nginx block. The leaf of a fullchain.pem is the
// same certificate as the cert.pem beside it, and cert.pem is what the default allow-list holds.
func certificate(ctx context.Context, env Env, pr probes, file string) M {
	read := file
	if path.Base(file) == "fullchain.pem" {
		read = path.Join(path.Dir(file), "cert.pem")
	}
	e := M{"referenced_by_nginx": trim(file, 256), "path": trim(read, 256)}
	data, err := env.H.ReadFile(ctx, read)
	if err != nil {
		if isAbsent(err, read) {
			e["status"] = "absent"
			return e
		}
		denial(e, pr, "certificates", classify(err, read, kindFile))
		return e
	}
	for {
		var block *pem.Block
		if block, data = pem.Decode(data); block == nil {
			break
		}
		if block.Type != "CERTIFICATE" {
			continue
		}
		cert, err := x509.ParseCertificate(block.Bytes)
		if err != nil {
			break
		}
		e["status"], e["subject"], e["issuer"] = StatusOK, trim(cert.Subject.String(), 256), trim(cert.Issuer.String(), 256)
		e["dns_names"] = anys(cert.DNSNames, 16)
		e["not_before"], e["not_after"] = cert.NotBefore.UTC().Format("2006-01-02T15:04:05Z"), cert.NotAfter.UTC().Format("2006-01-02T15:04:05Z")
		return e
	}
	denial(e, pr, "certificates", outcome{status: StatusError, detail: "no_certificate"})
	return e
}

func mentions(s string) []any {
	seen := map[string]bool{}
	var found []string
	for _, m := range jobRe.FindAllString(s, -1) {
		if m = strings.ToLower(m); !seen[m] {
			seen[m] = true
			found = append(found, m)
		}
	}
	sort.Strings(found)
	return anys(found, 3)
}

// cronJobs reads /etc/crontab and /etc/cron.d/* and keeps the entries that mention a keyword:
// the schedule, the user, and the command reduced to program and option names (commandShape).
func cronJobs(ctx context.Context, env Env, pr probes, jobs *capList) {
	add := func(file string, data []byte) {
		for i, line := range strings.Split(string(data), "\n") {
			line = strings.TrimSpace(line)
			if line == "" || line[0] == '#' || !jobRe.MatchString(line) {
				continue
			}
			f := strings.Fields(line)
			n := 5
			if f[0][0] == '@' {
				n = 1
			}
			if len(f) < n+2 || strings.Contains(f[0], "=") {
				continue // an environment assignment, not an entry
			}
			jobs.add(M{"kind": "cron", "file": trim(file, 256), "line": int64(i + 1), "schedule": trim(strings.Join(f[:n], " "), 64), "user": trim(f[n], 32),
				"command": trim(commandShape(strings.Join(f[n+1:], " ")), 300), "mentions": mentions(line)})
		}
	}
	if data, err := env.H.ReadFile(ctx, "/etc/crontab"); err == nil {
		add("/etc/crontab", data)
	} else if !isAbsent(err, "/etc/crontab") {
		pr.note("cron", classify(err, "/etc/crontab", kindExact))
	}
	readFamily(ctx, env, pr, "cron", "/etc/cron.d", func(string) bool { return true }, add)
}

var execStartRe = regexp.MustCompile(`(?m)^ExecStart\s*=\s*(.*)$`)

// timerJobs finds `<name>.timer` files in /etc/systemd/system. A timer file itself is not on the
// default allow-list, so a timer is known by its name; the `<name>.service` it starts is readable and
// its ExecStart lines are kept when they mention a keyword (commandShape, evidence only).
func timerJobs(ctx context.Context, env Env, pr probes, jobs *capList) {
	const dir = "/etc/systemd/system"
	l, err := env.H.ListDir(ctx, dir)
	if err != nil {
		if !isDirAbsent(err, dir) {
			pr.note("timers", classify(err, dir, kindDir))
		}
		return
	}
	n := 0
	for _, d := range l.Entries {
		if !strings.HasSuffix(d.Name, ".timer") || n >= maxFiles {
			continue
		}
		n++
		unit := strings.TrimSuffix(d.Name, ".timer") + ".service"
		data, err := env.H.ReadFile(ctx, path.Join(dir, unit))
		if err != nil {
			// A refusal here is almost always a masked or distribution unit (a link to /dev/null or
			// to /lib), not a missing pattern, so only other failures count against the probe.
			if o := classify(err, "", kindFile); !isAbsent(err, path.Join(dir, unit)) && o.status != StatusDenied {
				pr.note("timers", o)
			}
			continue
		}
		for _, m := range execStartRe.FindAllStringSubmatch(string(data), 4) {
			if jobRe.MatchString(m[1]) || jobRe.MatchString(d.Name) {
				jobs.add(M{"kind": "timer", "file": trim(path.Join(dir, unit), 256), "timer": trim(d.Name, 128),
					"command": trim(commandShape(strings.TrimSpace(m[1])), 300), "mentions": mentions(m[1] + " " + d.Name)})
			}
		}
	}
}
