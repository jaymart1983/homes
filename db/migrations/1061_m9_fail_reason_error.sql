-- migrate:up
-- Work package M9. The fail reason "error" of core.mail_alert_item.
--
-- The alert parser writes one parse_failed row with the reason "error" for a message that caused an
-- error in the parser or in the database write. Without this row, the next run reads the same message
-- again, fails again and never reads the later messages.
SET LOCAL ROLE scout_owner;

ALTER TABLE core.mail_alert_item DROP CONSTRAINT mail_alert_item_fail_reason_check;
ALTER TABLE core.mail_alert_item ADD CONSTRAINT mail_alert_item_fail_reason_check
  CHECK (fail_reason IN ('no_parser', 'no_body', 'no_listing_found', 'bad_sender', 'error'));

COMMENT ON COLUMN core.mail_alert_item.parse_status IS 'parsed (address and price), partial (address, no price) or parse_failed (the parser found no listing, or the message caused an error).';
COMMENT ON COLUMN core.mail_alert_item.fail_reason IS 'Reason of a parse_failed row: no_parser, no_body, no_listing_found, bad_sender or error (the message caused an error in the parser or in the database write). Null for each other row.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
-- The old check does not permit the reason "error". The alert parser reads these messages again at its
-- next full scan.
DELETE FROM core.mail_alert_item WHERE fail_reason = 'error';
ALTER TABLE core.mail_alert_item DROP CONSTRAINT mail_alert_item_fail_reason_check;
ALTER TABLE core.mail_alert_item ADD CONSTRAINT mail_alert_item_fail_reason_check
  CHECK (fail_reason IN ('no_parser', 'no_body', 'no_listing_found', 'bad_sender'));
COMMENT ON COLUMN core.mail_alert_item.parse_status IS 'parsed (address and price), partial (address, no price) or parse_failed (the parser found no listing).';
COMMENT ON COLUMN core.mail_alert_item.fail_reason IS 'Reason of a parse_failed row: no_parser, no_body, no_listing_found or bad_sender. Null for each other row.';
RESET ROLE;
