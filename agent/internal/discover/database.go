package discover

import (
	"context"
	"encoding/json"
	"net/netip"
	"path"
	"regexp"
	"slices"
	"strings"
)

// What says which PostgreSQL server and which databases an Odoo uses, beside its configuration
// file. Only the values below leave the server, and only in their plain form: a database name can
// be a URL with a password. Whatever else sets one of them makes the answer `unclear`.

const maxNames = 32 // of one container in one network

// databaseOptions are Odoo's options, by the name that is sent.
var databaseOptions = map[string]string{"--db_host": "db_host", "--db_port": "db_port", "-d": "database", "--database": "database", "--db-filter": "dbfilter"}

// imageVariables are read by the start script of the official image only; the others by Odoo itself
// or by the PostgreSQL library.
var (
	imageVariables = map[string]string{"HOST": "db_host", "DB_PORT_5432_TCP_ADDR": "db_host", "PORT": "db_port", "DB_PORT_5432_TCP_PORT": "db_port"}
	odooVariables  = map[string]string{"PGHOST": "db_host", "PGPORT": "db_port", "PGDATABASE": "database", "ODOO_DBFILTER": "dbfilter"}
)

var (
	otherVariable  = regexp.MustCompile(`^(?:PGHOSTADDR|PGSERVICE|PGSERVICEFILE)$`)
	namesVariable  = regexp.MustCompile(`\b(?:PGHOST|PGHOSTADDR|PGSERVICE|PGSERVICEFILE|PGPORT|PGDATABASE|ODOO_DBFILTER)\b`)
	unitAssignment = regexp.MustCompile(`"([^"]*)"|'([^']*)'|(\S+)`)
	escaped        = regexp.MustCompile(`\\[xuU0-7]`) // can spell any name
	hostName       = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.-]{0,252}$`)
	portNumber     = regexp.MustCompile(`^[0-9]{1,5}$`)
	databaseNames  = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.,-]{0,254}$`)
	oneName        = regexp.MustCompile(`^\^?[A-Za-z0-9_-]{1,63}\$$`)
	pythonName     = regexp.MustCompile(`^python[0-9.]*$`)
	scriptLine     = regexp.MustCompile(`(?m)^\s*(db_host|db_port)\s*=`) // as the start script looks for them
)

// plain is the value as it may leave the server.
func plain(option, value string) (string, bool) {
	switch option {
	case "db_host":
		_, err := netip.ParseAddr(value)
		return value, err == nil || hostName.MatchString(value) || plainPath.MatchString(value)
	case "db_port":
		return value, portNumber.MatchString(value)
	case "database":
		return value, databaseNames.MatchString(value)
	}
	if oneName.MatchString(value) {
		return value, true
	}
	return ".*", true // a filter that fits more than one name: which, is a client's text
}

type databaseSays struct {
	command, variables M
	unclear            bool
}

func (s *databaseSays) set(where M, key, option, value string) {
	value, ok := plain(option, value)
	if old, twice := where[key]; !ok || twice && old != value {
		s.unclear = true
		return
	}
	where[key] = value
}

// readCommand takes Odoo's own arguments. Odoo also accepts the start of a long option's name.
func (s *databaseSays) readCommand(argv []string) {
	for i := 0; i < len(argv); i++ {
		name, value, has := strings.Cut(argv[i], "=")
		if len(argv[i]) > 2 && strings.HasPrefix(argv[i], "-d") {
			name, value, has = "-d", argv[i][2:], true
		}
		option, known := databaseOptions[name]
		switch {
		case known && has:
			s.set(s.command, option, option, value)
		case known && i+1 < len(argv):
			i++
			s.set(s.command, option, option, argv[i])
		case known, strings.HasPrefix(name, "-D"):
			s.unclear = true
		case len(name) > 2 && strings.HasPrefix(name, "--"):
			for long := range databaseOptions {
				s.unclear = s.unclear || strings.HasPrefix(long, name)
			}
			s.unclear = s.unclear || strings.HasPrefix("--data-dir", name)
		}
	}
}

// readVariable takes one variable. An empty PG variable is not the same as none, in some versions.
func (s *databaseSays) readVariable(name, value string, script bool) {
	if option, ok := odooVariables[name]; ok {
		s.set(s.variables, name, option, value)
	} else if option, ok := imageVariables[name]; ok && script && value != "" {
		s.set(s.variables, name, option, value)
	} else if otherVariable.MatchString(name) {
		s.unclear = true
	}
}

// addTo puts the answer beside the option names of a command line. `config` among those: nobody can
// tell which configuration file counts.
func (s *databaseSays) addTo(command M, script bool, ownNames []any) {
	names, _ := command["option_names"].([]any)
	s.unclear = s.unclear || slices.Contains(names, any("config"))
	command["database"] = M{"command": s.command, "variables": s.variables, "script": script, "unclear": s.unclear, "own_names": ownNames}
}

// addUnitDatabase reads the command line of a unit's process and the lines of its files. `unread`:
// something that is not among them can set things too.
func addUnitDatabase(process M, argv []string, lines []unitLine, unread bool) {
	s := databaseSays{command: M{}, variables: M{}, unclear: unread}
	s.readCommand(argv[min(1, len(argv)):])
	set := map[string]string{} // the later assignment wins
	var start []string
	for _, l := range lines {
		if l.directive == "ExecStart" {
			start = startWords(l.value)
		}
		if l.directive != "Environment" {
			s.unclear = s.unclear || seesAnother(l)
			continue
		}
		bare := strings.NewReplacer(`"`, "", `'`, "").Replace(l.text)
		s.unclear = s.unclear || escaped.MatchString(l.value) ||
			(quoteTouches(l.value) || strings.Contains(l.value, `\`)) && namesVariable.MatchString(bare)
		for _, m := range unitAssignment.FindAllStringSubmatch(l.value, -1) {
			name, value, _ := strings.Cut(m[1]+m[2]+m[3], "=")
			set[name] = value
		}
	}
	for name, value := range set {
		s.readVariable(name, value, false)
	}
	// a script or a shell can set anything, and after `exec` the process does not show it
	s.unclear = s.unclear || !runsOdoo(start) || !stillRuns(start, argv)
	s.addTo(process, false, []any{})
}

// seesAnother: the line gives the process another network, other files or other variables than a
// reader of this server's settings would think.
func seesAnother(l unitLine) bool {
	switch l.directive {
	case "EnvironmentFile", "PAMName", "NetworkNamespacePath", "RootDirectory", "RootImage", "BindPaths", "BindReadOnlyPaths":
		return true
	case "PrivateNetwork":
		return !slices.Contains([]string{"no", "false", "off", "0"}, strings.ToLower(l.value))
	}
	return namesVariable.MatchString(l.text)
}

// startWords are the words of an ExecStart= value, without systemd's prefixes.
func startWords(value string) []string {
	var words []string
	for _, m := range unitAssignment.FindAllStringSubmatch(value, -1) {
		word := m[1] + m[2] + m[3]
		if len(words) == 0 {
			word = strings.TrimLeft(word, "-@:+!")
		}
		words = append(words, strings.Trim(word, `"'`))
	}
	return words
}

// quoteTouches: a quoted part touches other text, so systemd can make words of it in another way.
func quoteTouches(value string) bool {
	blank := func(i int) bool { return i < 0 || i >= len(value) || value[i] == ' ' || value[i] == '\t' }
	for _, m := range unitAssignment.FindAllStringSubmatchIndex(value, -1) {
		unquoted := m[6] >= 0 && strings.ContainsAny(value[m[0]:m[1]], `"'`)
		if unquoted || !blank(m[0]-1) || !blank(m[1]) {
			return true
		}
	}
	return false
}

// addContainerDatabase: whether the official start script runs Odoo (it is only then that HOST counts),
// or Odoo runs directly. Any other start program can set what it likes.
func addContainerDatabase(command M, d dockerInspected) {
	s := databaseSays{command: M{}, variables: M{}}
	argv := append(append([]string{}, d.Config.Entrypoint...), d.Config.Cmd...)
	script := len(argv) > 1 && argv[0] == "/entrypoint.sh" && (argv[1] == "odoo" || strings.HasPrefix(argv[1], "-"))
	switch {
	case script:
		s.readCommand(argv[1:])
	case runsOdoo(argv):
		s.readCommand(argv[1:])
	default:
		s.unclear = true
	}
	for _, kv := range d.Config.Env {
		name, value, _ := strings.Cut(kv, "=")
		s.readVariable(name, value, script)
	}
	for _, m := range d.Mounts {
		s.unclear = s.unclear || slices.Contains([]string{"/entrypoint.sh", "/etc", "/etc/hosts", "/etc/resolv.conf", "/etc/nsswitch.conf"}, path.Clean(m.Destination))
	}
	// what the container's own file of hosts says comes before Docker's names
	names := map[string]bool{d.Config.Hostname: true}
	for _, h := range d.HostConfig.ExtraHosts {
		name, _, _ := strings.Cut(strings.Replace(h, "=", ":", 1), ":")
		names[name] = true
	}
	for _, l := range d.HostConfig.Links {
		names[path.Base(l)] = true
	}
	own, all := sortedNames(names)
	s.unclear = s.unclear || !all
	s.addTo(command, script, own)
}

func runsOdoo(argv []string) bool {
	return len(argv) > 0 && (isOdoo(argv[0]) || len(argv) > 1 && pythonName.MatchString(path.Base(argv[0])) && isOdoo(argv[1]))
}

func isOdoo(p string) bool { b := path.Base(p); return b == "odoo" || b == "odoo-bin" }

// stillRuns: the Odoo that a start line (one that `runsOdoo` accepts) names stands in the process's
// command line. A wrapper of that name leaves another path there. Where systemd fills the word in
// (a bare name, `%i`, a variable), only the last part can be compared.
func stillRuns(start, argv []string) bool {
	word := start[0]
	if !isOdoo(word) {
		word = start[1]
	}
	filled := !strings.Contains(word, "/") || strings.ContainsAny(word, "%$")
	return slices.ContainsFunc(argv, func(a string) bool {
		return a == word || filled && path.Base(a) == path.Base(word)
	})
}

// sortedNames, and whether there was room for all of them.
func sortedNames(names map[string]bool) ([]any, bool) {
	out := []string{}
	for n := range names {
		if n != "" {
			out = append(out, trim(n, 256))
		}
	}
	slices.Sort(out)
	return anys(out, maxNames), len(out) <= maxNames
}

// endpoints are the names a container answers to and its addresses, for each of its networks; nil
// when they are too many: a list that was cut would say that nobody else has a name.
func endpoints(l dockerListed, d dockerInspected) []any {
	networks := make([]string, 0, len(d.NetworkSettings.Networks))
	for n := range d.NetworkSettings.Networks {
		networks = append(networks, n)
	}
	slices.Sort(networks)
	out := []any{}
	for _, n := range networks {
		at := d.NetworkSettings.Networks[n]
		names := map[string]bool{containerName(l): true, trim(l.ID, 12): true}
		for _, name := range append(at.Aliases, at.DNSNames...) {
			names[name] = true
		}
		sorted, all := sortedNames(names)
		if !all || len(out) == 16 || len(n) > 128 {
			return nil
		}
		addresses, gateways := []any{}, []any{}
		for _, a := range []struct {
			ip      string
			prefix  int
			gateway string
		}{{at.IPAddress, at.IPPrefixLen, at.Gateway}, {at.GlobalIPv6Address, at.GlobalIPv6PrefixLen, at.IPv6Gateway}} {
			if ip, err := netip.ParseAddr(a.ip); err == nil {
				addresses = append(addresses, netip.PrefixFrom(ip, a.prefix).String())
			}
			if ip, err := netip.ParseAddr(a.gateway); err == nil {
				gateways = append(gateways, ip.String())
			}
		}
		out = append(out, M{"network": n, "names": sorted, "addresses": addresses, "gateways": gateways})
	}
	return out
}

// alone says whether no other server's containers share this one's networks, as they do in a swarm.
func alone(ctx context.Context, env Env) bool {
	status, body, err := env.H.DockerGet(ctx, "/info")
	var info struct {
		Swarm struct{ LocalNodeState string }
	}
	return err == nil && status == 200 && json.Unmarshal(body, &info) == nil && info.Swarm.LocalNodeState == "inactive"
}

// named says whether a container is in a network where others find it by a name.
func (l dockerListed) named() bool {
	for n := range l.NetworkSettings.Networks {
		if n != "bridge" && n != "host" && n != "none" {
			return true
		}
	}
	return false
}

// isPostgres: the images of PostgreSQL, pgvector and others have no label in common, but these two
// variables. Only that they are there is sent.
func isPostgres(d dockerInspected) bool {
	has := func(name string) bool {
		return slices.ContainsFunc(d.Config.Env, func(kv string) bool { return strings.HasPrefix(kv, name+"=") })
	}
	return has("PG_MAJOR") && has("PGDATA")
}

// unclearOptions: Odoo or the start script can read something else here than ParseOptions does.
func unclearOptions(data []byte, opts map[string]string) bool {
	for _, m := range scriptLine.FindAllSubmatch(data, -1) {
		if _, ok := opts[string(m[1])]; !ok {
			return true
		}
	}
	return CheckOptions(data) != nil || strings.Contains(opts["db_name"], "://")
}
