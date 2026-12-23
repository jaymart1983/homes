-- Migration rule check (PLAN.md section 4.1). migrations.sh runs this file after each migration.
-- Input: the temporary table ci_readonly(name, dropped) holds the scout_readonly table list.
--        dropped is true for a table that a later migration drops (line "~schema.table" in the list).
-- Input: the psql variable "final" is 1 after the last migration, else 0.
-- Output: one row for each violation. Zero rows means the rule holds.
--
-- Rules:
--   1. Each table and view has a comment. Each column of it has a comment.
--   2. The owner of each table and view is scout_owner.
--   3. Each table and view has explicit grants. At least one of scout_app, scout_worker,
--      scout_explorer or scout_readonly has a privilege on it.
--   4. scout_readonly can read a table only if the table is in the list. Each listed table is readable.
--   5. scout_explorer and scout_readonly have no privilege on the schema auth or its tables.
--   6. The five roles exist when a managed table exists.
--   7. After the last migration, each listed table exists. Each table that the list marks as dropped is gone.
-- Managed objects: all relations outside pg_catalog, information_schema and pg_toast,
-- except objects that an extension owns (for example public.spatial_ref_sys of PostGIS)
-- and the dbmate table public.schema_migrations. The rule checks the schema public too,
-- because an unqualified CREATE TABLE lands there with the search_path 'public, jobs'.

WITH managed AS (
    SELECT c.oid, n.nspname, c.relname, c.relkind, c.relacl,
           format('%I.%I', n.nspname, c.relname) AS qname,
           pg_get_userbyid(c.relowner) AS owner
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND NOT c.relispartition
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND NOT (n.nspname = 'public' AND c.relname = 'schema_migrations')
      AND n.nspname NOT LIKE 'pg\_toast%'
      AND n.nspname NOT LIKE 'pg\_temp%'
      AND NOT EXISTS (
          SELECT 1 FROM pg_depend d
          WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid AND d.deptype = 'e'
      )
),
roles(role) AS (
    VALUES ('scout_owner'), ('scout_app'), ('scout_worker'), ('scout_explorer'), ('scout_readonly')
),
missing_roles AS (
    SELECT r.role FROM roles r
    WHERE NOT EXISTS (SELECT 1 FROM pg_roles pr WHERE pr.rolname = r.role)
),
v AS (
    -- Rule 6
    SELECT 'role ' || role || ' does not exist' AS violation
    FROM missing_roles
    WHERE EXISTS (SELECT 1 FROM managed)

    -- Rule 1: table comment
    UNION ALL
    SELECT m.qname || ': the table has no comment'
    FROM managed m
    WHERE coalesce(obj_description(m.oid, 'pg_class'), '') = ''

    -- Rule 1: column comments
    UNION ALL
    SELECT m.qname || '.' || quote_ident(a.attname) || ': the column has no comment'
    FROM managed m
    JOIN pg_attribute a ON a.attrelid = m.oid AND a.attnum > 0 AND NOT a.attisdropped
    WHERE coalesce(col_description(m.oid, a.attnum), '') = ''

    -- Rule 2
    UNION ALL
    SELECT m.qname || ': the owner is ' || m.owner || ', not scout_owner'
    FROM managed m
    WHERE m.owner <> 'scout_owner'

    -- Rule 3
    UNION ALL
    SELECT m.qname || ': the table has no explicit grant to scout_app, scout_worker, scout_explorer or scout_readonly'
    FROM managed m
    WHERE m.relacl IS NULL
       OR NOT EXISTS (
           SELECT 1
           FROM aclexplode(m.relacl) x
           JOIN pg_roles pr ON pr.oid = x.grantee
           WHERE pr.rolname IN ('scout_app', 'scout_worker', 'scout_explorer', 'scout_readonly')
       )

    -- Rule 4: readable but not listed
    UNION ALL
    SELECT m.qname || ': scout_readonly can read this table, but the table is not in the scout_readonly list'
    FROM managed m
    JOIN pg_roles r ON r.rolname = 'scout_readonly'
    WHERE has_any_column_privilege(r.oid, m.oid, 'SELECT')
      AND m.nspname || '.' || m.relname NOT IN (SELECT name FROM ci_readonly)

    -- Rule 4: listed but not readable
    UNION ALL
    SELECT m.qname || ': the table is in the scout_readonly list, but scout_readonly cannot read it'
    FROM managed m
    JOIN pg_roles r ON r.rolname = 'scout_readonly'
    WHERE m.nspname || '.' || m.relname IN (SELECT name FROM ci_readonly)
      AND NOT has_table_privilege(r.oid, m.oid, 'SELECT')

    -- Rule 5: tables in auth
    UNION ALL
    SELECT m.qname || ': ' || r.rolname || ' has a privilege on a table in the schema auth'
    FROM managed m
    CROSS JOIN pg_roles r
    WHERE m.nspname = 'auth'
      AND r.rolname IN ('scout_explorer', 'scout_readonly')
      AND (has_any_column_privilege(r.oid, m.oid, 'SELECT, INSERT, UPDATE, REFERENCES')
           OR has_table_privilege(r.oid, m.oid, 'DELETE, TRUNCATE, TRIGGER'))

    -- Rule 5: the schema auth
    UNION ALL
    SELECT 'schema auth: ' || r.rolname || ' has USAGE on the schema auth'
    FROM pg_namespace n
    CROSS JOIN pg_roles r
    WHERE n.nspname = 'auth'
      AND r.rolname IN ('scout_explorer', 'scout_readonly')
      AND has_schema_privilege(r.oid, n.oid, 'USAGE')

    -- Rule 7
    UNION ALL
    SELECT l.name || ': the table is in the scout_readonly list, but it does not exist'
    FROM ci_readonly l
    WHERE :'final' = '1'
      AND NOT l.dropped
      AND NOT EXISTS (SELECT 1 FROM managed m WHERE m.nspname || '.' || m.relname = l.name)

    -- Rule 7: a table that the list marks as dropped
    UNION ALL
    SELECT l.name || ': the scout_readonly list marks the table as dropped, but it exists'
    FROM ci_readonly l
    WHERE :'final' = '1'
      AND l.dropped
      AND EXISTS (SELECT 1 FROM managed m WHERE m.nspname || '.' || m.relname = l.name)
)
SELECT violation FROM v ORDER BY violation;
