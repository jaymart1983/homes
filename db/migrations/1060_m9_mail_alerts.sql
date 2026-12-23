-- migrate:up
-- Work package M9. Mail links and the alert parser (design subsystem-mail.md sections 10.1 and 13, row M9).
--
-- This file does these steps:
-- 1. It adds the source row alert-mail. Each core.listing_event row of the alert parser names this source.
-- 2. It creates core.mail_link: one row connects one mail thread to one listing, place or event.
-- 3. It creates core.mail_alert_item: one row for each listing in a portal alert message, or one row
--    with parse_failed for a message that the parser cannot read.
-- 4. It creates ops.mail_alert_state: one row with the JMAP state and the last run of the alert parser.
--
-- Visibility:
-- - core.mail_link holds the subject of a personal message. The explorer and query_data cannot read it.
-- - The explorer shows core.mail_alert_item and ops.mail_alert_state as view only.
-- - query_data reads none of the three tables, because the text in them comes from mail of an outside
--   sender (design section 10.3). Thus no row in readonly-tables.txt.
SET LOCAL ROLE scout_owner;

-- 1. Source row --------------------------------------------------------------------------------------

INSERT INTO core.source (slug, name, kind, attribution, trust_rank)
VALUES ('alert-mail', 'Portal alert mail', 'mail', 'Listing alert mail of a portal, read from the alerts mailbox', 80)
ON CONFLICT (slug) DO NOTHING;

-- 2. Mail links --------------------------------------------------------------------------------------

CREATE TABLE core.mail_link (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scope        text NOT NULL CHECK (scope IN ('own', 'alerts')),
  user_id      int REFERENCES auth.app_user(id) ON DELETE CASCADE,
  thread_id    text NOT NULL CHECK (thread_id ~ '^[A-Za-z0-9_-]{1,255}$'),
  message_id   text CHECK (length(message_id) <= 998),
  entity_type  text NOT NULL CHECK (entity_type IN ('listing', 'place', 'event')),
  entity_id    bigint NOT NULL,
  kind         text NOT NULL CHECK (kind IN ('manual', 'auto', 'sent_from')),
  subject      text CHECK (length(subject) <= 200),
  created_by   text NOT NULL CHECK (length(created_by) <= 100),
  created_at   timestamptz NOT NULL DEFAULT now(),
  -- A link in a personal mailbox belongs to the user of that mailbox. The alerts mailbox is shared.
  CHECK ((scope = 'own') = (user_id IS NOT NULL)),
  -- Only the alert parser writes an auto link, and it reads only the alerts mailbox.
  CHECK (kind <> 'auto' OR scope = 'alerts')
);
ALTER TABLE core.mail_link OWNER TO scout_owner;
CREATE UNIQUE INDEX mail_link_one_ix
  ON core.mail_link (thread_id, entity_type, entity_id, scope, COALESCE(user_id, 0));
CREATE INDEX mail_link_entity_ix ON core.mail_link (entity_type, entity_id);

COMMENT ON TABLE core.mail_link IS 'One row connects one mail thread to one listing, place or event. The listing panel and the place panel show the linked threads. Not visible in the explorer.';
COMMENT ON COLUMN core.mail_link.id IS 'Row id.';
COMMENT ON COLUMN core.mail_link.scope IS 'Mailbox of the thread: own (the personal mailbox of user_id) or alerts (the shared alerts mailbox).';
COMMENT ON COLUMN core.mail_link.user_id IS 'User of the personal mailbox. Only this user sees the link. Null for the shared alerts mailbox.';
COMMENT ON COLUMN core.mail_link.thread_id IS 'JMAP thread ID in the mailbox account. A new reply stays in the same thread, so the link stays valid.';
COMMENT ON COLUMN core.mail_link.message_id IS 'Message-ID header of the message that the link started from. The text comes from the sender and is not trusted. Null when the message has none.';
COMMENT ON COLUMN core.mail_link.entity_type IS 'Type of the linked row: listing (core.listing), place (core.place) or event (core.event).';
COMMENT ON COLUMN core.mail_link.entity_id IS 'Id of the linked row. No foreign key, because the type column selects the table.';
COMMENT ON COLUMN core.mail_link.kind IS 'manual (a person made the link), auto (the alert parser matched a listing) or sent_from (a message that a person wrote from the panel).';
COMMENT ON COLUMN core.mail_link.subject IS 'Subject of the message at link time, cut to 200 characters. The text comes from the sender and is not trusted.';
COMMENT ON COLUMN core.mail_link.created_by IS 'Actor text of the creator: user:<id> or connector:alert-mail.';
COMMENT ON COLUMN core.mail_link.created_at IS 'Time when the row was created.';

GRANT SELECT, INSERT, DELETE ON core.mail_link TO scout_app;
GRANT SELECT, INSERT ON core.mail_link TO scout_worker;
REVOKE ALL ON core.mail_link FROM scout_explorer, scout_readonly;

-- 3. Alert items -------------------------------------------------------------------------------------

CREATE TABLE core.mail_alert_item (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  email_id          text NOT NULL CHECK (email_id ~ '^[A-Za-z0-9_-]{1,255}$'),
  item_index        smallint NOT NULL CHECK (item_index >= 0),
  thread_id         text NOT NULL CHECK (thread_id ~ '^[A-Za-z0-9_-]{1,255}$'),
  message_id        text CHECK (length(message_id) <= 998),
  received_at       timestamptz NOT NULL,
  sender_domain     text CHECK (length(sender_domain) <= 253),
  portal            text CHECK (portal IN ('redfin', 'zillow', 'realtor')),
  parser            text CHECK (length(parser) <= 40),
  parse_status      text NOT NULL CHECK (parse_status IN ('parsed', 'partial', 'parse_failed')),
  fail_reason       text CHECK (fail_reason IN ('no_parser', 'no_body', 'no_listing_found', 'bad_sender')),
  event_type        text CHECK (event_type IN ('new_listing', 'price_change', 'status_change', 'open_house', 'sold', 'other')),
  address_text      text CHECK (length(address_text) <= 200),
  city              text CHECK (length(city) <= 60),
  state             char(2),
  postal_code       text CHECK (postal_code ~ '^[0-9]{5}$'),
  price             int CHECK (price >= 0),
  beds              smallint CHECK (beds >= 0),
  baths             numeric(3,1) CHECK (baths >= 0),
  sqft              int CHECK (sqft >= 0),
  external_scheme   text CHECK (external_scheme IN ('redfin', 'zillow', 'realtor')),
  external_id       text CHECK (length(external_id) <= 40),
  match_status      text NOT NULL DEFAULT 'none' CHECK (match_status IN ('none', 'matched', 'unmatched', 'ambiguous')),
  match_method      text CHECK (match_method IN ('external_id', 'address')),
  listing_id        bigint REFERENCES core.listing(id) ON DELETE SET NULL,
  listing_event_id  bigint REFERENCES core.listing_event(id) ON DELETE SET NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  UNIQUE (email_id, item_index),
  -- A failed message has one row with no listing data. Each other row has an address.
  CHECK ((parse_status = 'parse_failed') = (fail_reason IS NOT NULL)),
  CHECK ((parse_status = 'parse_failed') = (address_text IS NULL)),
  CHECK (parse_status <> 'parse_failed' OR (item_index = 0 AND match_status = 'none')),
  CHECK ((parse_status = 'parsed') = (address_text IS NOT NULL AND price IS NOT NULL)),
  CHECK ((external_scheme IS NULL) = (external_id IS NULL)),
  CHECK ((match_status = 'matched') = (match_method IS NOT NULL))
);
ALTER TABLE core.mail_alert_item OWNER TO scout_owner;
CREATE INDEX mail_alert_item_listing_ix ON core.mail_alert_item (listing_id) WHERE listing_id IS NOT NULL;
CREATE INDEX mail_alert_item_received_ix ON core.mail_alert_item (received_at);

COMMENT ON TABLE core.mail_alert_item IS 'One row for each listing in a portal alert message of the alerts mailbox. A message that the parser cannot read has one row with parse_failed. The alert parser of the worker writes the rows. The listing row changes only through API data, never through this table.';
COMMENT ON COLUMN core.mail_alert_item.id IS 'Row id.';
COMMENT ON COLUMN core.mail_alert_item.email_id IS 'JMAP Email ID of the message in the alerts account.';
COMMENT ON COLUMN core.mail_alert_item.item_index IS 'Position of the listing in the message, from 0. A parse_failed row has 0.';
COMMENT ON COLUMN core.mail_alert_item.thread_id IS 'JMAP thread ID of the message in the alerts account.';
COMMENT ON COLUMN core.mail_alert_item.message_id IS 'Message-ID header of the message. The text comes from the sender and is not trusted.';
COMMENT ON COLUMN core.mail_alert_item.received_at IS 'Time when the mail server received the message.';
COMMENT ON COLUMN core.mail_alert_item.sender_domain IS 'Domain of the From header address, in lower case.';
COMMENT ON COLUMN core.mail_alert_item.portal IS 'Portal of the parser that read the message: redfin, zillow or realtor. Null when no parser knows the sender domain.';
COMMENT ON COLUMN core.mail_alert_item.parser IS 'Name and version of the parser, for example redfin/1.';
COMMENT ON COLUMN core.mail_alert_item.parse_status IS 'parsed (address and price), partial (address, no price) or parse_failed (the parser found no listing).';
COMMENT ON COLUMN core.mail_alert_item.fail_reason IS 'Reason of a parse_failed row: no_parser, no_body, no_listing_found or bad_sender. Null for each other row.';
COMMENT ON COLUMN core.mail_alert_item.event_type IS 'Type of the alert: new_listing, price_change, status_change, open_house, sold or other.';
COMMENT ON COLUMN core.mail_alert_item.address_text IS 'Address text from the message: street, unit, city, state and ZIP code. Not trusted.';
COMMENT ON COLUMN core.mail_alert_item.city IS 'City from the message.';
COMMENT ON COLUMN core.mail_alert_item.state IS 'Two-letter state from the message.';
COMMENT ON COLUMN core.mail_alert_item.postal_code IS 'Five-digit ZIP code from the message.';
COMMENT ON COLUMN core.mail_alert_item.price IS 'Price from the message in USD.';
COMMENT ON COLUMN core.mail_alert_item.beds IS 'Bedroom count from the message.';
COMMENT ON COLUMN core.mail_alert_item.baths IS 'Bathroom count from the message.';
COMMENT ON COLUMN core.mail_alert_item.sqft IS 'Floor area from the message in square feet.';
COMMENT ON COLUMN core.mail_alert_item.external_scheme IS 'Id scheme of external_id: redfin, zillow or realtor (as core.listing_external_id.scheme).';
COMMENT ON COLUMN core.mail_alert_item.external_id IS 'Property ID that the parser read from a link of the message. The server never opens the link.';
COMMENT ON COLUMN core.mail_alert_item.match_status IS 'none (not tried), matched (one listing), unmatched (no listing) or ambiguous (more than one listing has the address).';
COMMENT ON COLUMN core.mail_alert_item.match_method IS 'How the match was made: external_id or address. Null when no listing matched.';
COMMENT ON COLUMN core.mail_alert_item.listing_id IS 'Matched listing (core.listing). Null when no listing matched.';
COMMENT ON COLUMN core.mail_alert_item.listing_event_id IS 'The core.listing_event row of kind alert that this item made. Null when no listing matched.';
COMMENT ON COLUMN core.mail_alert_item.created_at IS 'Time when the row was created.';

GRANT SELECT, INSERT, UPDATE, DELETE ON core.mail_alert_item TO scout_worker;
GRANT SELECT ON core.mail_alert_item TO scout_app, scout_explorer;
REVOKE ALL ON core.mail_alert_item FROM scout_readonly;

-- 4. State of the alert parser -----------------------------------------------------------------------

CREATE TABLE ops.mail_alert_state (
  id           boolean PRIMARY KEY DEFAULT true CHECK (id),
  email_state  text CHECK (length(email_state) <= 500),
  last_run_at  timestamptz,
  last_ok_at   timestamptz,
  last_error   text CHECK (length(last_error) <= 500),
  updated_at   timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE ops.mail_alert_state OWNER TO scout_owner;

COMMENT ON TABLE ops.mail_alert_state IS 'One row with the state of the alert parser: the JMAP Email state of the alerts account after the last complete run and the time of the last run.';
COMMENT ON COLUMN ops.mail_alert_state.id IS 'Always true. The table has one row.';
COMMENT ON COLUMN ops.mail_alert_state.email_state IS 'JMAP Email state of the alerts account after the last complete run. The next run asks for the changes after it. Null before the first complete run.';
COMMENT ON COLUMN ops.mail_alert_state.last_run_at IS 'Time when the last run ended.';
COMMENT ON COLUMN ops.mail_alert_state.last_ok_at IS 'Time of the last run that ended with no error.';
COMMENT ON COLUMN ops.mail_alert_state.last_error IS 'Short text of the error that stopped the last run. Null when the last run had no error.';
COMMENT ON COLUMN ops.mail_alert_state.updated_at IS 'Time of the last change to the row.';

INSERT INTO ops.mail_alert_state (id) VALUES (true);

GRANT SELECT, UPDATE ON ops.mail_alert_state TO scout_worker;
GRANT SELECT ON ops.mail_alert_state TO scout_app, scout_explorer;
REVOKE ALL ON ops.mail_alert_state FROM scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE ops.mail_alert_state;
DROP TABLE core.mail_alert_item;
DROP TABLE core.mail_link;
DELETE FROM core.listing_event e USING core.source s WHERE s.id = e.source_id AND s.slug = 'alert-mail';
DELETE FROM core.source WHERE slug = 'alert-mail';
RESET ROLE;
