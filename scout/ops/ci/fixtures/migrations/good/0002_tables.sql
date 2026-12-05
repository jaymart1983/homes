-- migrate:up
CREATE SCHEMA core AUTHORIZATION scout_owner;
CREATE SCHEMA auth AUTHORIZATION scout_owner;
GRANT USAGE ON SCHEMA core TO scout_app, scout_worker, scout_explorer, scout_readonly;
GRANT USAGE ON SCHEMA auth TO scout_app;

CREATE TABLE core.thing (id bigint PRIMARY KEY, label text NOT NULL);
ALTER TABLE core.thing OWNER TO scout_owner;
COMMENT ON TABLE core.thing IS 'Fixture table that query_data can read.';
COMMENT ON COLUMN core.thing.id IS 'Fixture key.';
COMMENT ON COLUMN core.thing.label IS 'Fixture label.';
GRANT SELECT, INSERT, UPDATE ON core.thing TO scout_app;
GRANT SELECT ON core.thing TO scout_worker, scout_explorer, scout_readonly;

CREATE TABLE auth.person (id bigint PRIMARY KEY, pw_hash text NOT NULL);
ALTER TABLE auth.person OWNER TO scout_owner;
COMMENT ON TABLE auth.person IS 'Fixture table in auth.';
COMMENT ON COLUMN auth.person.id IS 'Fixture key.';
COMMENT ON COLUMN auth.person.pw_hash IS 'Fixture hash.';
GRANT SELECT, INSERT, UPDATE ON auth.person TO scout_app;

-- migrate:down
DROP SCHEMA auth CASCADE;
DROP SCHEMA core CASCADE;
