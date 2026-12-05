-- migrate:up
-- Fixture: an unqualified table lands in the schema public. It has no comment, no grant and the wrong owner.
CREATE TABLE public.t (id bigint PRIMARY KEY);

-- migrate:down
SELECT 1;
