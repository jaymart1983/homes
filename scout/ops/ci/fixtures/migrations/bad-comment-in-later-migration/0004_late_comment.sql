-- migrate:up
COMMENT ON TABLE core.bad IS 'Table.';
COMMENT ON COLUMN core.bad.id IS 'Key.';

-- migrate:down
SELECT 1;
