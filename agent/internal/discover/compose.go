package discover

import (
	"context"
	"encoding/json"
	"sort"
	"strings"
)

// configRef is a configuration file found through a runtime: where it is read on the host and why we
// think it is the Odoo configuration.
type configRef struct{ path, origin string }

var envEvidence = map[string]bool{"ODOO_VERSION": true, "ODOO_RC": true}

// labelAllowed keeps the Compose identity and the OCI image labels. Traefik labels are the edge
// probe's business.
func labelAllowed(k string) bool {
	return strings.HasPrefix(k, "com.docker.compose.") || strings.HasPrefix(k, "org.opencontainers.image.")
}

// Compose is `discover.compose`: the Compose services (and other containers that look like Odoo or
// PostgreSQL, or that others find by a name)
// with image, state, version and edition from the image name only (D10), the environment
// reduced to the evidence variables and the names of the secret-bearing ones, mounts, ports and
// the command without option values.
func Compose(ctx context.Context, env Env) (M, error) {
	pr := probes{}
	pr.ok("docker")
	cs := newCap(maxContainers)
	engine := containers(ctx, env, pr, cs, nil)
	if err := ctx.Err(); err != nil {
		return nil, err // not a shorter list that looks like all there is
	}
	return fit(func() M { return M{"containers": cs.value(), "engine": engine, "probes": pr.value()} }, cs)
}

// containers fills cs (when non-nil) and returns the configuration files the Odoo containers mount.
func containers(ctx context.Context, env Env, pr probes, cs *capList, refs *[]configRef) string {
	list, o, ok := listContainers(ctx, env)
	if !ok {
		pr.note("docker", o)
		return "unavailable"
	}
	single := cs != nil && alone(ctx, env)
	for i, l := range list {
		if i >= 512 || ctx.Err() != nil {
			if cs != nil {
				cs.count += int64(len(list) - i)
			}
			break
		}
		project := l.Labels["com.docker.compose.project"]
		image := l.Image
		if _, _, odoo := imageIdentity(image); project == "" && !odoo {
			// one without a project counts when an Odoo may use it as its database server
			d, got := inspect(ctx, env, l.ID)
			if odoo := got && isOdooRef(d.Config.Image); !odoo && (cs == nil || !l.named() && !(got && isPostgres(d))) {
				continue
			}
		}
		if cs != nil && len(cs.items) >= maxContainers {
			cs.count++
			continue
		}
		e, ref := containerEntry(ctx, env, l, single)
		if cs != nil {
			cs.add(e)
		}
		if ref != nil && refs != nil {
			*refs = append(*refs, *ref)
		}
	}
	return "docker"
}

func isOdooRef(image string) bool { _, _, ok := imageIdentity(image); return ok }

// containerEntry: `single` says that this server's containers are all there are in its networks.
func containerEntry(ctx context.Context, env Env, l dockerListed, single bool) (M, *configRef) {
	d, got := inspect(ctx, env, l.ID)
	image, labels := l.Image, l.Labels
	if got {
		image, labels = firstNonEmpty(d.Config.Image, l.Image), d.Config.Labels
	}
	e := M{
		"name": trim(containerName(l), 128), "image": trim(image, 256), "state": trim(l.State, 32),
		"project": trim(labels["com.docker.compose.project"], 128), "service": trim(labels["com.docker.compose.service"], 128),
		"inspected": got,
	}
	version, edition, odoo := imageIdentity(image)
	if odoo {
		e["odoo"] = M{"version": valueWithSource(version), "edition": valueWithSource(edition)}
	}
	kept, names := M{}, make([]string, 0, len(labels))
	for k := range labels {
		names = append(names, k)
	}
	sort.Strings(names)
	for _, k := range names {
		if labelAllowed(k) && len(kept) < 32 {
			if secretName.MatchString(k) {
				kept[trim(k, 128)] = present(true)
			} else {
				kept[trim(k, 128)] = trim(labels[k], 256)
			}
		}
	}
	evidence := M{"labels": kept}
	var ports []any
	for _, p := range l.Ports {
		if len(ports) < 16 {
			ports = append(ports, M{"ip": trim(p.IP, 64), "private": p.PrivatePort, "public": p.PublicPort, "type": trim(p.Type, 8)})
		}
	}
	e["ports"] = append([]any{}, ports...)
	e["networks"] = networkNames(l.NetworkSettings.Networks)
	if !got {
		e["evidence"] = evidence
		return e, nil
	}
	if at := endpoints(l, d); at != nil && single {
		e["endpoints"] = at
	}
	if isPostgres(d) {
		e["postgres"] = true
	}
	secrets := M{}
	envRC := ""
	for _, kv := range d.Config.Env {
		k, v, _ := strings.Cut(kv, "=")
		switch {
		case envEvidence[k]:
			evidence["env_"+strings.ToLower(k)] = trim(v, 128)
			if k == "ODOO_RC" {
				envRC = v
			}
		case secretName.MatchString(k) && len(secrets) < 32:
			secrets[trim(k, 64)] = present(v != "")
		}
	}
	e["evidence"], e["env_secret_keys"] = evidence, secrets
	argv := append(append([]string{}, d.Config.Entrypoint...), d.Config.Cmd...)
	command := describeArgv(argv, variableOptions(append(argv, d.Config.Env...))...)
	if odoo {
		addContainerDatabase(command, d)
	}
	e["command"] = command
	mounts, ref := []any{}, (*configRef)(nil)
	inContainer := firstNonEmpty(envRC, "/etc/odoo/odoo.conf")
	for _, m := range d.Mounts {
		if len(mounts) < 32 {
			mounts = append(mounts, M{"type": trim(m.Type, 16), "source": trim(m.Source, 512), "destination": trim(m.Destination, 512), "mode": trim(m.Mode, 16), "rw": m.RW})
		}
		if odoo && m.Type == "bind" && m.Destination == inContainer {
			e["config"] = M{"path_in_container": inContainer, "path_on_host": trim(m.Source, 512)}
			ref = &configRef{path: m.Source, origin: "compose:" + e["project"].(string) + "/" + e["service"].(string)}
		}
	}
	e["mounts"] = mounts
	return e, ref
}

// valueWithSource is {"value": v, "source": "image_name"}; an unknown value has an empty source.
func valueWithSource(v string) M {
	if v == "unknown" {
		return M{"value": v, "source": ""}
	}
	return M{"value": v, "source": "image_name"}
}

func firstNonEmpty(a, b string) string {
	if a != "" {
		return a
	}
	return b
}

// networkNames are the names of the networks a container is attached to, sorted and capped: two
// containers can resolve each other's service names only when they share one.
func networkNames(networks map[string]json.RawMessage) []any {
	names := make([]string, 0, len(networks))
	for n := range networks {
		names = append(names, n)
	}
	sort.Strings(names)
	out := []any{}
	for _, n := range names {
		if len(out) < 16 {
			out = append(out, trim(n, 128))
		}
	}
	return out
}
