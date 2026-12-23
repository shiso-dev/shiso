-- One line of text for each thing in the schema that must be the same in two databases
-- (scripts/compare_schema.py). Names only, never an internal number or a position, so the order in
-- which things were made does not matter. One statement: it sees one moment.
WITH spaces AS (
    SELECT oid, nspname, nspowner, nspacl FROM pg_namespace
     WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'
), relations AS (
    SELECT c.*, format('%I.%I', s.nspname, c.relname) AS name
      FROM pg_class c JOIN spaces s ON s.oid = c.relnamespace
     WHERE NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_class'::regclass
                          AND d.objid = c.oid AND d.deptype = 'e')
), tables AS (
    SELECT * FROM relations WHERE relkind IN ('r', 'p', 'v', 'm', 'f')
), columns AS (
    SELECT a.*, format('%s.%I', t.name, a.attname) AS name
      FROM pg_attribute a JOIN tables t ON t.oid = a.attrelid
     WHERE a.attnum > 0 AND NOT a.attisdropped
), functions AS (
    SELECT p.*, format('%I.%I(%s)', s.nspname, p.proname,
                       pg_get_function_identity_arguments(p.oid)) AS name
      FROM pg_proc p JOIN spaces s ON s.oid = p.pronamespace
     WHERE NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid = 'pg_proc'::regclass
                          AND d.objid = p.oid AND d.deptype = 'e')
), rights AS (  -- no list of rights means the usual ones: for a function, everybody may call it
    SELECT 'schema ' || quote_ident(nspname) AS name,
           coalesce(nspacl, acldefault('n', nspowner)) AS acl FROM spaces
    UNION ALL
    SELECT 'table ' || name, coalesce(relacl, acldefault('r', relowner)) FROM tables
    UNION ALL
    SELECT 'sequence ' || name, coalesce(relacl, acldefault('s', relowner))
      FROM relations WHERE relkind = 'S'
    UNION ALL
    SELECT 'column ' || name, attacl FROM columns WHERE attacl IS NOT NULL
    UNION ALL
    SELECT 'function ' || name, coalesce(proacl, acldefault('f', proowner)) FROM functions
    UNION ALL
    SELECT format('default for later %s made by %s in %s',
                  CASE defaclobjtype WHEN 'r' THEN 'tables' WHEN 'S' THEN 'sequences'
                       WHEN 'f' THEN 'functions' WHEN 'T' THEN 'types' ELSE 'schemas' END,
                  pg_get_userbyid(defaclrole),
                  coalesce((SELECT quote_ident(nspname) FROM pg_namespace
                             WHERE oid = defaclnamespace), 'every schema')),
           defaclacl FROM pg_default_acl
)
SELECT format('schema %I: owner %s', nspname, pg_get_userbyid(nspowner)) AS line FROM spaces
UNION ALL
SELECT format('table %s: %s, owner %s, row security %s, forced %s, kept %s, options %s', name,
              CASE relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'partitioned table'
                   WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view'
                   ELSE 'foreign table' END,
              pg_get_userbyid(relowner), relrowsecurity, relforcerowsecurity, relpersistence,
              coalesce(reloptions::text, 'none')) FROM tables
UNION ALL
SELECT format('column %s: %s%s, collation %s, identity %s, generated %s', name,
              format_type(atttypid, atttypmod), CASE WHEN attnotnull THEN ' NOT NULL' END,
              coalesce((SELECT collname FROM pg_collation WHERE oid = attcollation), 'none'),
              coalesce(nullif(attidentity::text, ''), 'no'),
              coalesce(nullif(attgenerated::text, ''), 'no')) FROM columns
UNION ALL
SELECT format('default %s: %s', c.name, pg_get_expr(d.adbin, d.adrelid))
  FROM pg_attrdef d JOIN columns c ON c.attrelid = d.adrelid AND c.attnum = d.adnum
UNION ALL
SELECT format('constraint %s.%I: %s', t.name, k.conname, pg_get_constraintdef(k.oid))
  FROM pg_constraint k JOIN tables t ON t.oid = k.conrelid
UNION ALL
SELECT format('index %s.%I: %s%s', t.name, c.relname, pg_get_indexdef(i.indexrelid),
              CASE WHEN NOT i.indisvalid THEN ' (not valid)' END)
  FROM pg_index i JOIN tables t ON t.oid = i.indrelid JOIN pg_class c ON c.oid = i.indexrelid
UNION ALL
SELECT format('sequence %s: owner %s, %s, start %s, step %s, from %s to %s, cycle %s, of %s',
              r.name, pg_get_userbyid(r.relowner), format_type(q.seqtypid, NULL), q.seqstart,
              q.seqincrement, q.seqmin, q.seqmax, q.seqcycle,
              coalesce((SELECT c.name FROM pg_depend d
                          JOIN columns c ON c.attrelid = d.refobjid AND c.attnum = d.refobjsubid
                         WHERE d.classid = 'pg_class'::regclass AND d.objid = r.oid
                           AND d.refclassid = 'pg_class'::regclass
                           AND d.deptype IN ('a', 'i')), 'no column'))
  FROM pg_sequence q JOIN relations r ON r.oid = q.seqrelid
UNION ALL
SELECT format('partition key %s: %s', name, pg_get_partkeydef(oid)) FROM tables WHERE relkind = 'p'
UNION ALL
SELECT format('partition %s: of %s %s', t.name, i.inhparent::regclass,
              pg_get_expr(t.relpartbound, t.oid))
  FROM pg_inherits i JOIN tables t ON t.oid = i.inhrelid
UNION ALL
SELECT format('trigger %s.%I: %s, %s', t.name, g.tgname,
              CASE g.tgenabled WHEN 'O' THEN 'on' WHEN 'D' THEN 'OFF' WHEN 'R' THEN 'on a replica'
                   ELSE 'always on' END, pg_get_triggerdef(g.oid))
  FROM pg_trigger g JOIN tables t ON t.oid = g.tgrelid WHERE NOT g.tgisinternal
UNION ALL
SELECT format('function %s: owner %s, runs with the rights of its %s, settings %s, text %s', name,
              pg_get_userbyid(proowner), CASE WHEN prosecdef THEN 'owner' ELSE 'caller' END,
              coalesce(proconfig::text, 'none'),
              md5(CASE WHEN prokind = 'a' THEN prosrc ELSE pg_get_functiondef(oid) END))
  FROM functions
UNION ALL
SELECT format('policy %s.%I: %s for %s to %s using %s check %s', t.name, p.polname,
              CASE WHEN p.polpermissive THEN 'permissive' ELSE 'restrictive' END, p.polcmd,
              (SELECT string_agg(CASE WHEN r = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(r) END, ', '
                                 ORDER BY 1) FROM unnest(p.polroles) r),
              coalesce(pg_get_expr(p.polqual, p.polrelid), 'none'),
              coalesce(pg_get_expr(p.polwithcheck, p.polrelid), 'none'))
  FROM pg_policy p JOIN tables t ON t.oid = p.polrelid
UNION ALL
SELECT format('extension %s: version %s in %s', extname, extversion, extnamespace::regnamespace)
  FROM pg_extension
UNION ALL
SELECT format('right %s to %s: %s%s', r.name,
              CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
              a.privilege_type, CASE WHEN a.is_grantable THEN ', may pass it on' END)
  FROM rights r, aclexplode(r.acl) a
UNION ALL
SELECT format('content type %s.%s', app_label, model) FROM public.django_content_type
UNION ALL
SELECT format('permission %s.%s.%s: %s', c.app_label, c.model, p.codename, p.name)
  FROM public.auth_permission p JOIN public.django_content_type c ON c.id = p.content_type_id
