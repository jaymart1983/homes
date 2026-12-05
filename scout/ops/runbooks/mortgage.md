# Mortgage profile and market rate estimate

Owner request of 2026-11-18. Migration `1370_mortgage.sql`. Code: `scout/scout/core/mortgage*.py`,
`scout/scout/api/mortgage.py`, `scout/scout/jobs/mortgage_rates.py`, `scout/web/src/lib/mortgage/`.

## Privacy

- `core.mortgage_profile` and `core.mortgage_offer` hold income, credit scores, debts and cash.
  Only `scout_app` has a grant. They are not in `readonly-tables.txt`. No AI tool and no prompt reads them.
- At each save the app writes `core.mortgage_terms`: the payment inputs only (down payment, loan type, term,
  points, PMI, tax and insurance defaults, offer rates and the 20-point credit band of the rate query).
  `scout_worker` reads it for the rate job and for the AI tools `estimate_payment` and `get_listing`.
- The AI gets `scout.core.mortgage.ai_view()` only: payments, rates, cash to close. No ratio, no income.
- The database backup role reads each table (pg_read_all_data). The backup thus holds the profile.

## Deploy steps (lead)

1. Apply the migrations (dbmate). 1370 adds the tables, the providers and three settings.
2. Enable the PMMS provider. It is the working source today:
   `UPDATE jobs.provider SET enabled = true WHERE key = 'freddie-pmms';`
3. Optional: enable `cfpb-rates`. On 2026-11-18 the CFPB rate checker answered 301 and then 404.
   The job tries it first and falls back to PMMS after one failed request each day. Keep it off until
   the CFPB endpoint answers again.
4. The worker tick queues the first run within a minute. Check `core.mortgage_rate` for rows.
5. Restart the worker after the deploy, so that it loads `scout.jobs.mortgage_rates`.

## Settings (`ops.setting`)

| Key | Default | Rule |
|---|---|---|
| `mortgage.rates_interval_hours` | 24 | Hours between two runs (6 to 168). |
| `mortgage.rates_daily_cap` | 6 | Requests in 24 hours over both providers (0 to 24). |
| `mortgage.conforming_limit` | 832750 | Conforming loan limit in USD. A conventional loan above it uses the jumbo rate. |

### New conforming loan limit each year

FHFA announces the baseline conforming loan limit of the next year in late November (one unit).
The listing panel shows `Jumbo` or `Conforming`, the limit with its year, and a jumbo vs conforming table.
The owner keeps the 2026 limit (832,750) until FHFA announces the 2027 limit.

1. Add the new year to `FHFA_BASELINE` in `scout/scout/core/mortgage.py`, for example `2027: <limit>`.
   Then set `CONFORMING_LIMIT = FHFA_BASELINE[2027]`. The web then shows `Limit $<limit> (2027)`.
   A limit that is not in `FHFA_BASELINE` shows `(custom)`.
2. Update the setting (it wins over the code value):

   ```sql
   UPDATE ops.setting SET value = '<limit>'::jsonb, updated_by = 'owner', updated_at = now()
    WHERE key = 'mortgage.conforming_limit';
   ```

3. The app reads the setting at each estimate. No restart is necessary. Accepted range: 300,000 to 3,000,000.

The provider rows also have `daily_request_budget` (cfpb-rates 24, freddie-pmms 4) and a gap of 5 s.
Both providers are free (billing mode free).

## Get rates (migration 1372)

The mortgage page button "Get rates" queues the worker task `scout:mortgage_rates.quotes` (queue interactive).
Each source is fetched at most once in `mortgage.quotes_cache_hours` (6). Sources: `scout/scout/core/mortgage_quotes.py`.

1. Enable the providers (off after install):
   `UPDATE jobs.provider SET enabled = true WHERE key IN ('macu-rates', 'pennymac-rates', 'afcu-rates', 'freddie-pmms');`
2. Optional, Optimal Blue indices: register a free FRED API key, put it in the worker env as
   `SCOUT_FRED_API_KEY` (or a file in `SCOUT_FRED_API_KEY_FILE`), restart the worker, then enable `fred-api`.
3. Dropped sources: Mortgage News Daily (terms forbid systematic retrieval), UCCU (403 to the client),
   the keyless FRED CSV (FRED terms send automated use to the keyed API), CFPB (404).

Market rate order for each listing: the pinned row, else the median of the matched rows (same term and loan type,
one row per source), else the rate cache (CFPB, else PMMS adjusted for our credit band, LTV and loan type).
