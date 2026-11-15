-- migrate:up
-- Work package M3. Ingest job for inbound mail (design subsystem-mail.md sections 5.2 and 5.4).
--
-- This file does these steps:
-- 1. It creates ops.mail_ingest: one row for each R2 object that the ingest job saw. The row holds the
--    delivery status. It holds no message body and no subject.
-- 2. It creates ops.mail_alert_sender: the sender domains that can send a listing alert to alerts@.
-- 3. It creates ops.mail_ingest_state: one row with the time of the last run and the last complete list.
-- 4. It adds the provider row r2-mail-inbound. The worker reads the R2 bucket through scout.egress with
--    this row. The row is off and has no host after install. The owner sets the host and turns it on
--    with scout/ops/runbooks/mail-ingest.md.
--
-- Visibility: the explorer shows the three tables as view only. query_data cannot read them, because
-- they hold mail addresses. Thus no row in readonly-tables.txt.
SET LOCAL ROLE scout_owner;

-- 1. Ingest rows ------------------------------------------------------------------------------------

CREATE TABLE ops.mail_ingest (
  r2_key              text PRIMARY KEY CHECK (r2_key ~ '^inbound/[0-9]{8}T[0-9]{9}Z-[0-9a-f]{32}\.eml$'),
  envelope_sender     text NOT NULL CHECK (length(envelope_sender) <= 1024),
  envelope_recipient  text NOT NULL CHECK (length(envelope_recipient) <= 1024),
  size_bytes          bigint CHECK (size_bytes >= 0),
  message_id          text CHECK (length(message_id) <= 1024),
  edge_verdict        text CHECK (length(edge_verdict) <= 200),
  status              text NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'delivering', 'delivered', 'held', 'held_failed')),
  delivery            text CHECK (delivery IN ('smtp', 'import', 'found')),
  attempts            int NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  last_error          text CHECK (length(last_error) <= 500),
  first_seen_at       timestamptz NOT NULL DEFAULT now(),
  delivering_at       timestamptz,
  finished_at         timestamptz,
  object_deleted_at   timestamptz,
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CHECK ((status IN ('delivered', 'held')) = (finished_at IS NOT NULL)),
  CHECK (status <> 'delivering' OR delivering_at IS NOT NULL)
);
ALTER TABLE ops.mail_ingest OWNER TO scout_owner;
CREATE INDEX mail_ingest_open_ix ON ops.mail_ingest (status, updated_at)
  WHERE status IN ('pending', 'delivering', 'held_failed') OR object_deleted_at IS NULL;

COMMENT ON TABLE ops.mail_ingest IS 'One row for each inbound message object in the R2 bucket scout-mail-inbound. The ingest job of the worker writes the delivery status here. No message body and no subject.';
COMMENT ON COLUMN ops.mail_ingest.r2_key IS 'Object key in R2 (contract scout/contracts/mail-edge-object.json). The key is also the value of the header X-Scout-R2-Key of the delivered message.';
COMMENT ON COLUMN ops.mail_ingest.envelope_sender IS 'Envelope sender (SMTP MAIL FROM) from the object metadata. A null sender is the text <>.';
COMMENT ON COLUMN ops.mail_ingest.envelope_recipient IS 'Original envelope recipient (SMTP RCPT TO) from the object metadata, with the +tag. Empty when the object has no valid recipient.';
COMMENT ON COLUMN ops.mail_ingest.size_bytes IS 'Size of the raw message in bytes.';
COMMENT ON COLUMN ops.mail_ingest.message_id IS 'Value of the Message-ID header. Null when the message has none. The text comes from the sender and is not trusted.';
COMMENT ON COLUMN ops.mail_ingest.edge_verdict IS 'Value of the header X-Scout-Edge that the ingest job added, for example spf=pass; dkim=pass; dmarc=pass; alert=none.';
COMMENT ON COLUMN ops.mail_ingest.status IS 'pending (not delivered, the job tries again), delivering (a delivery started and its end is not recorded), delivered, held (in the Held mailbox after a permanent SMTP refusal) or held_failed (the Held import also failed, the object stays in R2).';
COMMENT ON COLUMN ops.mail_ingest.delivery IS 'How the message reached the mailbox: smtp (SMTP reply 250), import (JMAP Email/import into Held) or found (the dedupe check found the message after an interrupted delivery). Null while not delivered.';
COMMENT ON COLUMN ops.mail_ingest.attempts IS 'Count of delivery attempts.';
COMMENT ON COLUMN ops.mail_ingest.last_error IS 'Short text of the last failure, for example the SMTP reply code. Null after a success.';
COMMENT ON COLUMN ops.mail_ingest.first_seen_at IS 'Time when the ingest job first saw the object.';
COMMENT ON COLUMN ops.mail_ingest.delivering_at IS 'Time when the last delivery attempt started. The dedupe check searches the mailbox from this time minus a margin.';
COMMENT ON COLUMN ops.mail_ingest.finished_at IS 'Time when the status became delivered or held.';
COMMENT ON COLUMN ops.mail_ingest.object_deleted_at IS 'Time when the job deleted the R2 object. Null while the object exists.';
COMMENT ON COLUMN ops.mail_ingest.updated_at IS 'Time of the last change to the row.';

GRANT SELECT, INSERT, UPDATE, DELETE ON ops.mail_ingest TO scout_worker;
GRANT SELECT ON ops.mail_ingest TO scout_app, scout_explorer;
REVOKE ALL ON ops.mail_ingest FROM scout_readonly;

-- 2. Alert sender domains ---------------------------------------------------------------------------

CREATE TABLE ops.mail_alert_sender (
  domain            text PRIMARY KEY
                    CHECK (domain ~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$'),
  match_subdomains  boolean NOT NULL DEFAULT false,
  portal            text CHECK (length(portal) <= 100),
  note              text CHECK (length(note) <= 500),
  created_at        timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE ops.mail_alert_sender OWNER TO scout_owner;

COMMENT ON TABLE ops.mail_alert_sender IS 'Sender domains that can send a listing alert to the alerts@ address. A message to alerts@ from another domain, or with no DMARC pass, goes to the Quarantine folder. The owner fills the table (owner action 4.7).';
COMMENT ON COLUMN ops.mail_alert_sender.domain IS 'Domain of the From header address, in lower case, for example mail.example.com.';
COMMENT ON COLUMN ops.mail_alert_sender.match_subdomains IS 'True if each subdomain of the domain is also allowed. Default: only the exact domain.';
COMMENT ON COLUMN ops.mail_alert_sender.portal IS 'Name of the portal or service that uses the domain. Display only.';
COMMENT ON COLUMN ops.mail_alert_sender.note IS 'Free note of the owner.';
COMMENT ON COLUMN ops.mail_alert_sender.created_at IS 'Time when the row was created.';

GRANT SELECT ON ops.mail_alert_sender TO scout_worker, scout_explorer;
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.mail_alert_sender TO scout_app;
REVOKE ALL ON ops.mail_alert_sender FROM scout_readonly;

-- 3. State of the ingest job ------------------------------------------------------------------------

CREATE TABLE ops.mail_ingest_state (
  id                   boolean PRIMARY KEY DEFAULT true CHECK (id),
  last_run_at          timestamptz,
  last_list_ok_at      timestamptz,
  objects_listed       int CHECK (objects_listed >= 0),
  last_error           text CHECK (length(last_error) <= 500),
  last_daily_check_on  date,
  updated_at           timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE ops.mail_ingest_state OWNER TO scout_owner;

COMMENT ON TABLE ops.mail_ingest_state IS 'One row with the state of the mail ingest job: the last run, the last complete list of the R2 bucket and the day of the last daily check.';
COMMENT ON COLUMN ops.mail_ingest_state.id IS 'Always true. The table has one row.';
COMMENT ON COLUMN ops.mail_ingest_state.last_run_at IS 'Time when the last run ended.';
COMMENT ON COLUMN ops.mail_ingest_state.last_list_ok_at IS 'Time of the last run that read the complete object list of the bucket.';
COMMENT ON COLUMN ops.mail_ingest_state.objects_listed IS 'Count of objects in the bucket at the last complete list.';
COMMENT ON COLUMN ops.mail_ingest_state.last_error IS 'Short text of the error that stopped the last run. Null when the last run had no such error.';
COMMENT ON COLUMN ops.mail_ingest_state.last_daily_check_on IS 'Day (America/Denver) of the last daily check for old objects and failed imports.';
COMMENT ON COLUMN ops.mail_ingest_state.updated_at IS 'Time of the last change to the row.';

INSERT INTO ops.mail_ingest_state (id) VALUES (true);

GRANT SELECT, UPDATE ON ops.mail_ingest_state TO scout_worker;
GRANT SELECT ON ops.mail_ingest_state TO scout_app, scout_explorer;
REVOKE ALL ON ops.mail_ingest_state FROM scout_readonly;

-- 4. Provider row of the R2 bucket ------------------------------------------------------------------

-- The host is <account id>.r2.cloudflarestorage.com. The account ID is not in the repository.
-- The command "python -m scout.jobs.mail setup" writes the host and the path prefix of the bucket.
-- R2 has no rate rule for this use, so the gap is 0.
INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms)
VALUES ('r2-mail-inbound', 'Cloudflare R2, inbound mail bucket', 'mail', '{}', '{}', 0)
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM jobs.provider p
 WHERE p.key = 'r2-mail-inbound'
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key);
DROP TABLE ops.mail_ingest_state;
DROP TABLE ops.mail_alert_sender;
DROP TABLE ops.mail_ingest;
RESET ROLE;
