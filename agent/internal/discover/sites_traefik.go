package discover

import (
	"cmp"
	"context"
	"maps"
	"path"
	"regexp"
	"regexp/syntax"
	"slices"
	"strconv"
	"strings"
)

var (
	traefikMiddlewareRe = regexp.MustCompile(`^traefik\.http\.middlewares\.([^.]+)\.(redirectregex|redirectscheme)\.(\w+)$`)
	namedLabelRe        = regexp.MustCompile(`(?i)^(traefik\.\w+\.\w+\.)([^.]+)(\..+)$`)
	secretMatcherRe     = regexp.MustCompile("(?i)\\b((?:Headers?|Query)(?:Regexp)?\\s*\\()(?:[^`\")]|`[^`]*`|\"[^\"]*\")*")
	noPathRe            = regexp.MustCompile(`$^`) // a replacement has to write the slash itself

	hostMatcherRe  = regexp.MustCompile("\\bHost\\(\\s*`[^`]*`(?:\\s*,\\s*`[^`]*`)*\\s*\\)")
	otherMatcherRe = regexp.MustCompile(`\w+\([^()]*\)`)
	groupRe        = regexp.MustCompile(`\(([TF!&|]*)\)`)
	acmeRuleRe     = regexp.MustCompile("^(?:Host\\([^()]*\\)&&)?PathPrefix\\(`" + regexp.QuoteMeta(acmePath) + "`\\)$")
)

// maxRuleDepth is how many levels of brackets of a rule are read: each one takes a pass over the rule.
const maxRuleDepth = 32

func ruleDepth(rule string) int {
	depth, most := 0, 0
	for _, c := range []byte(rule) {
		if c == '(' {
			depth++
			most = max(most, depth)
		} else if c == ')' && depth > 0 {
			depth--
		}
	}
	return most
}

// onlyHosts says that a rule fits nothing but the names in its Host() matchers: each alternative of
// the rule asks for one of them.
func onlyHosts(rule string) bool {
	r := hostMatcherRe.ReplaceAllString(rule, "T")
	r = otherMatcherRe.ReplaceAllString(backtickRe.ReplaceAllString(r, ""), "F")
	r = strings.Join(strings.Fields(r), "")
	if ruleDepth(r) > maxRuleDepth {
		return false
	}
	value := func(s string) string {
		for _, alternative := range strings.Split(s, "||") {
			if !slices.Contains(strings.Split(alternative, "&&"), "T") {
				return "F"
			}
		}
		return "T"
	}
	for groupRe.MatchString(r) {
		r = groupRe.ReplaceAllStringFunc(r, func(g string) string { return value(g[1 : len(g)-1]) })
	}
	return value(r) == "T"
}

// traefikLabels are the labels as Traefik reads them: the names of its options in small letters, the
// names a person gave to routers and services as they are. clash: two labels are the same option.
func traefikLabels(labels map[string]string) (out map[string]string, clash bool) {
	out = map[string]string{}
	for _, k := range slices.Sorted(maps.Keys(labels)) {
		name := k
		if m := namedLabelRe.FindStringSubmatch(k); m != nil {
			name = strings.ToLower(m[1]) + m[2] + strings.ToLower(m[3])
		} else if strings.HasPrefix(strings.ToLower(k), "traefik.") {
			name = strings.ToLower(k)
		}
		old, twice := out[name]
		clash = clash || twice && old != labels[k]
		out[name] = labels[k]
	}
	return out, clash
}

// ruleText is a rule without the values of its Header and Query matchers: they may be secrets.
func ruleText(rule string) string {
	return RedactText(secretMatcherRe.ReplaceAllString(rule, "${1}[redacted]"))
}

// traefikSites adds to the routers of one container where they lead and what only answers, and a site
// without a name for what may serve any name. shared are the service names more than one service has.
func traefikSites(labels map[string]string, shared map[string]bool, pr probes) []M {
	routers := traefikRouters(labels)
	// labels can be many, and anybody's: they are gone through once, not for each router
	services, redirects := ownServices(labels), traefikMiddlewares(labels)
	defined, sharesOne := map[string]bool{}, false
	for _, s := range services {
		defined[s], sharesOne = true, sharesOne || shared[s]
	}
	address := false
	for k := range labels {
		address = address || strings.HasPrefix(k, "traefik.http.services.") && (strings.HasSuffix(k, ".server.url") || !strings.Contains(k, ".loadbalancer."))
	}
	for _, r := range routers {
		router := "traefik.http.routers." + r["router"].(string) + "."
		rule, service := labels[router+"rule"], labels[router+"service"]
		hosts := r["hosts"].([]any)
		if len(hosts) == maxTargets {
			pr.skip("traefik", "16 names or more in one router")
		}
		if len(hosts) == 0 || !onlyHosts(rule) {
			r["hosts"] = append(hosts, "_")
		}
		own := strings.TrimSuffix(service, "@docker")
		switch {
		case address:
			r["upstreams"] = []any{"unknown"}
		case service != "" && (shared[own] || !defined[own]):
			r["upstreams"] = targetList([]string{service})
		case service == "" && sharesOne:
			r["upstreams"] = targetList([]string{services[0] + "@docker"})
		}
		if acmeRuleRe.MatchString(strings.Join(strings.Fields(rule), "")) {
			r["redirects"] = []any{}
		} else if service == "noop@internal" { // it answers 418 to what no middleware sends elsewhere
			if to, ok := traefikRedirects(redirects, labels[router+"middlewares"]); ok {
				r["redirects"] = targetList(to)
			}
		}
	}
	if on, _ := strconv.ParseBool(labels["traefik.enable"]); on && len(routers) == 0 {
		routers = append(routers, M{"router": "", "rule": "", "hosts": []any{"_"}, "entrypoints": "", "cert_resolver": "", "service_port": ""})
	}
	return routers
}

func ownServices(labels map[string]string) (out []string) {
	for k := range labels {
		if m := traefikLabelRe.FindStringSubmatch(k); m != nil && m[1] == "services" {
			out = append(out, m[2])
		}
	}
	slices.Sort(out)
	return slices.Compact(out)
}

// traefikMiddlewares are the hosts the redirects of these labels send to, by the name of the middleware;
// empty: it may change the host in a way that is not certain. Each is worked out once, because a router
// may name one any number of times.
func traefikMiddlewares(labels map[string]string) map[string]string {
	defined := map[string]map[string]string{}
	for k, v := range labels {
		if m := traefikMiddlewareRe.FindStringSubmatch(k); m != nil {
			if defined[m[1]] == nil {
				defined[m[1]] = map[string]string{}
			}
			defined[m[1]][m[3]] = v
		}
	}
	hosts := map[string]string{}
	for name, m := range defined {
		if s := m["scheme"]; s != "" {
			hosts[name] = "$host"
			if p := m["port"]; p != "" {
				hosts[name] = redirectHost(s+"://$host:"+p, "$host", noPathRe)
			}
		} else if anchored(m["regex"]) && strings.Contains(schemeRe.ReplaceAllString(m["replacement"], ""), "/") {
			hosts[name] = redirectHost(m["replacement"], "$host", noPathRe)
		}
	}
	return hosts
}

// traefikRedirects are the hosts a list of middlewares sends to; ok is false when one of them is not
// a defined redirect with a certain host.
func traefikRedirects(hosts map[string]string, list string) (to []string, ok bool) {
	for _, name := range strings.Split(list, ",") {
		if name = strings.TrimSuffix(strings.TrimSpace(name), "@docker"); name == "" {
			continue
		}
		if hosts[name] == "" {
			return nil, false
		}
		to = append(to, hosts[name])
	}
	return to, true
}

// anchored says that a pattern fits only from the beginning of the address. Traefik replaces what
// fits and keeps the rest, so the replacement decides about the host only then.
func anchored(pattern string) bool {
	re, err := syntax.Parse(pattern, syntax.Perl)
	return err == nil && re.Op == syntax.OpConcat && re.Sub[0].Op == syntax.OpBeginText
}

// dockerOptions are the options of the Docker provider that add no site SHISO does not see.
var dockerOptions = words("watch network exposedbydefault constraints defaultrule usebindportip httpclienttimeout allowemptyservices")

const dockerSocket = "/var/run/docker.sock"

// onlySocket are the places in Traefik's container where Docker's socket is looked for, with their own
// folders (the image links one to the other), and what may be mounted there.
var onlySocket = map[string][]string{
	dockerSocket: {dockerSocket, "/run/docker.sock"}, "/run/docker.sock": {dockerSocket, "/run/docker.sock"},
	"/var/run": {"/var/run", "/run"}, "/run": {"/var/run", "/run"},
}

// configFolders are the folders where Traefik looks for a configuration file that no argument names.
func configFolders(d dockerInspected) []string {
	out := []string{"/etc/traefik", "/root/.config", "/.config"}
	if d.Config.WorkingDir != "" {
		out = append(out, path.Clean(d.Config.WorkingDir))
	}
	for _, kv := range d.Config.Env {
		switch name, value, _ := strings.Cut(kv, "="); name {
		case "XDG_CONFIG_HOME":
			out = append(out, path.Clean(value))
		case "HOME":
			out = append(out, path.Join(value, ".config"))
		}
	}
	return out
}

// mayHoldConfig says that a mount at this place may bring a configuration file.
func mayHoldConfig(at string, folders []string) bool {
	base, ext := path.Base(at), path.Ext(at)
	return strings.HasPrefix(at, "/etc/traefik/") || strings.TrimSuffix(base, ext) == "traefik" && slices.Contains([]string{".yml", ".yaml", ".toml"}, ext) ||
		slices.ContainsFunc(folders, func(f string) bool { return at == "/" || f == at || strings.HasPrefix(f, at+"/") })
}

// reachedFromOutside says that a container publishes a port or uses the server's own network. Anybody's
// container can have "traefik" in its name; the one that serves the sites is reached.
func reachedFromOutside(l dockerListed) bool {
	_, host := l.NetworkSettings.Networks["host"]
	for _, p := range l.Ports {
		host = host || p.PublicPort > 0
	}
	return host
}

// traefikItself reads the arguments and mounts of the running Traefik containers: only when they say
// that labels are all there is does SHISO know every site. It returns the entry points that send
// every request to another one.
func traefikItself(ctx context.Context, env Env, pr probes, list []dockerListed) (toHttps []string) {
	skip := func(what string) { pr.skip("traefik", what) }
	found := false
	for _, l := range list {
		if ctx.Err() != nil {
			break
		}
		if l.State != "running" || !strings.Contains(l.Image, "traefik") && !strings.HasPrefix(l.Image, "sha256:") {
			continue
		}
		d, ok := inspect(ctx, env, l.ID)
		if !ok || !strings.Contains(path.Base(firstNonEmpty(d.Config.Image, l.Image)), "traefik") {
			continue
		}
		args := map[string]string{}
		for _, a := range append(slices.Clone(d.Config.Entrypoint), d.Config.Cmd...) {
			if name, value, _ := strings.Cut(strings.TrimLeft(a, "-"), "="); strings.HasPrefix(a, "-") {
				args[strings.ToLower(name)] = value
			}
		}
		found = found || len(args) > 0 && reachedFromOutside(l)
		docker := false
		for name, value := range args {
			option, isDocker := strings.CutPrefix(name, "providers.docker")
			option = strings.TrimPrefix(option, ".")
			switch {
			case isDocker && option == "":
				docker = docker || value != "false"
			case isDocker && (dockerOptions[option] || option == "endpoint" && value == "unix://"+dockerSocket):
				docker = true
			case strings.HasPrefix(name, "providers.") && name != "providers.providersthrottleduration", name == "configfile":
				skip("--" + name)
			case strings.HasPrefix(name, "entrypoints.") && strings.HasSuffix(name, ".http.redirections.entrypoint.to"):
				toHttps = append(toHttps, strings.Split(name, ".")[1])
			}
		}
		found = found && docker
		if args["providers.docker.exposedbydefault"] != "false" {
			skip("containers without a label")
		}
		folders := configFolders(d)
		for _, m := range d.Mounts {
			if allowed, socket := onlySocket[m.Destination]; mayHoldConfig(m.Destination, folders) {
				skip(m.Destination)
			} else if socket && !slices.Contains(allowed, m.Source) {
				skip(cmp.Or(m.Source, m.Destination))
			}
		}
	}
	if !found {
		skip("the configuration of Traefik")
	}
	slices.Sort(toHttps)
	return toHttps
}
