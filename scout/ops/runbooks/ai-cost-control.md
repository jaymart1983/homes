# Runbook: AI cost control (CH-5)

This runbook is for the owner. It gives the caps of the Scout AI features and the settings that control them.
Sources: `docs/rebuild/PLAN.md` section 8.1 and `docs/rebuild/design/subsystem-shared-chat.md` sections 4.1 and 8.

## 1. Caps

Each cap counts the list cost in `ops.ai_usage` from the start of the billing cycle (America/Denver).

| Cap | Features | USD each cycle | USD while route B is active |
|---|---|---|---|
| Chat | `chat`, `chat_summary` | 50 | 20 |
| Parser | `parser`, `parser_summary` | 10 | 6 |
| Journal (reserved) | `journal` | 5 | 4 |

- Each cap counts only its own features. A used parser cap or chat cap does not stop the journal.
- Chat, below 80 percent of the cap: replies use Sonnet 5.5.
- Chat, from 80 percent of the cap: replies use Haiku 5.5 (budget mode).
- Chat, at 100 percent of the cap: Scout sends no chat request. The thread shows "AI paused until <date>".
- Chat: 150 AI replies or fewer each day for both persons together.
- Haiku: Scout sends no Haiku request with a prompt above 100,000 tokens. The count includes cache reads and cache writes.
  Scout removes the oldest messages first. If that is not possible, Scout refuses the request.

## 2. Settings

The admin reads and changes the settings with the API of the app at `https://app.scoutguide.net`.
The web page Settings > AI cost is not built yet. Until then, use the SQL of section 4.

| Route | Use |
|---|---|
| `GET /api/settings/ai` | Shows the caps, the spend, the chat mode and the settings. Each person can read it. |
| `PATCH /api/settings/ai` | Changes the settings. Admin only. |

| Field of the PATCH body | Setting key | Meaning |
|---|---|---|
| `billing_cycle_day` (1 to 28) | `ai.billing_cycle_day` | Day of the month when the API credit of the Claude plan refreshes. |
| `route_b_active` | `ai.route_b_active` | `true` while route B of the agents is active. The lower caps then apply. |
| `purchased_credit_active` | `ai.purchased_credit_active` | `true` while the Console organization holds purchased credit. |
| `route_b_paused` | `agents.route_b_paused` | `true` while route B of the agents must not run. |

A bad value of a true or false setting counts as `true`.

## 3. Owner actions

1. Find the day of the month when your API credit refreshes (claude.ai > Settings > Billing).
2. Set `billing_cycle_day` to that day. Use 28 if the day is 29, 30 or 31.
3. Set `route_b_active` to `true` on the day that you start route B. Set it to `false` when route B stops.
4. Keep purchased credit at 0 and auto-reload off (owner action 0.5).
5. If you approve the Haiku fallback and buy credit:
   1. Set `purchased_credit_active` to `true` before the purchase.
      The chat then uses Haiku 5.5 only. Scout also sets `route_b_paused` to `true`.
   2. When the purchased balance is 0 again, set `purchased_credit_active` to `false`.
   3. Then set `route_b_paused` to `false` in a separate change. This step is your approval to start route B again.

## 4. SQL for the settings (role `scout_owner` or the superuser)

```sql
-- Read the settings.
SELECT key, value, updated_at, updated_by FROM ops.setting
 WHERE key IN ('ai.billing_cycle_day', 'ai.route_b_active', 'ai.purchased_credit_active', 'agents.route_b_paused');

-- Set the cycle day to 12.
UPDATE ops.setting SET value = '12'::jsonb, updated_by = 'owner', updated_at = now()
 WHERE key = 'ai.billing_cycle_day';

-- Purchased credit on. Set both rows.
UPDATE ops.setting SET value = 'true'::jsonb, updated_by = 'owner', updated_at = now()
 WHERE key IN ('ai.purchased_credit_active', 'agents.route_b_paused');

-- Spend of the current month for each feature.
SELECT feature, model, count(*) AS attempts, sum(cost_usd) AS usd
  FROM ops.ai_usage WHERE created_at >= date_trunc('month', now()) GROUP BY 1, 2 ORDER BY 1, 2;
```

## 5. Checks that the owner runs after the deploy

1. Open `https://app.scoutguide.net/api/settings/ai` in a browser with a session. The answer shows three caps.
2. Confirm that `cycle.day` is the day of step 3.2.
3. After the first chat reply, confirm that `caps[0].spent_usd` is above 0.
