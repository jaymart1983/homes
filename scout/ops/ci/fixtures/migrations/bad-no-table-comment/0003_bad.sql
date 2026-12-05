-- migrate:up
CREATE TABLE core.bad (id bigint PRIMARY KEY);
ALTER TABLE core.bad OWNER TO scout_owner;
COMMENT ON COLUMN core.bad.id IS 'Key.';
GRANT SELECT ON core.bad TO scout_app;

-- migrate:down
SELECT 1;
