# Insurance quotes and calibration (work package PC-8)

Source: `docs/rebuild/design/subsystem-property-context.md` sections 6.4 and 6.5.

The app does not get a quote. You ask an agent. The app stores only the result. No step sends a request.

## 1. Get the quotes (owner)

1. Select 3 listings in each area: one older house, one newer house and one house in a hazard zone.
   The areas are Salt Lake County, Lehi (Utah County) and Ada County.
2. Ask one independent agent in each area for an HO-3 quote on each house.
3. Ask for a liability limit of 300,000 USD and a deductible of 1,000 USD.
4. Record the dwelling limit that the agent used.
5. In Utah, also ask for a flood quote and an earthquake quote on the same houses.
6. Ask for several carriers.

## 2. Enter a quote

1. Open the app. Go to Admin, Data, then Quotes (`/admin/data/quotes`).
2. Select "Add quote".
3. Enter the listing ID. The ID is the number in the listing link `/l/<ID>`. The page shows the address.
4. Enter the line, the carrier, the date, the dwelling limit, the deductible, the liability limit and the premium.
5. Do not enter personal data in the note.
6. Select "Save".

The link `/admin/data/quotes?listing=<ID>` opens the form for one listing.

## 3. Read the calibration

- The table "Calibration" shows one row for each area.
- An area needs 3 HO-3 quotes that count. "Use" in the quote table shows if a quote counts.
- "Factor" is `k_area`: the median of `(premium / dwelling limit) / (model middle value / model coverage)`.
- "Primary value" is the result of the check of section 6.5. Hold the pointer on the cell to see the rule and the errors.
- The daily job `insurance.estimate` applies a new factor to the stored estimates.
  To apply it immediately, run this command in the worker container: `python -m scout.records.insurance`.

| Rule | Condition | Result |
|---|---|---|
| 1 | Both median errors (model and Redfin) are more than 35 %. | Quotes only, "low confidence". |
| 2 | The Redfin error is lower than the model error for most quotes. | Redfin is the primary value. The model range is the second value. |
| 3 | The median model error is 35 % or less. | The model is the primary value. |
| 4 | Else. | The model range, "low confidence". |

## 4. Correct or remove a quote

- To remove a quote from the calibration, select "Hide" in its row. "Show" puts it back.
- To change a value, open Data, Explorer, table `core.insurance_quote`, and edit the row.
  Then select "Recalculate" on the Quotes page. The mark "Stale" shows until you do this.
- Data, Recent changes can undo an entry. Then select "Recalculate".

## 5. Stored values

| Place | Content |
|---|---|
| `core.insurance_quote` | The quotes. |
| `ops.setting`, key `insurance.k_area` | The factor of each calibrated county, for example `{"49035": 1.0372}`. |
| `ops.setting`, key `insurance.calibration` | The status, the rule and the errors of each area. |

## 6. Problems

| Sign | Cause | Action |
|---|---|---|
| "Use" shows "No model value". | The listing has no square feet and no price, or it is a lot. | Use a different listing. |
| "Use" shows "No area". | The listing is not in one of the three areas. | Use a different listing. |
| "Primary value" shows "Factor out of range". | The factor is outside 0.1 to 10. | Examine the premium and the dwelling limit of each quote. |
| The page shows "Saved. Calculation failed." | The quote is stored. `ref.insurance_param` has no row. | Do not save again. Load the seed (next row). Then select "Recalculate". |
| A save shows status 409 with a quote ID. | A quote with the same listing, carrier, date and line shows. | Hide the old quote, or edit it (section 4). |
| "Show" gives status 409. | A newer quote with the same listing, carrier, date and line shows. | Hide the newer quote first. |
| The page shows status 503. | `ref.insurance_param` has no row. | Load the seed `scout/db/seeds/property_context.sql` (runbook `insurance-estimate.md`). |

## 7. Repeat

Repeat the quotes each year, or when NAIC publishes a new report.
