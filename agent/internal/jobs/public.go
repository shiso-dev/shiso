package jobs

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode"
)

// Every role of a PostgreSQL is also PUBLIC, and up to version 14 PUBLIC may create functions in every database; a right
// can also have been given to it by hand. So the environments of one PostgreSQL can meet in a database that is open to
// all: in that of another client, in their own, and in those that every Odoo connects to.

// cluster is what a PostgreSQL server says about one of its roles.
type cluster struct {
	owner     int // the user it runs as
	found     bool
	super     bool // the role can do what a superuser can
	databases []databaseOf
	doors     []doorOf
	broken    []string // databases that an interrupted DROP DATABASE left
}

// doorOf is one database that takes connections, "postgres" and "template1" too.
type doorOf struct {
	name         string
	ours, others bool // the role may connect to it; another one may
	busy         bool // whoever connects to it has to wait, without any limit
}

// openMax: more open databases than this are not named, because the answer of a check has a size.
const openMax = 10

// everybodyQuery asks a database what PUBLIC may do in it, and for the lines that end it. It leaves out the rights that
// PostgreSQL itself or an extension gives (pg_init_privs, which does not know those of information_schema: views on the
// catalog). A right on a column counts as one on its table, and is taken back with it. Of several schemas or tables it
// names one. 'names' are those that stand in the lines.
const everybodyQuery = `SELECT json_build_object('create', d.can_create OR n.nspname IS NOT NULL, 'tables', coalesce(t.tables, 0),
 'owner', CASE WHEN d.common THEN '' ELSE d.owner END, 'lines', concat_ws(' ',
  CASE WHEN NOT d.common THEN format('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC;', d.datname) END,
  CASE WHEN d.can_create THEN format('REVOKE CREATE ON DATABASE %I FROM PUBLIC;', d.datname) END,
  CASE WHEN n.nspname IS NOT NULL THEN format('REVOKE CREATE ON SCHEMA %I FROM PUBLIC;', n.nspname) END,
  CASE WHEN n.nspname IS NOT NULL AND NOT d.common THEN format('GRANT ALL ON SCHEMA %I TO %I;', n.nspname, d.owner) END,
  t.line), 'names', array_remove(ARRAY[d.datname, CASE WHEN n.nspname IS NOT NULL AND NOT d.common THEN d.owner END, n.nspname, t.schema, t.name]::text[], NULL))
FROM (SELECT datname, pg_get_userbyid(datdba) AS owner, datname IN ('postgres', 'template0', 'template1') AS common,
   has_database_privilege('public'::name, oid, 'CREATE') AS can_create FROM pg_database WHERE datname = current_database()) d
 LEFT JOIN (SELECT nspname FROM pg_namespace WHERE has_schema_privilege('public'::name, oid, 'CREATE') ORDER BY oid LIMIT 1) n ON true
 LEFT JOIN (SELECT count(*) OVER () AS tables, s.nspname AS schema, a.relname AS name, format('REVOKE %s ON %I.%I FROM PUBLIC;', string_agg(DISTINCT x.privilege_type, ', '), s.nspname, a.relname) AS line
   FROM (SELECT oid, relname, relnamespace, 0 AS part, relacl AS acl FROM pg_class WHERE relacl IS NOT NULL
     UNION ALL SELECT c.oid, relname, relnamespace, attnum, attacl FROM pg_attribute JOIN pg_class c ON c.oid = attrelid WHERE attacl IS NOT NULL AND NOT attisdropped) a
    CROSS JOIN LATERAL aclexplode(a.acl) x JOIN pg_namespace s ON s.oid = a.relnamespace
   WHERE x.grantee = 0 AND s.nspname <> 'information_schema' AND NOT EXISTS (SELECT FROM pg_init_privs i CROSS JOIN LATERAL aclexplode(i.initprivs) y
    WHERE i.classoid = 'pg_class'::regclass AND i.objoid = a.oid AND i.objsubid = a.part AND y.grantee = 0 AND y.privilege_type = x.privilege_type)
   GROUP BY a.oid, s.nspname, a.relname ORDER BY a.oid LIMIT 1) t ON true`

// ask puts a question to one database, as the user the server runs as, who may do everything. So it runs nothing that
// somebody made there: names are looked for in pg_catalog only, whatever the database is set to. psql would take a
// database's name for an address if it looks like one, so it gets the name in quotes. The question changes nothing, and
// the server ends it by itself when psql is gone. The answer comes as UTF-8, whatever the database is set to.
func (s server) ask(ctx context.Context, owner int, set odooSettings, database, question string, answer any) error {
	place := conninfo(database) + " options='-c client_encoding=UTF8 -c search_path=pg_catalog -c default_transaction_read_only=on -c statement_timeout=30s'"
	text, err := s.run(ctx, owner, "psql", "-XAtqw", "-v", "ON_ERROR_STOP=1", "-h", set.Socket, "-p", strconv.Itoa(set.Port), "-d", place, "-c", question)
	if err != nil {
		if database != "postgres" { // whoever owns a database can write what psql says about it
			return errors.New("the database gave no answer")
		}
		return fmt.Errorf("psql, started as the user of the server, says: %s", reason(err))
	}
	lines := strings.Split(strings.TrimSpace(text), "\n") // a warning can stand before the answer
	if json.Unmarshal([]byte(lines[len(lines)-1]), answer) != nil {
		return errors.New("its answer is not understood")
	}
	return nil
}

// conninfo names a database so that libpq takes nothing of the name for anything else.
func conninfo(database string) string {
	return "dbname='" + strings.NewReplacer(`\`, `\\`, `'`, `\'`).Replace(database) + "'"
}

// plainNames says whether each name can stand in lines to paste: ASCII letters, digits, space, _ . and - only, with no
// - or space at the start and no space at the end.
func plainNames(names ...string) bool {
	return !slices.ContainsFunc(names, func(name string) bool { return !plainName.MatchString(name) })
}

var plainName = regexp.MustCompile(`^[A-Za-z0-9_.]([A-Za-z0-9_. -]*[A-Za-z0-9_.-])?$`)

// plainFolder is the rule for the folder of a socket in such lines: a plain path of such names.
func plainFolder(dir string) bool {
	return checkPath("the socket folder", dir) == nil && plainNames(strings.Split(dir, "/")[1:]...)
}

// connectTo is the line of psql that connects to a database of one server. Its names have passed plainNames and
// plainFolder, so each stands as it is between the quotes.
func connectTo(set odooSettings, database string) string {
	return fmt.Sprintf(`\connect "dbname='%s' host='%s' port='%d'"`, database, set.Socket, set.Port)
}

// pasteBlock are the commands for one database, as psql takes them in one paste, started as the user that PostgreSQL
// runs as. They run only when psql is in this
// database of this port: a \connect that fails leaves psql where it was. The variable is set first, so that no answer of
// another block counts, and the question names what it uses, whatever the database's search_path is. The commands stand
// in one transaction, so that all or none counts, also with AUTOCOMMIT off. At the end psql is in postgres. Each command
// of psql ends itself with \\: a terminal can hand over the whole paste at once, and psql would take the lines after it
// for its arguments.
func pasteBlock(user string, set odooSettings, database, commands string) string {
	return fmt.Sprintf(`-- In psql, as the user %s, which PostgreSQL runs as here. Its administrator closes it with these lines:
%s \\
\set here false \\
SELECT pg_catalog.current_database() OPERATOR(pg_catalog.=) '%s' AND pg_catalog.current_setting('port') OPERATOR(pg_catalog.=) '%d' AS here \gset \\
\if :here \\
BEGIN;
%s
COMMIT;
\else \\
\echo not connected to this database, nothing changed \\
\endif \\
%s \\`, user, connectTo(set, database), database, set.Port, commands, connectTo(set, "postgres"))
}

// calledLike is the name of a database for a text that SHISO gets. Its owner chooses the name, so one that is no name of an
// Odoo's could be a line to paste: then it is a number there, and the name stands among the lines for the server, spelled
// in plain letters.
func calledLike(name string) (shown, line string) {
	if (database.MatchString(name) || account.MatchString(name)) && !strings.Contains(name, "..") {
		return strconv.Quote(name), ""
	}
	sum := sha256.Sum256([]byte(name))
	shown = fmt.Sprintf("number-%x", sum[:6])
	return shown, fmt.Sprintf("-- %s is called \"%s\".\n", shown, spelled(name))
}

// spelled writes a name with letters that mean only themselves to SQL and a shell, and each other one as its number.
func spelled(name string) string {
	var b strings.Builder
	for _, r := range name {
		if r < 0x80 && (unicode.IsLetter(r) || unicode.IsDigit(r) || strings.ContainsRune(" _.-/:=", r)) {
			b.WriteRune(r)
		} else {
			fmt.Fprintf(&b, `\u%04x`, r)
		}
	}
	return b.String()
}

// openToAll names the databases in which every role meets every other one: those of other environments that the role can
// connect to, and, when there is another role that can, those of the list, "postgres" and "template1".
func (s server) openToAll(ctx context.Context, pg cluster, set odooSettings, l *List) (open []reached) {
	ctx, stop := context.WithTimeout(ctx, s.limit/2) // a neighbour can have many databases, or one that does not answer
	defer stop()
	for _, d := range pg.doors {
		at := slices.IndexFunc(pg.databases, func(o databaseOf) bool { return o.name == d.name })
		listed := slices.Contains(l.Databases, d.name)
		wanted := d.ours && !(at >= 0 && pg.databases[at].reached)
		if listed {
			wanted = d.others
		} else if at < 0 {
			wanted = d.ours && d.others
		}
		if !wanted {
			continue
		}
		if len(open) == openMax || ctx.Err() != nil {
			return append(open, reached{what: "unknown", text: "this role can connect to more databases than can be asked or named here. Take the right to connect to those of others away from PUBLIC, and look again",
				beyond: &finding{Server: s.serverOf(set), Role: set.Role, Unclear: "many-databases"}})
		}
		var may struct {
			Create bool
			Tables int
			Owner  string // "" when the lines leave the way in as it is
			Lines  string
			Names  []string // those in the lines
		}
		called, line := calledLike(d.name)
		what := "database:" + strings.Trim(called, `"`)
		unclear := &finding{Server: s.serverOf(set), Role: set.Role, Database: d.name, Unclear: "open"}
		if d.busy {
			open = append(open, reached{what: what, text: fmt.Sprintf("nobody can say who may use the database %s: it is being renamed, copied or dropped. Wait until that has ended, and look again", called), lines: line, beyond: unclear})
			continue
		}
		if err := s.ask(ctx, pg.owner, set, d.name, everybodyQuery, &may); err != nil {
			open = append(open, reached{what: what, text: fmt.Sprintf("nobody can say who may use the database %s: %v", called, err), lines: line, beyond: unclear})
			continue
		}
		var can []string
		if may.Create {
			can = append(can, "may create things in it that others then run")
		}
		if may.Tables > 0 {
			can = append(can, fmt.Sprintf("has a right on %d of its tables", may.Tables))
		}
		if len(can) == 0 {
			continue
		}
		text := fmt.Sprintf("the database %s is open: whoever can log in to this PostgreSQL %s.", called, strings.Join(can, " and "))
		if may.Owner != "" { // an Odoo can use a database only through PUBLIC, when somebody made it by hand
			owner, more := calledLike(may.Owner)
			line += more
			text += fmt.Sprintf(" Once it is closed, only its owner %s and roles with rights of their own can use it: first see that the Odoo of this database is one of them.", owner)
		}
		way := reached{what: what, text: text, lines: line}
		if !plainNames(append(may.Names, d.name)...) || !plainFolder(set.Socket) {
			way.text += " No lines are given for it, because the name of the database, its owner, a schema, a table or the folder of the socket cannot be shown or pasted safely: lines are given only for names of the letters A to Z, digits, space, _ . and - that do not begin with - or space. Its administrator takes the rights of PUBLIC away by hand."
		} else {
			if may.Tables > 1 {
				may.Lines += "\n-- And so for each other table."
			}
			way.lines += pasteBlock(s.postgresName(), set, d.name, may.Lines)
		}
		about, err := s.about(ctx, pg.owner, set, d.name)
		if err != nil {
			way.text += fmt.Sprintf(" Nobody can say whether it is an Odoo's: %v", err)
			way.beyond = unclear
		} else if about.Foreign != "" {
			open = append(open, s.foreignLogin(set, set.Role, d.name, about.Foreign))
		}
		ownerHasOdoo := func() bool {
			return at >= 0 && slices.ContainsFunc(pg.databases, func(o databaseOf) bool {
				if o.owner != pg.databases[at].owner || o.name == d.name {
					return false
				}
				other, err := s.about(ctx, pg.owner, set, o.name)
				return err == nil && other.Odoo
			})
		}
		if err == nil && !about.Odoo && !(about.Empty && toleratedEmpty(d.name, ownerHasOdoo)) {
			way.text += " It is no database of an Odoo's."
			way.beyond = &finding{Server: s.serverOf(set), Role: set.Role, Database: d.name}
		} else if err == nil && about.Empty && (d.name == "postgres" || d.name == "template1") {
			way.text += " Code that is deployed here could leave objects in it, and what is in template1 is copied into every new database."
		}
		open = append(open, way)
	}
	return open
}

// toleratedEmpty is the one place that says which empty database that is open to everybody is shown to who says yes,
// and not refused: one of an owner who also has a real Odoo database, and the two that PostgreSQL itself makes, which
// are open up to version 14. "postgres" and "template1" are shown with a warning.
func toleratedEmpty(name string, ownerHasOdoo func() bool) bool {
	return name == "postgres" || name == "template1" || ownerHasOdoo()
}
