-- migrate:up
-- "Get rates" on the mortgage page (owner, 2026-11-18). scout.core.mortgage_quotes has the sources.
--
-- 1. Provider rows (off after install, class open_data, one host and one exact path each):
--    macu-rates, pennymac-rates, afcu-rates (lender pages) and fred-api (Optimal Blue through the FRED API,
--    needs SCOUT_FRED_API_KEY). The money guard: free providers, a small daily_request_budget, a gap of 5 s,
--    and the cache of mortgage.quotes_cache_hours (one fetch of each source in 6 hours).
-- 2. core.mortgage_quote: the rows of the last fetch of each source. core.mortgage_quote_source: the state of
--    the last fetch of each source. Both hold public rates only. The app reads them, the worker writes them.
SET LOCAL ROLE scout_owner;

INSERT INTO jobs.provider (key, name, enabled, egress_class, hosts, path_prefixes, min_gap_ms,
                           daily_request_budget)
VALUES
  ('macu-rates', 'Mountain America CU public mortgage rates', false, 'open_data',
   ARRAY['www.macu.com'], ARRAY['/rates/home'], 5000, 12),
  ('pennymac-rates', 'Pennymac public advertised rates', false, 'open_data',
   ARRAY['www.pennymac.com'], ARRAY['/conventional-home-loans'], 5000, 12),
  ('afcu-rates', 'America First CU public loan rates', false, 'open_data',
   ARRAY['www.americafirst.com'], ARRAY['/rates/loan-rates.html'], 5000, 12),
  ('fred-api', 'FRED API (Optimal Blue mortgage indices), needs a free key', false, 'open_data',
   ARRAY['api.stlouisfed.org'], ARRAY['/fred/series/observations'], 2000, 40)
ON CONFLICT (key) DO NOTHING;

INSERT INTO ops.setting (key, value, updated_by) VALUES
  ('mortgage.quotes_cache_hours', '6'::jsonb, 'migration:1372')
ON CONFLICT (key) DO NOTHING;

CREATE TABLE core.mortgage_quote (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source       text NOT NULL CHECK (source IN ('macu', 'pennymac', 'afcu', 'fred', 'pmms')),
  product      text NOT NULL CHECK (length(product) BETWEEN 1 AND 120),
  loan_type    text NOT NULL CHECK (loan_type IN ('conventional', 'fha', 'va', 'jumbo')),
  term_years   smallint CHECK (term_years BETWEEN 5 AND 40),
  rate_pct     numeric(6,3) NOT NULL CHECK (rate_pct > 0 AND rate_pct < 20),
  apr_pct      numeric(6,3) CHECK (apr_pct > 0 AND apr_pct < 30),
  points       numeric(5,3) CHECK (points >= 0 AND points <= 10),
  as_of        date,
  url          text NOT NULL DEFAULT '' CHECK (length(url) <= 300),
  assumptions  text NOT NULL DEFAULT '' CHECK (length(assumptions) <= 200),
  fetched_at   timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.mortgage_quote OWNER TO scout_owner;
CREATE INDEX mortgage_quote_source_idx ON core.mortgage_quote (source);
COMMENT ON TABLE core.mortgage_quote IS 'Public mortgage rates of the last fetch of each source (lender advertised rates and indices). Not loan offers.';
COMMENT ON COLUMN core.mortgage_quote.id IS 'Row id.';
COMMENT ON COLUMN core.mortgage_quote.source IS 'Source key of scout.core.mortgage_quotes.SOURCES.';
COMMENT ON COLUMN core.mortgage_quote.product IS 'Product name of the source, for example "30-year fixed mortgage".';
COMMENT ON COLUMN core.mortgage_quote.loan_type IS 'conventional, fha, va or jumbo.';
COMMENT ON COLUMN core.mortgage_quote.term_years IS 'Term in years. Null: not given.';
COMMENT ON COLUMN core.mortgage_quote.rate_pct IS 'Rate in percent.';
COMMENT ON COLUMN core.mortgage_quote.apr_pct IS 'APR in percent. Null: not given.';
COMMENT ON COLUMN core.mortgage_quote.points IS 'Discount points. Null: not given.';
COMMENT ON COLUMN core.mortgage_quote.as_of IS 'Date of the rate at the source, else the fetch date.';
COMMENT ON COLUMN core.mortgage_quote.url IS 'Public page of the source.';
COMMENT ON COLUMN core.mortgage_quote.assumptions IS 'Assumptions of the source, for example "Credit 740, 75 % LTV".';
COMMENT ON COLUMN core.mortgage_quote.fetched_at IS 'Time of the fetch.';

CREATE TABLE core.mortgage_quote_source (
  source      text PRIMARY KEY CHECK (source IN ('macu', 'pennymac', 'afcu', 'fred', 'pmms')),
  outcome     text NOT NULL CHECK (outcome IN ('ok', 'off', 'needs_key', 'error')),
  note        text NOT NULL DEFAULT '' CHECK (length(note) <= 300),
  fetched_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE core.mortgage_quote_source OWNER TO scout_owner;
COMMENT ON TABLE core.mortgage_quote_source IS 'State of the last fetch of each public rate source.';
COMMENT ON COLUMN core.mortgage_quote_source.source IS 'Source key.';
COMMENT ON COLUMN core.mortgage_quote_source.outcome IS 'ok, off (provider off), needs_key (FRED API key missing) or error.';
COMMENT ON COLUMN core.mortgage_quote_source.note IS 'Short reason of the outcome. No URL and no body.';
COMMENT ON COLUMN core.mortgage_quote_source.fetched_at IS 'Time of the last try.';

GRANT SELECT ON core.mortgage_quote, core.mortgage_quote_source TO scout_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON core.mortgage_quote, core.mortgage_quote_source TO scout_worker;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE core.mortgage_quote_source;
DROP TABLE core.mortgage_quote;
DELETE FROM ops.setting WHERE key = 'mortgage.quotes_cache_hours';
DELETE FROM jobs.provider p
 WHERE p.key IN ('macu-rates', 'pennymac-rates', 'afcu-rates', 'fred-api')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key);
RESET ROLE;
