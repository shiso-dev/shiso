package jobs

import (
	"strings"
	"testing"
)

const plainContainer = `{"Id":"a1","Name":"/acme-odoo-1","Config":{"User":"odoo","Env":["PASSWORD=planted-secret"],"Labels":{"com.docker.compose.project.working_dir":"/srv/acme","com.docker.compose.project.config_files":"/srv/acme/compose.yaml"}},
"HostConfig":{"Privileged":false,"CapAdd":null,"Devices":[],"PidMode":"","UsernsMode":""},
"Mounts":[{"Type":"volume","Source":"/var/lib/docker/volumes/acme_data/_data","Destination":"/var/lib/odoo","RW":true},{"Type":"bind","Source":"/etc/localtime","Destination":"/etc/localtime","RW":false}]}`

func containerArgs(more ...string) []string {
	args := argsOf(append([]string{"--kind", "staging"}, more...)...)
	for i := range args {
		if args[i] == "--unit" {
			args[i], args[i+1] = "--container", "acme-odoo-1"
		}
	}
	return args
}

// Cases 4, 5 and 14 for a container. One that passes is refused too until the command can prepare it.
func TestDeployContainers(t *testing.T) {
	mount := func(source string, rw string) [2]string {
		return [2]string{`"Mounts":[`, `"Mounts":[{"Type":"bind","Source":"` + source + `","Destination":"/x","RW":` + rw + `},`}
	}
	const next = "cannot prepare a container yet"
	for name, c := range map[string]struct {
		change [2]string
		want   string
	}{
		"nothing wrong":            {[2]string{"", ""}, next},
		"no user":                  {[2]string{`"User":"odoo"`, `"User":""`}, "root"},
		"root":                     {[2]string{`"User":"odoo"`, `"User":"root:odoo"`}, "root"},
		"root's number":            {[2]string{`"User":"odoo"`, `"User":"0"`}, "root"},
		"root's number, padded":    {[2]string{`"User":"odoo"`, `"User":"00:1"`}, "root"},
		"privileged":               {[2]string{`"Privileged":false`, `"Privileged":true`}, "privileged"},
		"capability":               {[2]string{`"CapAdd":null`, `"CapAdd":["CAP_NET_BIND_SERVICE","SYS_ADMIN"]`}, "SYS_ADMIN"},
		"low ports":                {[2]string{`"CapAdd":null`, `"CapAdd":["NET_BIND_SERVICE"]`}, next},
		"device":                   {[2]string{`"Devices":[]`, `"Devices":[{"PathOnHost":"/dev/sda"}]`}, "device"},
		"processes of the host":    {[2]string{`"PidMode":""`, `"PidMode":"host"`}, "PidMode"},
		"users of the host":        {[2]string{`"UsernsMode":""`, `"UsernsMode":"host"`}, "UsernsMode"},
		"Docker's socket":          {mount("/var/run/docker.sock", "false"), "Docker socket"},
		"the folder of the socket": {mount("/run", "false"), "Docker socket"},
		"the whole disk":           {mount("/", "true"), "mounts /"},
		"/etc":                     {mount("/etc", "true"), "mounts /etc"},
		"/etc, read-only":          {mount("/etc", "false"), next},
		"a file in /etc":           {mount("/etc/odoo/odoo.conf", "true"), next},
		"cron":                     {mount("/etc/cron.d", "true"), "mounts /etc/cron.d"},
		"SHISO's folder":           {mount("/opt/shiso/envs/41", "true"), "mounts /opt/shiso/envs/41"},
		"the Compose folder":       {mount("/srv/acme", "true"), "mounts /srv/acme"},
		"the folder above it":      {mount("/srv", "true"), "mounts /srv"},
		"the Compose file":         {mount("/srv/acme/compose.yaml", "true"), "mounts /srv/acme/compose.yaml"},
		"add-ons beside the file":  {mount("/srv/acme/addons", "true"), next},
	} {
		w := newWorld(t)
		w.containers = "[" + strings.Replace(plainContainer, c.change[0], c.change[1], 1) + "]"
		w.refuses(name, c.want, containerArgs())
	}
	other := strings.NewReplacer(`"a1"`, `"b2"`, "/acme-odoo-1", "/other-1", "acme_data", "other_data").Replace(plainContainer)
	for name, c := range map[string][2]string{
		"equal user numbers":      {other, next},
		"its volume":              {strings.Replace(other, "other_data", "acme_data", 1), "other-1"},
		"its volume, read-only":   {strings.Replace(strings.Replace(other, "other_data", "acme_data", 1), `"RW":true`, `"RW":false`, 1), "other-1"},
		"a folder above it":       {strings.Replace(other, "/var/lib/docker/volumes/other_data/_data", "/var/lib", 1), "other-1"},
		"the container is absent": {"", "acme-odoo-1"},
	} {
		w := newWorld(t)
		w.containers = "[" + plainContainer + "," + c[0] + "]"
		if c[0] == "" {
			w.containers = "[" + other + "]"
		}
		w.refuses(name, c[1], append(containerArgs(), "--accept-rules"))
	}
	w := newWorld(t)
	w.containers = "[" + plainContainer + "]"
	w.refuses("a service and a container", "--container", append(argsOf(), "--container", "acme-odoo-1"))
	w.refuses("a name with a path", "--container", append(containerArgs(), "--container", "../x"))
}
