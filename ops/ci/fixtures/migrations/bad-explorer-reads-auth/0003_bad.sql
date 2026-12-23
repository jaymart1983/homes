-- migrate:up
GRANT USAGE ON SCHEMA auth TO scout_explorer;
GRANT SELECT ON auth.person TO scout_explorer;

-- migrate:down
SELECT 1;
