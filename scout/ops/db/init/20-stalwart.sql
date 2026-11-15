-- Database role and database of the mail server Stalwart (work package M1, subsystem-mail.md section 8).
--
-- This file is not a dbmate migration. The role and the database are global to the cluster,
-- and only a superuser can make them. scout/ops/mail/stalwart/apply-config.sh runs this file with psql
-- as the superuser, in the database "postgres", at each run. Each statement is idempotent.
--
-- psql variables (apply-config.sh sets them on stdin, never on the command line):
--   stalwart_password  Password of the role stalwart. The same value is STALWART_DB_PASSWORD in mail.env.
--   scout_db           Name of the Scout database. Default in the host scripts: scoutguide.
--
-- Rules:
--   1. The role stalwart owns the database stalwart. Stalwart creates its own tables in the schema public.
--      Since PostgreSQL 15, a role needs ownership or CREATE on the schema for this.
--   2. The role stalwart has no right in the Scout database. PUBLIC loses CONNECT on the Scout database,
--      and the five Scout roles keep CONNECT through their explicit grants (0001_p0_03_roles.sql).
--   3. No Scout role can connect to the database stalwart. PUBLIC loses CONNECT on it.
\set ON_ERROR_STOP on

SELECT format('CREATE ROLE stalwart LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
              :'stalwart_password')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'stalwart') \gexec

-- Keep the password equal to mail.env, and keep the role attributes narrow, also for an old role.
SELECT format('ALTER ROLE stalwart LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
              :'stalwart_password') \gexec

-- A role that is a member of a Scout role would get the rights of that role.
SELECT format('REVOKE %I FROM stalwart', r.rolname)
  FROM pg_auth_members m
  JOIN pg_roles r ON r.oid = m.roleid
 WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = 'stalwart') \gexec

SELECT 'CREATE DATABASE stalwart OWNER stalwart ENCODING ''UTF8'' TEMPLATE template0'
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'stalwart') \gexec

ALTER DATABASE stalwart OWNER TO stalwart;
REVOKE ALL ON DATABASE stalwart FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE stalwart TO stalwart;

-- The Scout database: no connection for PUBLIC, so no connection for stalwart.
SELECT format('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC', :'scout_db')
 WHERE EXISTS (SELECT 1 FROM pg_database WHERE datname = :'scout_db') \gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM stalwart', :'scout_db')
 WHERE EXISTS (SELECT 1 FROM pg_database WHERE datname = :'scout_db') \gexec

-- The schema public of the database stalwart belongs to the role stalwart.
\connect stalwart
ALTER SCHEMA public OWNER TO stalwart;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
