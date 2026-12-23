-- migrate:up
-- Fixture: a table in public is complete, but scout_readonly can read it and it is not in the list.
CREATE TABLE public.t (id bigint PRIMARY KEY);
ALTER TABLE public.t OWNER TO scout_owner;
COMMENT ON TABLE public.t IS 'Fixture table in public.';
COMMENT ON COLUMN public.t.id IS 'Fixture key.';
GRANT SELECT ON ALL TABLES IN SCHEMA public TO scout_readonly;

-- migrate:down
SELECT 1;
