-- migrate:up
-- AiR follow-ups round 4 (owner, 2026-11-17): the Notes of a File are one shared scratch pad.
-- Each block of text belongs to its author. The File view tints each block with the color of its author
-- and shows the initials of the author at the top right of the block.
-- This file does these steps:
--   1. It creates core.file_note_block: the ordered blocks of the Notes of a File.
--   2. It copies each note of core.file_note (one note for each person) into one block.
--      core.file_note stays for now. The app reads and writes the blocks only.
SET LOCAL ROLE scout_owner;

CREATE TABLE core.file_note_block (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  file_id         bigint NOT NULL REFERENCES core.file(id) ON DELETE CASCADE,
  author_user_id  int REFERENCES auth.app_user(id) ON DELETE CASCADE,
  actor           text NOT NULL DEFAULT 'user' CHECK (actor IN ('user', 'air', 'aif')),
  seq             int NOT NULL,
  body            text NOT NULL DEFAULT '' CHECK (length(body) <= 20000),
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT file_note_block_author CHECK ((actor = 'user') = (author_user_id IS NOT NULL))
);
CREATE INDEX file_note_block_file_ix ON core.file_note_block (file_id, seq, id);
COMMENT ON TABLE core.file_note_block IS 'The Notes of a File as ordered blocks. Each block belongs to one author: a person, AiR or AiF. A person changes only the blocks of that person.';
COMMENT ON COLUMN core.file_note_block.id IS 'Block id.';
COMMENT ON COLUMN core.file_note_block.file_id IS 'File of the block.';
COMMENT ON COLUMN core.file_note_block.author_user_id IS 'Person that wrote the block. Null for a block of AiR or AiF.';
COMMENT ON COLUMN core.file_note_block.actor IS 'Author kind: user (a person), air (AiR) or aif (AiF).';
COMMENT ON COLUMN core.file_note_block.seq IS 'Position of the block in the Notes. A lower value comes first.';
COMMENT ON COLUMN core.file_note_block.body IS 'Text of the block. 20000 characters or fewer.';
COMMENT ON COLUMN core.file_note_block.created_at IS 'Time when the block was added.';
COMMENT ON COLUMN core.file_note_block.updated_at IS 'Time of the last change of the block.';

ALTER TABLE core.file_note_block OWNER TO scout_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.file_note_block TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.file_note_block TO scout_worker;
GRANT SELECT ON core.file_note_block TO scout_explorer;

INSERT INTO core.file_note_block (file_id, author_user_id, actor, seq, body, created_at, updated_at)
SELECT file_id, author_user_id, 'user',
       row_number() OVER (PARTITION BY file_id ORDER BY updated_at, author_user_id) - 1,
       body, updated_at, updated_at
  FROM core.file_note
 WHERE btrim(body) <> '';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.file_note_block;
RESET ROLE;
