package jobs

// What the code of an Odoo could reach that belongs to no Odoo, or that nobody can look at: through the role of its
// odoo.conf, and through every other role that its system user can become on any PostgreSQL of this server. Such a
// finding refuses a deploy, unless the administrator of the server allowed it (databases.go). The rules of a login are
// read and never tried, and on the strict side: the order of the lines, their address and database are not followed.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"syscall"
)

// finding is one such thing, as the server's exception names it: it has no words that change from one look to the next.
type finding struct {
	Server    string `json:"server"` // the folder of the socket, or the address, and the port
	Role      string `json:"role"`
	Database  string `json:"database"`
	Superuser bool   `json:"superuser"`
	Unclear   string `json:"unclear"` // why nobody can look
}

// realFolder is a folder of this server without the links on the way, so that one server has one name.
func (s server) realFolder(dir string) string {
	real, err1 := filepath.EvalSymlinks(s.at(dir))
	root, err2 := filepath.EvalSymlinks(s.at("/"))
	if err1 != nil || err2 != nil {
		return dir
	}
	if rest := strings.TrimPrefix(real, root); strings.HasPrefix(rest, "/") {
		return rest
	}
	return "/" + strings.TrimPrefix(real, root)
}

func (s server) serverOf(set odooSettings) string {
	return s.realFolder(set.Socket) + ":" + strconv.Itoa(set.Port)
}

// postgresName is the user that PostgreSQL runs as here: the one that the yes for the server names.
func (s server) postgresName() string {
	if y, err := s.readYes(); err == nil {
		return y.Postgres
	}
	return postgresDefault
}

func (s server) postgresUser(ctx context.Context) (accountOf, error) {
	return s.account(ctx, s.postgresName())
}

// aboutDB is what a database says about itself, from the catalog only: a question to a table could run its owner's code.
type aboutDB struct {
	Odoo    bool   // it has Odoo's table of modules, and the table is its owner's
	Empty   bool   // nothing that somebody made is in it, and no role owns anything there
	Foreign string // a foreign server for which it keeps a login
}

const aboutQuery = `SELECT json_build_object(
 'odoo', EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_database d ON d.datname = current_database()
  WHERE n.nspname = 'public' AND c.relname = 'ir_module_module' AND c.relkind = 'r' AND c.relowner = d.datdba),
 'empty', NOT EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_toast')
  AND NOT EXISTS (SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname NOT IN ('pg_catalog', 'information_schema'))
  AND NOT EXISTS (SELECT FROM pg_largeobject_metadata)
  AND NOT EXISTS (SELECT FROM pg_shdepend WHERE deptype = 'o' AND dbid = (SELECT oid FROM pg_database WHERE datname = current_database())),
 'foreign', coalesce((SELECT min(srvname) FROM pg_user_mappings), ''))`

func (s server) about(ctx context.Context, owner int, set odooSettings, database string) (a aboutDB, err error) {
	err = s.ask(ctx, owner, set, database, aboutQuery, &a)
	return a, err
}

// foreignLogin: a login that a database keeps for another server leads where nobody looks.
func (s server) foreignLogin(set odooSettings, role, database, server string) reached {
	called, line := calledLike(database)
	name, more := calledLike(server)
	return reached{what: "unknown", text: fmt.Sprintf("the database %s keeps a login for the foreign server %s, and nobody can see from here what it opens", called, name), lines: line + more,
		beyond: &finding{Server: s.serverOf(set), Role: role, Database: database, Unclear: "foreign " + server}}
}

// outsideDatabase is one beside the list that a role reaches, or a listed one that is not its own: an Odoo's is shown,
// anything else is refused.
func (s server) outsideDatabase(ctx context.Context, pg cluster, set odooSettings, role, database, text string) []reached {
	called, line := calledLike(database)
	r := reached{what: "database:" + strings.Trim(called, `"`), text: text, lines: line}
	at := finding{Server: s.serverOf(set), Role: role, Database: database}
	a, err := s.about(ctx, pg.owner, set, database)
	if err != nil {
		at.Unclear = "database"
		r.text, r.beyond = fmt.Sprintf("%s, and nobody can say whether it is an Odoo's: %v", text, err), &at
		return []reached{r}
	}
	if !a.Odoo {
		r.text, r.beyond = text+", and it is no database of an Odoo's", &at
	}
	if a.Foreign != "" {
		return []reached{r, s.foreignLogin(set, role, database, a.Foreign)}
	}
	return []reached{r}
}

// A line of /proc/net/unix: six fields, the fourth one the flags, the number of the inode padded with spaces, and the
// path, which can hold one.
var socketLine = regexp.MustCompile(`^\S+ \S+ \S+ (\S+) \S+ \S+ *[0-9]+ (/.*)/\.s\.PGSQL\.([0-9]{1,5})$`)

const listening = "00010000" // the flags of a socket that takes connections; those that it took have its path too

// sockets are those of every PostgreSQL that listens here, also one that no package knows of. twice: those on whose path
// two listen, so that one of the two has no file here.
func (s server) sockets() (all, twice []odooSettings, err error) {
	text, err := os.ReadFile(s.at("/proc/net/unix"))
	if err != nil {
		return nil, nil, err
	}
	listeners := map[string]int{}
	for _, line := range strings.Split(string(text), "\n") {
		if m := socketLine.FindStringSubmatch(line); m != nil {
			port, _ := strconv.Atoi(m[3])
			set := odooSettings{Socket: s.realFolder(m[2]), Port: port}
			all = append(all, set)
			if m[1] == listening {
				if listeners[set.String()]++; listeners[set.String()] == 2 {
					twice = append(twice, set)
				}
			}
		}
	}
	slices.SortFunc(all, func(a, b odooSettings) int { return strings.Compare(a.String(), b.String()) })
	return slices.CompactFunc(all, sameSocket), twice, nil
}

func sameSocket(a, b odooSettings) bool { return a.Socket == b.Socket && a.Port == b.Port }

// otherLogins is what this system user reaches as another role than that of the list, on every PostgreSQL of this server.
func (s server) otherLogins(ctx context.Context, l List, who accountOf) (found []reached) {
	unclear := func(set odooSettings, role, why, text string) {
		found = append(found, reached{what: "unknown", text: text, beyond: &finding{Server: s.serverOf(set), Role: role, Unclear: why}})
	}
	all, twice, err := s.sockets()
	if err != nil {
		unclear(l.database(), "", "sockets", "nobody can say which PostgreSQL servers listen here: "+err.Error())
		return found
	}
	postgres, err := s.postgresUser(ctx)
	if err != nil {
		unclear(l.database(), "", "postgres-user", err.Error())
		return found
	}
	var asked []fs.FileInfo
	var gone []odooSettings
	listed := !filepath.IsAbs(l.Socket) // a server elsewhere has no socket here
	for _, set := range all {
		path := fmt.Sprintf("%s/.s.PGSQL.%d", set.Socket, set.Port)
		at := s.serverOf(set)
		main := at == s.serverOf(l.database())
		info, err := os.Lstat(s.at(path)) // a link is not followed: whoever made it chooses where it leads
		hidden := errors.Is(err, fs.ErrNotExist)
		if hidden { // the job has a /tmp of its own
			info, err = os.Lstat(s.at("/proc/1/root" + path))
		}
		if errors.Is(err, fs.ErrNotExist) {
			if !main { // the list's own is said below
				gone = append(gone, set)
			}
			continue
		}
		listed = listed || main
		if err != nil {
			unclear(set, "", "socket", fmt.Sprintf("a PostgreSQL at port %d cannot be looked at", set.Port))
			continue
		}
		owner := strconv.Itoa(int(info.Sys().(*syscall.Stat_t).Uid))
		shown := strconv.Quote(path)
		if checkPath("socket", path) != nil { // any user chooses it, and it could be a line to paste
			shown = fmt.Sprintf("of port %d in a folder with an odd name", set.Port)
		}
		why, wrong := "", ""
		switch {
		case info.Mode()&fs.ModeSocket == 0:
			why, wrong = "socket-owner", "is not a socket"
		case owner != postgres.uid:
			why, wrong = "socket-owner", "is not one of PostgreSQL's user "+postgres.name
		case !hidden:
			if holder, safe := s.socketFolder(set.Socket, postgres.uid); !safe {
				why, wrong, owner = "socket-folder", "lies in a folder that anybody can change, or somebody else", holder
			}
		}
		switch {
		case wrong != "" && main: // the look at the databases of the list says so
		case wrong != "":
			// Any user can make such a socket, and it must not hold up his neighbours.
			text := fmt.Sprintf("the socket %s %s, so it was not asked", shown, wrong)
			if s.ofOdoo(ctx, owner, who) {
				found = append(found, reached{what: "unknown", text: text})
			} else {
				unclear(set, "", why, text+": nobody can say what answers there")
			}
		case hidden:
			unclear(set, "", "hidden", fmt.Sprintf("the PostgreSQL at %s cannot be seen from here", at))
		case !slices.ContainsFunc(asked, func(o fs.FileInfo) bool { return os.SameFile(o, info) }):
			asked = append(asked, info)
			uid, _ := strconv.Atoi(postgres.uid)
			found = append(found, s.loginsOn(ctx, cluster{owner: uid}, set, l, who, main)...)
		}
	}
	found = append(found, s.stillListening(gone, twice)...)
	if !listed {
		at := s.serverOf(l.database())
		if !namedServer(l.Socket) { // db_host is a client's
			at = "that db_host names"
		}
		unclear(l.database(), "", "no-socket", fmt.Sprintf("the socket of the PostgreSQL at %s is not among those that listen, so nobody can say who else may log in there", at))
	}
	return found
}

// stillListening says of the sockets that were not found, and of those on whose path two listen, those that are listed
// all the same: a PostgreSQL in a container on this network has its file in the container. They are one finding, and it
// refuses nothing.
func (s server) stillListening(gone, twice []odooSettings) []reached {
	if len(gone)+len(twice) == 0 {
		return nil
	}
	now, nowTwice, err := s.sockets()
	if err != nil {
		now, nowTwice = gone, twice
	}
	var ports []string
	add := func(sets, listed []odooSettings) {
		for _, set := range sets {
			port := strconv.Itoa(set.Port)
			if slices.ContainsFunc(listed, func(o odooSettings) bool { return sameSocket(o, set) }) && !slices.Contains(ports, port) {
				ports = append(ports, port)
			}
		}
	}
	add(gone, now)
	add(twice, nowTwice)
	if len(ports) == 0 {
		return nil
	}
	more := ""
	if len(ports) > openMax {
		ports, more = ports[:openMax], " and others"
	}
	return []reached{{what: "unknown", text: fmt.Sprintf("a PostgreSQL listens at port %s%s whose socket cannot be found here, for example one in a container: nobody can say who may log in there", strings.Join(ports, ", "), more)}}
}

// socketFolder: only PostgreSQL's user or root can put another socket in the place of this one. It also gives whose
// folder it is.
func (s server) socketFolder(dir, postgres string) (holder string, safe bool) {
	info, err := os.Lstat(s.at(dir))
	if err != nil || !info.IsDir() {
		return "", false
	}
	holder = strconv.Itoa(int(info.Sys().(*syscall.Stat_t).Uid))
	ours := holder == strconv.Itoa(s.uid)
	if info.Mode()&fs.ModeSticky != 0 && ours { // /tmp: whoever made a file there is the only one who can replace it
		return holder, true
	}
	return holder, info.Mode().Perm()&0o002 == 0 && s.parents(dir) == nil && (ours || holder == postgres)
}

// database is where the list says that its databases are.
func (l List) database() odooSettings { return odooSettings{Socket: l.Socket, Port: l.Port} }

// ofOdoo: the user is SHISO's agent, or runs an Odoo.
func (s server) ofOdoo(ctx context.Context, uid string, who accountOf) bool {
	if uid == who.uid {
		return true
	}
	if conf, err := s.helperConfig(); err == nil {
		if agent, err := s.account(ctx, conf.AgentUser); err == nil && agent.uid == uid {
			return true
		}
	}
	names, err := s.everyService(ctx)
	if err != nil {
		return false
	}
	all, err := s.units(ctx, names...)
	if err != nil {
		return false
	}
	for _, p := range all {
		if !slices.ContainsFunc(startLines(p), startsOdoo) {
			continue
		}
		if user, err := s.account(ctx, p.one("User")); err == nil && user.uid == uid {
			return true
		}
	}
	return false
}

// loginsOn judges one PostgreSQL. main: it is the one of the list, whose role is judged already.
func (s server) loginsOn(ctx context.Context, pg cluster, set odooSettings, l List, who accountOf, main bool) (found []reached) {
	at := s.serverOf(set)
	unclear := func(role, why, text string) {
		found = append(found, reached{what: "unknown", text: text, beyond: &finding{Server: at, Role: role, Unclear: why}})
	}
	rules, err := s.readRules(ctx, pg.owner, set)
	if err != nil {
		text := "nobody can say who may log in to the PostgreSQL at " + at
		if !main { // for the one of the list the look at its databases says why
			text += ": " + err.Error()
		}
		unclear("", "rules", text)
		return found
	}
	roles, doubts := rules.rolesOf(who.name)
	for _, d := range doubts {
		unclear("", d.why, fmt.Sprintf("nobody can say as whom %s can log in to the PostgreSQL at %s: %s", who.name, at, d.text))
	}
	if main {
		roles = slices.DeleteFunc(roles, func(r string) bool { return r == l.Role })
	}
	if len(roles) > openMax {
		unclear("", "many-roles", fmt.Sprintf("%s can log in to the PostgreSQL at %s as more roles than can be judged", who.name, at))
		roles = roles[:openMax]
	}
	var listed []string
	if main {
		listed = l.Databases
	}
	for _, role := range roles {
		if !account.MatchString(role) { // somebody else chose it, and it would go into a question
			shown, line := calledLike(role)
			found = append(found, reached{what: "unknown", text: fmt.Sprintf("%s can log in to the PostgreSQL at %s as the role %s, which has a name that cannot be asked about", who.name, at, shown),
				lines: line, beyond: &finding{Server: at, Role: role, Unclear: "role-name"}})
			continue
		}
		c, err := s.roleOf(ctx, pg.owner, set, role)
		as := fmt.Sprintf("%s can log in to the PostgreSQL at %s as the role %s", who.name, at, role)
		switch {
		case err != nil:
			unclear(role, "cannot-ask", as+", and nobody can say what that role reaches: "+err.Error())
			continue
		case !c.found:
			continue
		case c.super:
			found = append(found, reached{what: "unknown", text: as + ", a superuser: he can also start programs as PostgreSQL's own user", beyond: &finding{Server: at, Role: role, Superuser: true}})
			continue
		}
		if main { // another role can be a member of ours
			c.databases = s.withoutCopies(l, c.databases)
		}
		for _, d := range c.databases {
			if d.reached && !slices.Contains(listed, d.name) {
				called, _ := calledLike(d.name)
				found = append(found, s.outsideDatabase(ctx, c, set, role, d.name, as+", which reaches the database "+called)...)
			}
		}
		set.Role = role
		open := s.openToAll(ctx, c, set, &List{Databases: listed})
		if !main { // the same names can be on two servers
			for i := range open {
				open[i].text = fmt.Sprintf("on the PostgreSQL at %s: %s", at, open[i].text)
			}
		}
		found = append(found, open...)
	}
	return found
}

// loginRules are what a PostgreSQL says about who may log in.
type loginRules struct {
	Version int
	Stale   bool     // a file is newer than what is loaded
	Files   []string // pg_hba.conf and pg_ident.conf
	Ident   string   // the second one, before PostgreSQL 15
	Rules   []struct {
		Type      string
		Databases []string `json:"database"`
		Method    string   `json:"auth_method"`
		Users     []string `json:"user_name"`
		Options   []string
		Error     string
		File      string `json:"file_name"`
	}
	Roles []struct {
		Name   string
		Groups []string
	}
	maps []identLine
}

type identLine struct {
	Name   string `json:"map_name"`
	System string `json:"sys_name"`
	Role   string `json:"pg_username"`
	Error  string
	File   string `json:"file_name"`
}

const (
	rulesQuery = `SELECT jsonb_build_object('version', current_setting('server_version_num')::int,
 'stale', (pg_stat_file(current_setting('hba_file'))).modification > pg_conf_load_time() OR (pg_stat_file(current_setting('ident_file'))).modification > pg_conf_load_time(),
 'files', jsonb_build_array(current_setting('hba_file'), current_setting('ident_file')),
 'ident', CASE WHEN current_setting('server_version_num')::int < 150000 THEN pg_read_file(current_setting('ident_file')) END,
 'rules', coalesce((SELECT jsonb_agg(to_jsonb(r)) FROM pg_hba_file_rules r), '[]'::jsonb),
 'roles', coalesce((SELECT jsonb_agg(jsonb_build_object('name', r.rolname, 'groups', (SELECT jsonb_agg(g.rolname) FROM pg_roles g WHERE pg_has_role(r.oid, g.oid, 'MEMBER'))) ORDER BY r.rolname)
  FROM pg_roles r WHERE r.rolcanlogin), '[]'::jsonb))`
	// The view is there from PostgreSQL 15 on, and a question that names it does not work before.
	mapsQuery = `SELECT coalesce(jsonb_agg(to_jsonb(m)), '[]'::jsonb) FROM pg_ident_file_mappings m`
)

func (s server) readRules(ctx context.Context, owner int, set odooSettings) (r loginRules, err error) {
	if err := s.ask(ctx, owner, set, "postgres", rulesQuery, &r); err != nil {
		return r, err
	}
	if len(r.Files) != 2 {
		return r, errors.New("its answer is not understood")
	}
	if r.Version >= 150000 {
		return r, s.ask(ctx, owner, set, "postgres", mapsQuery, &r.maps)
	}
	for _, line := range strings.Split(r.Ident, "\n") {
		line, _, _ = strings.Cut(line, "#")
		switch f := strings.Fields(strings.ReplaceAll(line, `"`, "")); len(f) {
		case 0:
		case 3:
			r.maps = append(r.maps, identLine{Name: f[0], System: f[1], Role: f[2]})
		default:
			r.maps = append(r.maps, identLine{Error: "not three words"})
		}
	}
	return r, nil
}

type doubt struct{ why, text string }

// rolesOf are the roles that the system user can become without a password, and why that cannot be said for sure.
func (r loginRules) rolesOf(system string) (roles []string, doubts []doubt) {
	add := func(why, text string) {
		if d := (doubt{why, text}); !slices.Contains(doubts, d) {
			doubts = append(doubts, d)
		}
	}
	if r.Stale {
		add("stale", "pg_hba.conf or pg_ident.conf changed since it was loaded: reload PostgreSQL, and look again")
	}
	for _, m := range r.maps {
		if m.Error != "" {
			add("mistake", "pg_ident.conf has a line with a mistake: "+m.Error)
		}
		if m.File != "" && m.File != r.Files[1] {
			add("include", "pg_ident.conf includes other files")
		}
	}
	for _, rule := range r.Rules {
		if rule.Error != "" {
			add("mistake", "pg_hba.conf has a line with a mistake: "+rule.Error)
			continue
		}
		if rule.File != "" && rule.File != r.Files[0] {
			add("include", "pg_hba.conf includes other files")
		}
		switch rule.Method {
		case "reject", "password", "md5", "scram-sha-256":
			continue
		case "trust", "peer", "ident":
		default:
			add("method "+rule.Method, "pg_hba.conf has the method "+rule.Method)
			continue
		}
		admits, unsure := r.matching(rule.Users)
		if rule.Method != "trust" {
			var mapped []string
			mapped, unsure = r.asWhom(system, rule.Options, unsure)
			admits = slices.DeleteFunc(admits, func(name string) bool { return !slices.Contains(mapped, name) })
		}
		if unsure {
			add("regex", "a rule or a map has a regular expression")
		}
		roles = append(roles, admits...)
	}
	slices.Sort(roles)
	return slices.Compact(roles), doubts
}

// letsIn: the socket's rules certainly let the system user in as role, to database, without a password. PostgreSQL
// takes the first rule that matches, so one that cannot be judged before it counts as no.
func (r loginRules) letsIn(system, role, database string) bool {
	// With a mistake in a file PostgreSQL keeps what it loaded before, which nobody can see.
	mistake := slices.ContainsFunc(r.maps, func(m identLine) bool { return m.Error != "" })
	for _, rule := range r.Rules {
		mistake = mistake || rule.Error != ""
	}
	for _, rule := range r.Rules {
		if r.Stale || mistake || rule.Type != "local" {
			continue
		}
		users, unsure := r.matching(rule.Users)
		here := false
		for _, d := range rule.Databases {
			here = here || d == "all" || d == database || d == "sameuser" && database == role
			unsure = unsure || d == "samerole" || d == "samegroup" || strings.HasPrefix(d, "/")
		}
		switch {
		case unsure:
			return false
		case !here || !slices.Contains(users, role):
			continue
		case rule.Method == "trust":
			return true
		}
		roles, _ := r.asWhom(system, rule.Options, false)
		return (rule.Method == "peer" || rule.Method == "ident") && slices.Contains(roles, role)
	}
	return false
}

// matching are the roles that one of these names of a rule or a map means; unsure: one is a regular expression.
func (r loginRules) matching(names []string) (all []string, unsure bool) {
	for _, name := range names {
		unsure = unsure || strings.HasPrefix(name, "/")
		group, isGroup := strings.CutPrefix(name, "+")
		for _, role := range r.Roles {
			if name == "all" || name == role.Name || isGroup && slices.Contains(role.Groups, group) {
				all = append(all, role.Name)
			}
		}
	}
	return all, unsure
}

// asWhom are the roles that peer or ident lets the system user be: the one of its name, or those of the rule's map.
func (r loginRules) asWhom(system string, options []string, unsure bool) (roles []string, _ bool) {
	name := ""
	for _, o := range options {
		if v, ok := strings.CutPrefix(o, "map="); ok {
			name = v
		}
	}
	if name == "" {
		return []string{system}, unsure
	}
	for _, m := range r.maps {
		switch {
		case m.Name != name:
		case strings.HasPrefix(m.System, "/"):
			unsure = true
		case m.System == system:
			more, odd := r.matching([]string{m.Role})
			roles, unsure = append(roles, more...), unsure || odd
		}
	}
	return roles, unsure
}

// unreachable is the refusal for findings that no exception covers.
type unreachable struct {
	list  List
	found []reached
}

func (u unreachable) Error() string {
	return fmt.Sprintf("code that is deployed here could reach what belongs to no Odoo, or nobody can see it: %s. Close it, or allow it on this server: sudo shiso-agent job allow databases --environment %d",
		strings.Join(texts(u.found), "; "), u.list.Environment)
}

// beyondOdoo are the findings of a look that refuse, unless the server's exception covers them.
func beyondOdoo(all []reached) (found []reached) {
	for _, r := range all {
		if r.beyond != nil {
			found = append(found, r)
		}
	}
	return found
}

// refuseBeyond is the refusal of these findings, nil when the server's exception covers each one.
func (s server) refuseBeyond(l List, who accountOf, all []reached) error {
	found := beyondOdoo(all)
	if len(found) == 0 {
		return nil
	}
	e, err := s.readReach(l.Environment)
	switch {
	case errors.Is(err, fs.ErrNotExist):
	case err != nil:
		return err
	case e.Service == l.Service && e.User == who.name && !slices.ContainsFunc(found, func(r reached) bool { return !e.covers(*r.beyond) }):
		return nil
	}
	var refusal error = unreachable{l, found}
	if lines := linesFor(found); lines != "" {
		refusal = withLines{fmt.Errorf("%w. %s", refusal, seeLast), lines}
	}
	return refusal
}

// findings are those of a refusal, sorted, as the exception keeps them.
func findings(all []reached) (found []finding) {
	for _, r := range all {
		found = append(found, *r.beyond)
	}
	key := func(f finding) string { b, _ := json.Marshal(f); return string(b) }
	slices.SortFunc(found, func(a, b finding) int { return strings.Compare(key(a), key(b)) })
	return slices.Compact(found)
}
