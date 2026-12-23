-- migrate:up
-- Work package L2, review fixes (subsystem-listings.md sections 5.5 and 8.1).
-- 1. jobs.provider.billing_cycle_day: the month window of the counter starts on this day.
--    The window then agrees with the plan cycle of the vendor.
-- 2. jobs.provider_reservation: one row for each request that has a reservation and no settlement.
--    settle() uses these rows to split a vendor balance drop between requests that overlap,
--    and requests that ended with an error after they possibly left.
SET LOCAL ROLE scout_owner;

ALTER TABLE jobs.provider
  ADD COLUMN billing_cycle_day smallint CHECK (billing_cycle_day BETWEEN 1 AND 31);
COMMENT ON COLUMN jobs.provider.billing_cycle_day IS 'First day of the billing cycle of the vendor plan (America/Denver). The monthly limits count from this day. Null means the calendar month. A day past the month end means the last day of the month.';

CREATE TABLE jobs.provider_reservation (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  provider_key  text NOT NULL REFERENCES jobs.provider(key) ON UPDATE CASCADE ON DELETE CASCADE,
  credits       int NOT NULL CHECK (credits > 0),
  seen_credits  int NOT NULL DEFAULT 0 CHECK (seen_credits >= 0 AND seen_credits <= credits),
  reserved_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
  failed_at     timestamptz
);
CREATE INDEX provider_reservation_provider_ix ON jobs.provider_reservation (provider_key, reserved_at);
COMMENT ON TABLE jobs.provider_reservation IS 'Open reservations of the budget counter: requests with a reservation and no settlement or release. settle() deletes the row of its request.';
COMMENT ON COLUMN jobs.provider_reservation.id IS 'Reservation ID.';
COMMENT ON COLUMN jobs.provider_reservation.provider_key IS 'Provider of the request (jobs.provider).';
COMMENT ON COLUMN jobs.provider_reservation.credits IS 'Credits that the counter reserved for the request.';
COMMENT ON COLUMN jobs.provider_reservation.seen_credits IS 'Credits of this request that an earlier settlement already found in a vendor balance drop.';
COMMENT ON COLUMN jobs.provider_reservation.reserved_at IS 'Time of the reservation.';
COMMENT ON COLUMN jobs.provider_reservation.failed_at IS 'Time when the request ended with an error after it possibly left. Null while the request waits for a response.';

-- query_data cannot read this table. It is operations data, like jobs.provider_usage.
GRANT SELECT, INSERT, UPDATE, DELETE ON jobs.provider_reservation TO scout_worker, scout_app;
GRANT SELECT ON jobs.provider_reservation TO scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE jobs.provider_reservation;
ALTER TABLE jobs.provider DROP COLUMN billing_cycle_day;
RESET ROLE;
