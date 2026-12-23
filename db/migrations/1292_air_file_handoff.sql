-- migrate:up
-- AiR follow-ups round 3 (owner feedback 2026-11-17): AiR hands a new File to AiF.
--
-- The AiR tool start_file runs in the worker. It makes the File, then makes the File thread of AiF,
-- seeds it and queues the first AiF turn. The worker thus needs INSERT on core.air_thread.
SET LOCAL ROLE scout_owner;

GRANT INSERT ON core.air_thread TO scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
REVOKE INSERT ON core.air_thread FROM scout_worker;
RESET ROLE;
