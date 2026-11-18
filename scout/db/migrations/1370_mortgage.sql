-- migrate:up
-- Mortgage profile, market rate estimate and listing financing incentives (branch mortgage, owner 2026-11-18).
--
-- This file adds:
-- 1. core.mortgage_profile and core.mortgage_offer: the household mortgage profile and the lender offers.
--    They hold sensitive data (income, credit scores, debts, cash). ONLY scout_app can read them.
--    No grant to scout_worker, scout_explorer or scout_readonly. They are not in readonly-tables.txt.
--    No AI tool and no prompt reads them.
-- 2. core.mortgage_terms: the payment inputs that the app derives from the profile at each save
--    (down payment, loan type, term, points, PMI, tax and insurance defaults, the 20-point credit band of
--    the rate query and the offer rates). It holds no income, no score and no debt.
--    The worker reads it for the rate job and for the AI payment tool. The AI sees only computed outputs.
-- 3. core.mortgage_rate: the cached market rate estimates (CFPB rate checker, Freddie Mac PMMS fallback).
-- 4. core.listing_incentive: rate buydowns, seller concessions and advertised rates of a listing, found by
--    research (description, photo or a web source). Listing data. scout_readonly can read it.
-- 5. The provider rows cfpb-rates and freddie-pmms (off after install), the source mortgage-rates and the
--    settings of the rate job (scout.jobs.mortgage_rates).
--
-- Runbook: scout/ops/runbooks/mortgage.md.
SET LOCAL ROLE scout_owner;

-- 1. Profile and offers (app only) ------------------------------------------------------------------------

CREATE TABLE core.mortgage_profile (
  id                  smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  income_amount       numeric(12,2) CHECK (income_amount >= 0),
  income_period       text NOT NULL DEFAULT 'annual' CHECK (income_period IN ('monthly', 'annual')),
  borrower1_score     smallint CHECK (borrower1_score BETWEEN 300 AND 850),
  borrower2_score     smallint CHECK (borrower2_score BETWEEN 300 AND 850),
  monthly_debts       numeric(10,2) CHECK (monthly_debts >= 0),
  down_cash           numeric(12,2) CHECK (down_cash >= 0),
  down_pct            numeric(5,2) CHECK (down_pct BETWEEN 0 AND 100),
  closing_reserve     numeric(12,2) CHECK (closing_reserve >= 0),
  loan_type           text NOT NULL DEFAULT 'conventional' CHECK (loan_type IN ('conventional', 'fha', 'va')),
  jumbo_aware         boolean NOT NULL DEFAULT true,
  term_years          smallint NOT NULL DEFAULT 30 CHECK (term_years IN (15, 30)),
  points_max          numeric(4,2) NOT NULL DEFAULT 0 CHECK (points_max BETWEEN 0 AND 4),
  pmi_rate_pct        numeric(5,3) CHECK (pmi_rate_pct BETWEEN 0 AND 5),
  tax_rate_slco_pct   numeric(5,3) CHECK (tax_rate_slco_pct BETWEEN 0 AND 5),
  tax_rate_utah_pct   numeric(5,3) CHECK (tax_rate_utah_pct BETWEEN 0 AND 5),
  tax_rate_other_pct  numeric(5,3) CHECK (tax_rate_other_pct BETWEEN 0 AND 5),
  insurance_annual    numeric(10,2) CHECK (insurance_annual >= 0),
  closing_cost_pct    numeric(4,2) NOT NULL DEFAULT 3 CHECK (closing_cost_pct BETWEEN 0 AND 10),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  updated_by          text NOT NULL DEFAULT 'app' CHECK (length(updated_by) BETWEEN 1 AND 80)
);
ALTER TABLE core.mortgage_profile OWNER TO scout_owner;
COMMENT ON TABLE core.mortgage_profile IS 'Household mortgage profile, one row for both users. Sensitive: only scout_app can read it. No AI tool reads it.';
COMMENT ON COLUMN core.mortgage_profile.id IS 'Always 1. The household has one profile.';
COMMENT ON COLUMN core.mortgage_profile.income_amount IS 'Household gross income in USD for income_period. Sensitive.';
COMMENT ON COLUMN core.mortgage_profile.income_period IS 'Period of income_amount: monthly or annual.';
COMMENT ON COLUMN core.mortgage_profile.borrower1_score IS 'Credit score of borrower 1 (300 to 850). Sensitive.';
COMMENT ON COLUMN core.mortgage_profile.borrower2_score IS 'Credit score of borrower 2 (300 to 850). Sensitive.';
COMMENT ON COLUMN core.mortgage_profile.monthly_debts IS 'Monthly debt payments in USD (cars, cards, loans). Sensitive.';
COMMENT ON COLUMN core.mortgage_profile.down_cash IS 'Cash available for the down payment in USD. Null: not given.';
COMMENT ON COLUMN core.mortgage_profile.down_pct IS 'Down payment as a percent of the price. Null: not given.';
COMMENT ON COLUMN core.mortgage_profile.closing_reserve IS 'Cash kept for closing costs in USD.';
COMMENT ON COLUMN core.mortgage_profile.loan_type IS 'Preferred loan type: conventional, fha or va.';
COMMENT ON COLUMN core.mortgage_profile.jumbo_aware IS 'True: a conventional loan above the conforming limit uses the jumbo rate.';
COMMENT ON COLUMN core.mortgage_profile.term_years IS 'Loan term in years: 30 or 15.';
COMMENT ON COLUMN core.mortgage_profile.points_max IS 'Discount points that the household will pay (0 to 4).';
COMMENT ON COLUMN core.mortgage_profile.pmi_rate_pct IS 'PMI rate override in percent of the loan each year. Null: the table of scout.core.mortgage.';
COMMENT ON COLUMN core.mortgage_profile.tax_rate_slco_pct IS 'Property tax rate override for Salt Lake County in percent of the price each year. Null: the county default.';
COMMENT ON COLUMN core.mortgage_profile.tax_rate_utah_pct IS 'Property tax rate override for Utah County in percent of the price each year. Null: the county default.';
COMMENT ON COLUMN core.mortgage_profile.tax_rate_other_pct IS 'Property tax rate override for each other county in percent of the price each year. Null: the default.';
COMMENT ON COLUMN core.mortgage_profile.insurance_annual IS 'Homeowners insurance override in USD each year. Null: the listing estimate, else a percent of the price.';
COMMENT ON COLUMN core.mortgage_profile.closing_cost_pct IS 'Closing costs in percent of the price for the cash to close estimate.';
COMMENT ON COLUMN core.mortgage_profile.updated_at IS 'Time of the last change.';
COMMENT ON COLUMN core.mortgage_profile.updated_by IS 'Actor of the last change, for example user:3.';

CREATE TABLE core.mortgage_offer (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  lender          text NOT NULL CHECK (length(lender) BETWEEN 1 AND 80),
  rate_pct        numeric(6,3) NOT NULL CHECK (rate_pct > 0 AND rate_pct < 20),
  apr_pct         numeric(6,3) CHECK (apr_pct > 0 AND apr_pct < 20),
  points          numeric(5,3) NOT NULL DEFAULT 0 CHECK (points BETWEEN 0 AND 5),
  lender_credits  numeric(10,2) NOT NULL DEFAULT 0 CHECK (lender_credits >= 0),
  lock_days       smallint CHECK (lock_days BETWEEN 0 AND 365),
  lock_expires    date,
  fees            numeric(10,2) NOT NULL DEFAULT 0 CHECK (fees >= 0),
  notes           text NOT NULL DEFAULT '' CHECK (length(notes) <= 2000),
  sort            smallint NOT NULL DEFAULT 0,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.mortgage_offer OWNER TO scout_owner;
COMMENT ON TABLE core.mortgage_offer IS 'Lender offers of the household (rate, points, credits, lock, fees). Only scout_app can read it.';
COMMENT ON COLUMN core.mortgage_offer.id IS 'Offer id.';
COMMENT ON COLUMN core.mortgage_offer.lender IS 'Lender name.';
COMMENT ON COLUMN core.mortgage_offer.rate_pct IS 'Note rate in percent.';
COMMENT ON COLUMN core.mortgage_offer.apr_pct IS 'APR in percent. Null: not given.';
COMMENT ON COLUMN core.mortgage_offer.points IS 'Discount points of the offer (percent of the loan).';
COMMENT ON COLUMN core.mortgage_offer.lender_credits IS 'Lender credits in USD.';
COMMENT ON COLUMN core.mortgage_offer.lock_days IS 'Rate lock period in days. Null: not given.';
COMMENT ON COLUMN core.mortgage_offer.lock_expires IS 'Last day of the rate lock. Null: not given.';
COMMENT ON COLUMN core.mortgage_offer.fees IS 'Lender fees in USD.';
COMMENT ON COLUMN core.mortgage_offer.notes IS 'Notes of the household, 2,000 characters or fewer.';
COMMENT ON COLUMN core.mortgage_offer.sort IS 'Order on the page.';
COMMENT ON COLUMN core.mortgage_offer.created_at IS 'Time of the entry.';
COMMENT ON COLUMN core.mortgage_offer.updated_at IS 'Time of the last change.';

GRANT SELECT, INSERT, UPDATE, DELETE ON core.mortgage_profile TO scout_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.mortgage_offer TO scout_app;

-- 2. Derived payment inputs (app writes, worker reads) ----------------------------------------------------

CREATE TABLE core.mortgage_terms (
  id          smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  terms       jsonb NOT NULL CHECK (jsonb_typeof(terms) = 'object' AND octet_length(terms::text) <= 20000),
  updated_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.mortgage_terms OWNER TO scout_owner;
COMMENT ON TABLE core.mortgage_terms IS 'Payment inputs derived from the mortgage profile at each save (scout.core.mortgage.derive_terms). No income, no score and no debt. The worker reads it. No AI tool reads it directly.';
COMMENT ON COLUMN core.mortgage_terms.id IS 'Always 1.';
COMMENT ON COLUMN core.mortgage_terms.terms IS 'JSON: down_pct, down_cash, loan_type, jumbo_aware, term_years, points_max, pmi_rate_pct, fico_band, tax rates, insurance_annual, closing_cost_pct and offers (id, lender, rate_pct, points, lender_credits, fees).';
COMMENT ON COLUMN core.mortgage_terms.updated_at IS 'Time of the last save of the profile.';

GRANT SELECT, INSERT, UPDATE, DELETE ON core.mortgage_terms TO scout_app;
GRANT SELECT ON core.mortgage_terms TO scout_worker;

-- 3. Market rate cache -------------------------------------------------------------------------------------

CREATE TABLE core.mortgage_rate (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source        text NOT NULL CHECK (source IN ('cfpb', 'pmms')),
  query_key     text NOT NULL CHECK (length(query_key) BETWEEN 1 AND 200),
  as_of         date NOT NULL,
  fetched_at    timestamptz NOT NULL DEFAULT now(),
  loan_type     text NOT NULL CHECK (loan_type IN ('conventional', 'fha', 'va', 'jumbo', 'any')),
  term_years    smallint NOT NULL CHECK (term_years IN (15, 30)),
  ltv_pct       numeric(5,2) CHECK (ltv_pct BETWEEN 0 AND 100),
  query         jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(query) = 'object'),
  distribution  jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(distribution) = 'object'),
  median_rate   numeric(6,3) NOT NULL CHECK (median_rate > 0 AND median_rate < 20),
  run_id        bigint REFERENCES jobs.run(id) ON DELETE SET NULL,
  UNIQUE (source, query_key, as_of)
);
ALTER TABLE core.mortgage_rate OWNER TO scout_owner;
COMMENT ON TABLE core.mortgage_rate IS 'Cached market mortgage rates (estimates). CFPB rate checker distributions for Utah and the Freddie Mac PMMS weekly averages as the fallback.';
COMMENT ON COLUMN core.mortgage_rate.id IS 'Row id.';
COMMENT ON COLUMN core.mortgage_rate.source IS 'cfpb (CFPB Explore interest rates) or pmms (Freddie Mac PMMS weekly national averages).';
COMMENT ON COLUMN core.mortgage_rate.query_key IS 'Key of the query, for example cfpb:conf:30:740:80.';
COMMENT ON COLUMN core.mortgage_rate.as_of IS 'Date of the rate data from the source.';
COMMENT ON COLUMN core.mortgage_rate.fetched_at IS 'Time of the fetch.';
COMMENT ON COLUMN core.mortgage_rate.loan_type IS 'Loan type: conventional, fha, va, jumbo, or any (PMMS).';
COMMENT ON COLUMN core.mortgage_rate.term_years IS 'Term in years: 30 or 15.';
COMMENT ON COLUMN core.mortgage_rate.ltv_pct IS 'Loan to value of the query in percent. Null for PMMS.';
COMMENT ON COLUMN core.mortgage_rate.query IS 'Parameters of the request (state, price, loan amount, credit band, loan type, term).';
COMMENT ON COLUMN core.mortgage_rate.distribution IS 'CFPB answer: rate in percent to the count of lenders. Empty for PMMS.';
COMMENT ON COLUMN core.mortgage_rate.median_rate IS 'Median rate of the distribution, or the PMMS average, in percent.';
COMMENT ON COLUMN core.mortgage_rate.run_id IS 'Run of the rate job (jobs.run).';

GRANT SELECT ON core.mortgage_rate TO scout_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.mortgage_rate TO scout_worker;

-- 4. Listing financing incentives -------------------------------------------------------------------------

CREATE TABLE core.listing_incentive (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  listing_id      bigint NOT NULL REFERENCES core.listing(id) ON DELETE CASCADE,
  kind            text NOT NULL CHECK (kind IN ('temporary_buydown', 'permanent_buydown', 'seller_credit',
                                                'advertised_rate', 'other')),
  schedule        text CHECK (schedule ~ '^[0-9](\.[0-9]{1,2})?(-[0-9](\.[0-9]{1,2})?){1,3}$'),
  rate_pct        numeric(6,3) CHECK (rate_pct > 0 AND rate_pct < 20),
  credit_usd      numeric(10,2) CHECK (credit_usd >= 0),
  conditions      text NOT NULL DEFAULT '' CHECK (length(conditions) <= 500),
  lender          text NOT NULL DEFAULT '' CHECK (length(lender) <= 120),
  expires_on      date,
  source          text NOT NULL CHECK (source IN ('description', 'photo', 'research')),
  source_ref      text NOT NULL DEFAULT '' CHECK (length(source_ref) <= 500),
  quote           text NOT NULL DEFAULT '' CHECK (length(quote) <= 300),
  found_by        text NOT NULL CHECK (length(found_by) BETWEEN 1 AND 80),
  found_at        timestamptz NOT NULL DEFAULT now(),
  hidden_at       timestamptz,
  CHECK (kind <> 'temporary_buydown' OR schedule IS NOT NULL),
  CHECK (kind NOT IN ('permanent_buydown', 'advertised_rate') OR rate_pct IS NOT NULL),
  CHECK (kind <> 'seller_credit' OR credit_usd IS NOT NULL)
);
ALTER TABLE core.listing_incentive OWNER TO scout_owner;
CREATE INDEX listing_incentive_listing_idx ON core.listing_incentive (listing_id) WHERE hidden_at IS NULL;
COMMENT ON TABLE core.listing_incentive IS 'Financing incentives of a listing found by research: rate buydowns, seller credits and advertised rates. Each value is from a source and is not a loan offer.';
COMMENT ON COLUMN core.listing_incentive.id IS 'Incentive id.';
COMMENT ON COLUMN core.listing_incentive.listing_id IS 'Listing (core.listing).';
COMMENT ON COLUMN core.listing_incentive.kind IS 'temporary_buydown (for example 2-1), permanent_buydown, seller_credit, advertised_rate ("rates as low as") or other.';
COMMENT ON COLUMN core.listing_incentive.schedule IS 'Rate reductions of a temporary buydown by year, for example 2-1, 1-0 or 3-2-1.';
COMMENT ON COLUMN core.listing_incentive.rate_pct IS 'Rate of a permanent buydown or an advertised rate, in percent.';
COMMENT ON COLUMN core.listing_incentive.credit_usd IS 'Seller credit or concession in USD.';
COMMENT ON COLUMN core.listing_incentive.conditions IS 'Conditions, for example a preferred lender or a closing date.';
COMMENT ON COLUMN core.listing_incentive.lender IS 'Preferred lender of the incentive. Empty: none given.';
COMMENT ON COLUMN core.listing_incentive.expires_on IS 'Last day of the incentive. Null: not given.';
COMMENT ON COLUMN core.listing_incentive.source IS 'Where it was found: description, photo or research (a web page).';
COMMENT ON COLUMN core.listing_incentive.source_ref IS 'Photo seq or the URL of the web source.';
COMMENT ON COLUMN core.listing_incentive.quote IS 'Short quote of the source text, 300 characters or fewer.';
COMMENT ON COLUMN core.listing_incentive.found_by IS 'Finder: air, aif, air:photo_review, cloud or user:<id>.';
COMMENT ON COLUMN core.listing_incentive.found_at IS 'Time when research found or confirmed it last.';
COMMENT ON COLUMN core.listing_incentive.hidden_at IS 'Time when a person hid it. Null: shown.';

GRANT SELECT, INSERT, UPDATE ON core.listing_incentive TO scout_app;
GRANT SELECT, INSERT, UPDATE ON core.listing_incentive TO scout_worker;
GRANT SELECT ON core.listing_incentive TO scout_explorer;
GRANT SELECT ON core.listing_incentive TO scout_readonly;

-- 5. Providers, source and settings ------------------------------------------------------------------------
-- Both providers are free public data (billing mode free). The money guard: the row is not paid, the
-- daily_request_budget refuses more requests, and the job cap mortgage.rates_daily_cap is lower still.
-- Check of 2026-11-18 through scout.egress: the CFPB rate checker answered 301 to the path with a slash, and
-- that path answered 404 (HTML). The CFPB API looks retired. The job then uses the PMMS fallback.
-- The Freddie Mac CSV answered 200 (text/csv, columns date, pmms30, pmms30p, pmms15, pmms15p, ...).
INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES
  ('cfpb-rates', 'CFPB Explore interest rates (rate checker, Utah)', false, 'open_data',
   ARRAY['www.consumerfinance.gov'], ARRAY['/oah-api/rates/rate-checker'], 5000, 24),
  ('freddie-pmms', 'Freddie Mac PMMS weekly rates (PMMS_history.csv at freddiemac.com)', false, 'open_data',
   ARRAY['www.freddiemac.com'], ARRAY['/pmms/docs/PMMS_history.csv'], 5000, 4)
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES ('mortgage-rates', 'Market mortgage rate estimates (CFPB rate checker, Freddie Mac PMMS)', 'api',
        'cfpb-rates', 'US government public data. PMMS: Freddie Mac, attribution required.',
        'CFPB Explore interest rates; Freddie Mac Primary Mortgage Market Survey',
        'https://www.consumerfinance.gov/owning-a-home/explore-rates/', 50)
ON CONFLICT (slug) DO NOTHING;

INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('mortgage.rates_interval_hours', '24'::jsonb, 'migration:1370'),
  ('mortgage.rates_daily_cap', '6'::jsonb, 'migration:1370'),
  ('mortgage.conforming_limit', '832750'::jsonb, 'migration:1370')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting
 WHERE key IN ('mortgage.rates_interval_hours', 'mortgage.rates_daily_cap', 'mortgage.conforming_limit');
DROP TABLE core.listing_incentive;
DROP TABLE core.mortgage_rate;
DROP TABLE core.mortgage_terms;
DROP TABLE core.mortgage_offer;
DROP TABLE core.mortgage_profile;
DELETE FROM core.source s
 WHERE s.slug = 'mortgage-rates' AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('cfpb-rates', 'freddie-pmms')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;
