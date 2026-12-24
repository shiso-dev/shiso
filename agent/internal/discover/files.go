package discover

import (
	"context"
	"path"
	"sort"
	"strings"
)

const (
	maxConfigs     = 32
	maxDuplicates  = 32
	maxFilestores  = 64
	maxCandidates  = 64
	maxListedPaths = 8
)

// OdooFiles is `discover.odoo_files`: each Odoo configuration found through a systemd command line
// or a Compose bind mount, read through the helper and reduced to the allow-listed fields (D1),
// with the add-on directories (module counts and duplicated module names, first path wins), the
// version from release.py, the edition from the add-on path names, the filestores under
// data_dir and the database candidates (never verified: no database connection, Q3).
func OdooFiles(ctx context.Context, env Env) (M, error) {
	pr := probes{}
	for _, name := range []string{"configs", "addons", "releases", "filestores"} {
		pr.ok(name)
	}
	configs := newCap(maxConfigs)
	for _, r := range configRefs(ctx, env) {
		if len(configs.items) >= maxConfigs {
			configs.count++
			continue
		}
		configs.add(configEntry(ctx, env, pr, r))
	}
	return fit(func() M { return M{"configs": configs.value(), "probes": pr.value()} }, configs)
}

// configRefs finds the configuration paths: the -c of each Odoo unit's command line, and the bind
// mount behind each Odoo container's configuration. Relative paths are ignored (the helper takes
// absolute ones only). A path found twice is one entry with both origins.
func configRefs(ctx context.Context, env Env) []configRef {
	var refs []configRef
	if sys, err := Systemd(ctx, env); err == nil {
		for _, it := range sys["units"].(M)["items"].([]any) {
			e := it.(M)
			if proc, ok := e["process"].(M); ok {
				if p, _ := proc["config_path"].(string); strings.HasPrefix(p, "/") {
					refs = append(refs, configRef{p, "systemd:" + e["unit"].(string)})
				}
			}
		}
	}
	var fromDocker []configRef
	containers(ctx, env, probes{}, nil, &fromDocker)
	for _, r := range fromDocker {
		if strings.HasPrefix(r.path, "/") {
			refs = append(refs, r)
		}
	}
	merged := map[string][]string{}
	var order []string
	for _, r := range refs {
		if _, seen := merged[r.path]; !seen {
			order = append(order, r.path)
		}
		merged[r.path] = append(merged[r.path], r.origin)
	}
	out := make([]configRef, 0, len(order))
	for _, p := range order {
		out = append(out, configRef{p, strings.Join(merged[p], ",")})
	}
	return out
}

func configEntry(ctx context.Context, env Env, pr probes, r configRef) M {
	e := M{"path": trim(r.path, 512), "origins": anys(strings.Split(r.origin, ","), 8), "version": unknownValue(), "edition": unknownValue()}
	data, err := env.H.ReadFile(ctx, r.path)
	if err != nil {
		if isAbsent(err, r.path) {
			e["status"] = "absent"
			return e
		}
		denial(e, pr, "configs", classify(err, r.path, kindFile))
		return e
	}
	e["status"] = StatusOK
	opts := ParseOptions(data)
	if unclearOptions(data, opts) {
		e["unclear"] = true
	}
	if strings.Contains(opts["db_name"], "://") { // it can hold a password
		delete(opts, "db_name")
	}
	fields, addons, secrets := configFields(opts)
	e["fields"], e["fields_source"], e["secret_keys"] = fields, "odoo_conf", secrets

	e["addons"], e["duplicates"] = addonDirs(ctx, env, pr, addons)
	for _, p := range addons {
		if isEnterprisePath(p) {
			e["edition"] = M{"value": "enterprise", "source": "addon_paths", "evidence": trim(p, 256)}
			break
		}
	}
	e["release"], e["version"] = release(ctx, env, pr, addons)

	dataDir, _ := fields["data_dir"].(string)
	stores, dbs := filestores(ctx, env, pr, dataDir), map[string][]any{}
	for _, it := range stores.items {
		name := it.(M)["database"].(string)
		dbs[name] = append(dbs[name], "filestore")
	}
	if name, _ := fields["db_name"].(string); name != "" && name != "False" {
		for _, n := range strings.Split(name, ",") {
			if n = strings.TrimSpace(n); n != "" {
				dbs[n] = append(dbs[n], "db_name")
			}
		}
	}
	e["filestores"] = stores.value()
	e["database_candidates"] = candidates(dbs)
	return e
}

// denial records a failed read on an entry and on its probe, with the pattern that would allow it.
func denial(e M, pr probes, probe string, o outcome) {
	pr.note(probe, o)
	e["status"], e["detail"] = o.status, o.detail
	if o.missing != "" {
		e["missing"] = anys([]string{o.missing}, 1)
	}
}

func unknownValue() M { return M{"value": "unknown", "source": ""} }

// isEnterprisePath: a path element named enterprise, or ending or starting with it
// (enterprise-addons, odoo_enterprise).
func isEnterprisePath(p string) bool {
	for _, part := range strings.Split(strings.ToLower(p), "/") {
		if part == "enterprise" || strings.HasPrefix(part, "enterprise-") || strings.HasSuffix(part, "-enterprise") || strings.HasSuffix(part, "_enterprise") {
			return true
		}
	}
	return false
}

// addonDirs lists every add-on path and reports its module count and the module names that appear
// in more than one of them (Odoo loads the first path's copy, so later ones are shadowed).
func addonDirs(ctx context.Context, env Env, pr probes, paths []string) (any, any) {
	list, seen, names := newCap(maxConfigs), map[string][]string{}, []string{}
	for _, p := range paths {
		ent := M{"path": trim(p, 256)}
		l, err := env.H.ListDir(ctx, p)
		switch {
		case err == nil:
			ent["status"], ent["listing_truncated"] = StatusOK, l.Truncated
			var n int64
			for _, d := range l.Entries {
				if (d.Type == "dir" || d.Type == "symlink") && !strings.HasPrefix(d.Name, ".") && !strings.HasPrefix(d.Name, "_") {
					n++
					if len(seen[d.Name]) == 0 {
						names = append(names, d.Name)
					}
					seen[d.Name] = append(seen[d.Name], p)
				}
			}
			ent["module_count"] = n
		case isDirAbsent(err, p):
			ent["status"] = "absent"
		default:
			denial(ent, pr, "addons", classify(err, p, kindDir))
		}
		list.add(ent)
	}
	dups := newCap(maxDuplicates)
	sort.Strings(names)
	for _, name := range names {
		if ps := seen[name]; len(ps) > 1 {
			dups.add(M{"module": trim(name, 128), "paths": anys(ps, maxListedPaths), "winner": trim(ps[0], 256), "shadowed": anys(ps[1:], maxListedPaths)})
		}
	}
	return list.value(), dups.value()
}

// release reads release.py of the tree the add-on paths point into (`<tree>/odoo/addons` or
// `<tree>/addons`) and returns the evidence and the version value. The file is parsed with a regular
// expression and never imported.
func release(ctx context.Context, env Env, pr probes, addons []string) (M, M) {
	for _, p := range addons {
		var file string
		switch {
		case strings.HasSuffix(p, "/odoo/addons"):
			file = strings.TrimSuffix(p, "/addons") + "/release.py"
		case strings.HasSuffix(p, "/addons"):
			file = path.Dir(p) + "/odoo/release.py"
		default:
			continue
		}
		ev := M{"path": trim(file, 256)}
		data, err := env.H.ReadFile(ctx, file)
		switch {
		case err == nil:
			if v, ok := releaseVersion(data); ok {
				ev["status"] = StatusOK
				return ev, M{"value": v, "source": "release_py", "evidence": trim(file, 256)}
			}
			denial(ev, pr, "releases", outcome{status: StatusError, detail: "no_version_info"})
		case isAbsent(err, file):
			ev["status"] = "absent"
			continue
		default:
			denial(ev, pr, "releases", classify(err, file, kindExact))
		}
		return ev, unknownValue()
	}
	return M{"status": "absent"}, unknownValue()
}

func filestores(ctx context.Context, env Env, pr probes, dataDir string) *capList {
	out := newCap(maxFilestores)
	if !strings.HasPrefix(dataDir, "/") {
		return out
	}
	dir := path.Join(dataDir, "filestore")
	l, err := env.H.ListDir(ctx, dir)
	if err != nil {
		if !isDirAbsent(err, dir) {
			pr.note("filestores", classify(err, dir, kindDir))
		}
		return out
	}
	for _, d := range l.Entries {
		if d.Type == "dir" {
			out.add(M{"path": trim(path.Join(dir, d.Name), 256), "database": trim(d.Name, 128), "verified": false})
		}
	}
	return out
}

func candidates(dbs map[string][]any) M {
	names := make([]string, 0, len(dbs))
	for n := range dbs {
		names = append(names, n)
	}
	sort.Strings(names)
	out := newCap(maxCandidates)
	for _, n := range names {
		out.add(M{"name": trim(n, 128), "sources": dbs[n], "verified": false})
	}
	return out.value()
}
