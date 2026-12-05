-- migrate:up
-- AiR rebuild stream S4 (docs/rebuild/AIR-PLAN.md section 4, "S4 Files"). Files, notes, review and comments.
--
-- A File holds neighborhood and house details. A person or AiR writes it. The Files drawer of the map shows it.
-- 1. core.file: one File. The version column gives the optimistic lock of the autosave.
-- 2. core.file_note: one note of each person on each File.
-- 3. core.file_review: a review request from one person to the other. One open review for each File.
-- 4. core.file_comment: comments on a File, optionally in a review.
-- 5. core.file_seen: the time when each person last opened each File. It gives the unread dot.
-- scout/scout/core/files.py writes these tables. The coordinator gives scout_readonly its grants (1290).
SET LOCAL ROLE scout_owner;

-- 1. Files -----------------------------------------------------------------------------------------------

CREATE TABLE core.file (
  id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  title               text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 120),
  kind                text NOT NULL CHECK (kind IN ('house', 'neighborhood', 'research', 'note')),
  listing_id          bigint REFERENCES core.listing(id) ON DELETE SET NULL,
  saved_area_id       bigint,
  body_md             text NOT NULL DEFAULT '' CHECK (length(body_md) <= 200000),
  created_by          text NOT NULL CHECK (created_by ~ '^(user:[0-9]{1,10}|air)$'),
  created_by_user_id  int REFERENCES auth.app_user(id) ON DELETE SET NULL,
  updated_by          text NOT NULL CHECK (updated_by ~ '^(user:[0-9]{1,10}|air)$'),
  source_run_id       bigint,
  status              text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
  version             int NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  deleted_at          timestamptz
);
CREATE INDEX file_updated_ix ON core.file (updated_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX file_listing_ix ON core.file (listing_id) WHERE listing_id IS NOT NULL;
COMMENT ON TABLE core.file IS 'Files of the Files drawer: neighborhood, house and research details in Markdown. A person or AiR writes them.';
COMMENT ON COLUMN core.file.id IS 'File id. The deep link is /?file=<id>.';
COMMENT ON COLUMN core.file.title IS 'Short title that the person can change. 1 to 120 characters.';
COMMENT ON COLUMN core.file.kind IS 'Kind: house, neighborhood, research or note.';
COMMENT ON COLUMN core.file.listing_id IS 'Listing of a house File. Null for other Files.';
COMMENT ON COLUMN core.file.saved_area_id IS 'Saved area of a neighborhood File (core.saved_area of stream S5). No foreign key.';
COMMENT ON COLUMN core.file.body_md IS 'File text in Markdown. 200000 characters or fewer.';
COMMENT ON COLUMN core.file.created_by IS 'Actor that created the File: user:<id> or air.';
COMMENT ON COLUMN core.file.created_by_user_id IS 'User that created the File. Null for a File of AiR.';
COMMENT ON COLUMN core.file.updated_by IS 'Actor of the last change: user:<id> or air.';
COMMENT ON COLUMN core.file.source_run_id IS 'AiR research run that wrote the File (core.air_run of stream S3). No foreign key.';
COMMENT ON COLUMN core.file.status IS 'Status: active or archived.';
COMMENT ON COLUMN core.file.version IS 'Version number. Each change adds 1. The autosave sends it to detect a change of the other person.';
COMMENT ON COLUMN core.file.created_at IS 'Time when the File was created.';
COMMENT ON COLUMN core.file.updated_at IS 'Time of the last change of the title, the text or the status.';
COMMENT ON COLUMN core.file.deleted_at IS 'Time of the soft delete. Null for a File that is not deleted.';

-- 2. Notes -----------------------------------------------------------------------------------------------

CREATE TABLE core.file_note (
  file_id         bigint NOT NULL REFERENCES core.file(id) ON DELETE CASCADE,
  author_user_id  int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  body            text NOT NULL DEFAULT '' CHECK (length(body) <= 20000),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (file_id, author_user_id)
);
COMMENT ON TABLE core.file_note IS 'The note of each person on each File. One row for each person and File.';
COMMENT ON COLUMN core.file_note.file_id IS 'File of the note.';
COMMENT ON COLUMN core.file_note.author_user_id IS 'Person that writes the note.';
COMMENT ON COLUMN core.file_note.body IS 'Note text. 20000 characters or fewer.';
COMMENT ON COLUMN core.file_note.updated_at IS 'Time of the last change of the note.';

-- 3. Reviews ---------------------------------------------------------------------------------------------

CREATE TABLE core.file_review (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  file_id           bigint NOT NULL REFERENCES core.file(id) ON DELETE CASCADE,
  requested_by      int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  reviewer_user_id  int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  note              text CHECK (length(note) <= 2000),
  state             text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done')),
  created_at        timestamptz NOT NULL DEFAULT now(),
  done_at           timestamptz,
  CHECK ((state = 'done') = (done_at IS NOT NULL))
);
CREATE UNIQUE INDEX file_review_one_open_ix ON core.file_review (file_id) WHERE state = 'open';
CREATE INDEX file_review_reviewer_ix ON core.file_review (reviewer_user_id) WHERE state = 'open';
COMMENT ON TABLE core.file_review IS 'Review requests on Files. One person flags a File for the other person. One open review for each File.';
COMMENT ON COLUMN core.file_review.id IS 'Review id.';
COMMENT ON COLUMN core.file_review.file_id IS 'File to review.';
COMMENT ON COLUMN core.file_review.requested_by IS 'Person that asked for the review.';
COMMENT ON COLUMN core.file_review.reviewer_user_id IS 'Person that must review the File.';
COMMENT ON COLUMN core.file_review.note IS 'Short note of the request. Optional.';
COMMENT ON COLUMN core.file_review.state IS 'State: open or done.';
COMMENT ON COLUMN core.file_review.created_at IS 'Time of the request.';
COMMENT ON COLUMN core.file_review.done_at IS 'Time when the review was marked done. Null while it is open.';

-- 4. Comments --------------------------------------------------------------------------------------------

CREATE TABLE core.file_comment (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  file_id         bigint NOT NULL REFERENCES core.file(id) ON DELETE CASCADE,
  review_id       bigint REFERENCES core.file_review(id) ON DELETE SET NULL,
  author_user_id  int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  body            text NOT NULL CHECK (length(btrim(body)) BETWEEN 1 AND 4000),
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX file_comment_file_ix ON core.file_comment (file_id, created_at);
COMMENT ON TABLE core.file_comment IS 'Comments of the persons on a File.';
COMMENT ON COLUMN core.file_comment.id IS 'Comment id.';
COMMENT ON COLUMN core.file_comment.file_id IS 'File of the comment.';
COMMENT ON COLUMN core.file_comment.review_id IS 'Open review at the time of the comment. Null when no review was open.';
COMMENT ON COLUMN core.file_comment.author_user_id IS 'Person that wrote the comment.';
COMMENT ON COLUMN core.file_comment.body IS 'Comment text. 1 to 4000 characters.';
COMMENT ON COLUMN core.file_comment.created_at IS 'Time of the comment.';

-- 5. Seen ------------------------------------------------------------------------------------------------

CREATE TABLE core.file_seen (
  file_id  bigint NOT NULL REFERENCES core.file(id) ON DELETE CASCADE,
  user_id  int NOT NULL REFERENCES auth.app_user(id) ON DELETE CASCADE,
  seen_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (file_id, user_id)
);
COMMENT ON TABLE core.file_seen IS 'Time when each person last opened each File. A change of the other person after it gives the unread dot.';
COMMENT ON COLUMN core.file_seen.file_id IS 'File that the person opened.';
COMMENT ON COLUMN core.file_seen.user_id IS 'Person that opened the File.';
COMMENT ON COLUMN core.file_seen.seen_at IS 'Time of the last open.';

-- Grants -------------------------------------------------------------------------------------------------
-- The app writes each table. The worker (AiR research runs of stream S3) creates and changes Files.
-- The explorer reads each table. scout_readonly gets its grants in the integration migration 1290.
GRANT SELECT, INSERT, UPDATE, DELETE ON core.file, core.file_note, core.file_review, core.file_comment,
  core.file_seen TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.file TO scout_worker;
GRANT SELECT ON core.file_note, core.file_review, core.file_comment, core.file_seen TO scout_worker;
GRANT SELECT ON core.file, core.file_note, core.file_review, core.file_comment, core.file_seen TO scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.file_seen, core.file_comment, core.file_review, core.file_note, core.file;
RESET ROLE;
