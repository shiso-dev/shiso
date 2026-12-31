// Package parts lists what an installed agent puts on a server: what goes when the agent is taken off it,
// and what stays, with the reason. Whoever adds a path adds it here; a test compares the list with
// the installer and the agent.
package parts

import "strings"

// Part is one piece of the installation. A path that ends in * stands for everything that begins like it.
type Part struct {
	Name    string
	Deleted []string // also everything below it
	Stays   []string
	Why     string // why that stays
}

const units = "/etc/systemd/system/"

// All is every part, in the order in which they are taken away.
var All = []Part{
	{Name: "updater", Deleted: []string{
		units + "shiso-agent-update.path", units + "shiso-agent-update.service", "/var/lib/shiso-agent-update",
	}},
	{Name: "jobs", Deleted: []string{
		units + "shiso-job-*", units + "shiso-agent.service.d/shiso-jobs.conf",
		"/etc/shiso-agent/jobs", "/var/lib/shiso-jobs", "/var/lib/shiso-deploy", "/var/lib/shiso-closed", "/var/lib/shiso-restoretest", "/var/lib/shiso-setup", "/run/shiso-job*",
	}, Stays: []string{"/opt/shiso/envs"}, Why: "Odoo runs from it"},
	{Name: "helper", Deleted: []string{
		units + "shiso-agent-helper.service", "/run/shiso-agent-helper", "/usr/local/bin/shiso-agent-helper*",
	}},
	{Name: "agent", Deleted: []string{
		units + "shiso-agent.service",
		"/var/lib/shiso-agent", "/var/lib/shiso-agent-new", "/var/lib/shiso-agent-old",
		"/etc/shiso-agent/enrolled.json", "/etc/shiso-agent",
		"/run/shiso-agent-install.lock",
		"/usr/local/bin/shiso-agent", "/usr/local/bin/shiso-agent.new", "/usr/local/bin/shiso-agent.prev", Restic + "*",
	}},
}

// Paths are all of them. A * at the end is left away.
func Paths() (all []string) {
	for _, p := range All {
		for _, own := range append(append([]string{}, p.Deleted...), p.Stays...) {
			all = append(all, strings.TrimSuffix(own, "*"))
		}
	}
	return all
}

// Named reports whether a part has the path or a folder above it. /opt/shiso itself only leads to one.
func Named(path string) bool {
	for _, p := range All {
		for _, own := range append(append([]string{}, p.Deleted...), p.Stays...) {
			prefix, open := strings.CutSuffix(own, "*")
			if path == own || open && strings.HasPrefix(path, prefix) || strings.HasPrefix(path, own+"/") || path == "/opt/shiso" {
				return true
			}
		}
	}
	return false
}
