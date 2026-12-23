-- migrate:up
-- The profile field down_cash is the cash to close, all in (owner, 2026-11-18). The stored values stay as they are.
-- The down payment of each listing is this cash minus the closing costs, the prepaids, the points, plus the
-- credits (scout.core.mortgage.cash_plan). This file changes only the column comment.
SET LOCAL ROLE scout_owner;
COMMENT ON COLUMN core.mortgage_profile.down_cash IS 'Cash to close in USD, all in: down payment, closing costs, prepaids and escrow, points. Null: not given.';
RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
COMMENT ON COLUMN core.mortgage_profile.down_cash IS 'Cash available for the down payment in USD. Null: not given.';
RESET ROLE;
