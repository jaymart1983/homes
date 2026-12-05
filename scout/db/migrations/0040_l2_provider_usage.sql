-- migrate:up
-- Work package L2. Provider budget settings and the request counter
-- (subsystem-listings.md sections 5.5 and 8.1, PLAN.md section 6.2, check E-11).
-- This file adds the billing columns to jobs.provider and creates jobs.provider_usage.
-- The code (scout/scout/egress/budget.py) holds the hard limits: the 50 USD ceiling and the price floors.
-- A setting in this table can lower a limit. No setting can raise a limit above the code values.
SET LOCAL ROLE scout_owner;

-- Billing settings on jobs.provider -----------------------------------------------------------------

ALTER TABLE jobs.provider
  ADD COLUMN billing_mode                  text NOT NULL DEFAULT 'free'
             CHECK (billing_mode IN ('free', 'credits', 'pro')),
  ADD COLUMN credit_price_usd              numeric(10,6) CHECK (credit_price_usd > 0),
  ADD COLUMN credits_per_request           smallint NOT NULL DEFAULT 1
             CHECK (credits_per_request BETWEEN 1 AND 100),
  ADD COLUMN plan_fee_usd                  numeric(8,2) CHECK (plan_fee_usd >= 0),
  ADD COLUMN plan_included                 int CHECK (plan_included > 0),
  ADD COLUMN overage_price_usd             numeric(10,6) CHECK (overage_price_usd > 0),
  ADD COLUMN daily_credit_limit            int CHECK (daily_credit_limit >= 0),
  ADD COLUMN first_load_daily_credit_limit int CHECK (first_load_daily_credit_limit >= 0),
  ADD COLUMN budget_phase                  text NOT NULL DEFAULT 'steady'
             CHECK (budget_phase IN ('first_load', 'steady')),
  ADD COLUMN alert_target_credits          int CHECK (alert_target_credits > 0);

-- Credits mode needs a price. PRO mode needs the fee, the included credits and the overage price.
ALTER TABLE jobs.provider
  ADD CONSTRAINT provider_credits_mode_price CHECK (billing_mode <> 'credits' OR credit_price_usd IS NOT NULL),
  ADD CONSTRAINT provider_pro_mode_plan CHECK (
    billing_mode <> 'pro'
    OR (plan_fee_usd IS NOT NULL AND plan_included IS NOT NULL AND overage_price_usd IS NOT NULL));

COMMENT ON COLUMN jobs.provider.monthly_cap_usd IS 'Monthly cost cap in USD for a paid source. Null means the code ceiling. The code ceiling of 50 USD always applies.';
COMMENT ON COLUMN jobs.provider.billing_mode IS 'Billing mode: free (no credits), credits (price for each credit) or pro (plan fee with included credits).';
COMMENT ON COLUMN jobs.provider.credit_price_usd IS 'Measured price of one credit in USD, for credits mode. The code refuses a value below 0.005.';
COMMENT ON COLUMN jobs.provider.credits_per_request IS 'Credits that the counter reserves before each request, for example 1 for RealtyAPI.';
COMMENT ON COLUMN jobs.provider.plan_fee_usd IS 'Monthly plan fee in USD, for pro mode.';
COMMENT ON COLUMN jobs.provider.plan_included IS 'Credits included in the plan each month, for pro mode. The code refuses a value above 20000.';
COMMENT ON COLUMN jobs.provider.overage_price_usd IS 'Price of one credit above the plan in USD, for pro mode. The code refuses a value below 0.004.';
COMMENT ON COLUMN jobs.provider.daily_credit_limit IS 'Maximum credits each day in the steady state. Null means no daily credit limit.';
COMMENT ON COLUMN jobs.provider.first_load_daily_credit_limit IS 'Maximum credits each day while budget_phase is first_load. Null means daily_credit_limit applies.';
COMMENT ON COLUMN jobs.provider.budget_phase IS 'Budget phase: first_load or steady. It selects the daily credit limit.';
COMMENT ON COLUMN jobs.provider.alert_target_credits IS 'Monthly credit target for the usage alerts at 50, 80 and 95 percent. Null means no usage alert.';

-- Counter ------------------------------------------------------------------------------------------

CREATE TABLE jobs.provider_usage (
  provider_key        text NOT NULL REFERENCES jobs.provider(key) ON UPDATE CASCADE,
  day                 date NOT NULL,
  month               date NOT NULL GENERATED ALWAYS AS (date_trunc('month', day::timestamp)::date) STORED,
  requests            int NOT NULL DEFAULT 0 CHECK (requests >= 0),
  credits             int NOT NULL DEFAULT 0 CHECK (credits >= 0),
  credit_corrections  int NOT NULL DEFAULT 0,
  cost_usd            numeric(10,4) NOT NULL DEFAULT 0 CHECK (cost_usd >= 0),
  refused             int NOT NULL DEFAULT 0 CHECK (refused >= 0),
  manual_refreshes    smallint NOT NULL DEFAULT 0 CHECK (manual_refreshes >= 0),
  vendor_balance      int,
  vendor_balance_at   timestamptz,
  updated_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (provider_key, day),
  CHECK ((vendor_balance IS NULL) = (vendor_balance_at IS NULL))
);
CREATE INDEX provider_usage_month_ix ON jobs.provider_usage (provider_key, month);
CREATE INDEX provider_usage_balance_ix ON jobs.provider_usage (provider_key, vendor_balance_at DESC)
  WHERE vendor_balance_at IS NOT NULL;
COMMENT ON TABLE jobs.provider_usage IS 'Request and credit counter of each provider for each day (America/Denver). The budget module reserves credits here before each request.';
COMMENT ON COLUMN jobs.provider_usage.provider_key IS 'Provider of the count (jobs.provider).';
COMMENT ON COLUMN jobs.provider_usage.day IS 'Calendar day in America/Denver time.';
COMMENT ON COLUMN jobs.provider_usage.month IS 'First day of the calendar month of the day. The database calculates this column.';
COMMENT ON COLUMN jobs.provider_usage.requests IS 'Count of requests that got a reservation on this day.';
COMMENT ON COLUMN jobs.provider_usage.credits IS 'Credits used on this day: the reservations plus the corrections from the vendor balance.';
COMMENT ON COLUMN jobs.provider_usage.credit_corrections IS 'Sum of the corrections to the reserved credits on this day. A positive value means requests cost more than the reservation.';
COMMENT ON COLUMN jobs.provider_usage.cost_usd IS 'Cost of the credits of the day at the credit price, in credits mode only. It is 0 in free mode and in pro mode. Use the month spend formula for pro mode.';
COMMENT ON COLUMN jobs.provider_usage.refused IS 'Count of reservations that a budget limit refused on this day.';
COMMENT ON COLUMN jobs.provider_usage.manual_refreshes IS 'Count of manual refreshes on this day. The code permits 2 each day.';
COMMENT ON COLUMN jobs.provider_usage.vendor_balance IS 'Last credit balance that the vendor reported on this day (header x-credits-remaining).';
COMMENT ON COLUMN jobs.provider_usage.vendor_balance_at IS 'Time of the last vendor balance.';
COMMENT ON COLUMN jobs.provider_usage.updated_at IS 'Time of the last change.';

-- query_data cannot read this table. The counter is operations data, like jobs.provider.
GRANT SELECT, INSERT, UPDATE ON jobs.provider_usage TO scout_worker, scout_app;
GRANT SELECT ON jobs.provider_usage TO scout_explorer;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE jobs.provider_usage;
ALTER TABLE jobs.provider
  DROP CONSTRAINT provider_pro_mode_plan,
  DROP CONSTRAINT provider_credits_mode_price,
  DROP COLUMN alert_target_credits,
  DROP COLUMN budget_phase,
  DROP COLUMN first_load_daily_credit_limit,
  DROP COLUMN daily_credit_limit,
  DROP COLUMN overage_price_usd,
  DROP COLUMN plan_included,
  DROP COLUMN plan_fee_usd,
  DROP COLUMN credits_per_request,
  DROP COLUMN credit_price_usd,
  DROP COLUMN billing_mode;
COMMENT ON COLUMN jobs.provider.monthly_cap_usd IS 'Monthly cost cap in USD for a paid source. Code also applies a hard ceiling.';
RESET ROLE;
