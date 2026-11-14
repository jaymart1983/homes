# Home insurance cost for one listing: APIs and estimate methods

Research date: 2026-11-14. Areas: Salt Lake County plus Lehi (Utah), and the Boise area (Ada County, Idaho).

This report uses the facts in `realtyapi-test.md`, `slc.md` and `boise-compare.md`. It does not repeat them.

## 1. Direct answer to the owner

- **No API gives a real home insurance quote to a private person.** Each quote API that I found is for licensed agents, lenders or contracted partners. A real quote also needs the credit-based insurance score and the claims history of the buyer. An app cannot get these from a listing.
- **The best number that the app can show is a calibrated estimate.** It costs 0 USD. It uses free public data:
  1. The NAIC average premium for each state and coverage band (data year 2023, published July 2026).
  2. The Utah Insurance Department carrier table for Taylorsville 84123 (2025).
  3. FEMA NFIP policy records for flood cost by county and flood zone (OpenFEMA, free API).
  4. The hazard layers that `slc.md` already lists.
- **Recommendation:** build the estimate model in section 9. Calibrate it with two or three real quotes from an independent agent in each area (section 10).
- **Fallback:** show the Redfin estimate that RealtyAPI already returns (`homeInsuranceYearlyEstimate`, no extra request). Add the RealtyAPI `floodInfo` flood price range (1 credit) for listings in a FEMA A zone.
- **Cost:** 0 USD for the model. The fallback uses RealtyAPI credits inside the 49 USD plan.

## 2. Question 1 and 2: quote APIs, access and cost

| Candidate | What it offers | Who can get access | Cost | Fit |
|---|---|---|---|---|
| Lemonade API | Embedded quote, bind and payment for renters, homeowners and condo | Developers that integrate Lemonade into a product. The post names only renters states: CA, NY, TX, IL, NJ, RI. Homeowners states: "our active markets". | Not published | Not viable. Not shown for UT or ID. Source: https://www.lemonade.com/blog/introducing-lemonade-insurance-api/ |
| Branch | "Quote to Bind" GraphQL API for home and auto | Partners. Third-party listing only. | Not published | Not viable for a private person. Source: https://apis.io/providers/branch/ |
| Matic | Embedded insurance marketplace for lenders, real estate and builders. "Turnkey API integration". | Partners after "Book a demo". No public API documents. No self-serve signup. | Not published | Not viable. Source: https://matic.com/partners |
| Hippo | No public developer portal (third-party review) | Sales contact | Not published | Not viable. Source: https://supergood.ai/api-report-card/hippo |
| Steadily | Rater Quotes API and Partner API, mainly landlord policies | Appointed independent agencies and partners | Not published | Not viable (landlord product). Source: https://www.steadily.com/api |
| Canopy Connect | Reads the existing policy of a consumer from 400+ carriers, with consumer consent | Insurance agencies. API sandbox is free. Production is on request. | Agency plans from 100 USD each month (third-party price list). API production: custom price. | Not useful. It reads existing policies. It does not quote a new house. Sources: https://www.usecanopy.com/api/api-plans , https://pricingsaas.com/companies/usecanopy |
| Verisk 360Value | Replacement cost estimate. Web service integration with XML results. | Insurers and policy systems | Not published | Not viable. Source: https://www.verisk.com/siteassets/media/underwriting-v/resources/360value-integration-options.pdf |
| Cotality (CoreLogic) | Replacement cost data and property data platform | Enterprise contracts. "Contact Sales". | Not published | Not viable. Source: https://insuranceaitools.pages.dev/tools/corelogic-cotality/ (secondary) |
| First Street (now under MSCI terms) | Climate Risk API, Enterprise API, Raster Map API | Request form on the pricing page. Access is subject to the MSCI Terms of Use. | Not published. No free tier found. | Not viable directly. Use the RealtyAPI endpoints instead. Source: https://docs.firststreet.org/api |
| Insurify, Policygenius, The Zebra, Kin, Openly, Young Alfred, Covered, Sure, Boost, Fenris | — | I did not find a public quote API for a private person in this run. | — | Not found |

Findings:

- Each real quote API needs a partner contract. Most also need an agency license or a carrier appointment, because the partner sells insurance.
- I did not find a self-serve API with a price for a private person.
- Comparison sites give quotes only through their own web forms. Those forms collect personal data. The app must not automate them.

## 3. Question 3: inputs of a real quote

| Input | Effect on the premium | Can the app know it from a listing? |
|---|---|---|
| Dwelling coverage (replacement cost) | Main base of the premium. NAIC average premium rises with each coverage band. | Partly. Square feet, year built and stories are in the listing. The cost for each square foot is an estimate. |
| Construction type (frame or brick) | Utah 2025 table: frame costs about 2 % to 10 % more than brick at most carriers (Taylorsville 84123). | Sometimes. The listing description or MLS fields may name it. |
| Roof age and roof material | Large effect. Many carriers pay old roofs at actual cash value. | Rarely. Only when the description names a new roof. |
| Year built, plumbing, wiring, heating | Older homes cost more. | Year built: yes. Systems: rarely. |
| Fire protection class, distance to a hydrant | Idaho DOI names these. | Partly. Fire station distance is possible from OpenStreetMap. |
| Wildfire boundary (Utah) | HB 48 adds a fee inside the high risk boundary from 2026-01-01. Insurers must use the boundary. | Yes. `slc.md` section 10.3 lists the layer. |
| Claims history of the buyer and of the house (CLUE) | Higher premium after claims | No. |
| Credit-based insurance score | MoneyGeek says the Boise cost more than doubles for poor credit (secondary source). | No. |
| Coverage limits (liability, other structures, contents) and deductible | Direct effect | No. The app must assume a standard set. |
| Pool, trampoline, dog | Liability surcharge | Pool: yes (Redfin `hasPrivatePool`). Others: no. |

Conclusion: the app knows about half of the property inputs. It knows none of the personal inputs. The estimate must show a range.

## 4. Question 4: Redfin, Zillow and Realtor.com estimates

| Site | Stated source and method | What I found |
|---|---|---|
| Redfin | Not stated. The detail response shows the inputs `countyName`, `yearBuilt` and `hasPrivatePool`. | Test listing: 1,039 USD each year, 430,000 USD price, built 1952, Salt Lake County. The field `homeInsuranceRate` = 0.31. 1,039 / 430,000 = 0.24 %. The two values do not agree. I did not find the meaning of 0.31. Redfin's blog explains insurance pricing in general only. Source: https://www.redfin.com/blog/how-home-insurance-is-calculated/ (not opened, network rule) |
| Zillow | Not found. The calculator shows an insurance line. I found no Zillow text that names the source. | I did not open zillow.com (network rule). Third-party pages only guess. |
| Realtor.com | Not found. Realtor.com names CoreLogic, Collateral Analytics and Quantarium for home value estimates, not for insurance. | Source: https://prnewswire.com/news-releases/buying-selling-or-just-curious----realtorcom-helps-you-determine-what-a-home-is-worth-301022111.html |

Accuracy: I did not find an independent study that measures the accuracy of these estimates.

Comparison (my calculation): the Redfin value of 1,039 USD is near the NAIC 2023 Utah HO-3 average of 984 USD for the 400,000 to 449,999 USD coverage band. This match suggests a county or state average method. It is not proof.

## 5. Question 5: public premium data for Utah and Idaho

### 5.1 NAIC homeowners report (state level)

- Report: "Dwelling Fire, Homeowners Owner-Occupied, and Homeowners Tenant and Condominium/Cooperative Unit Owner's Insurance Report: Data for 2023". Published July 2026.
- URL: https://content.naic.org/sites/default/files/publication-hmr-zu-homeowners-report.pdf
- Level: state. No county or ZIP data.
- Method (NAIC): average premium = premium divided by exposure, for each policy form and coverage band.
- NAIC warns: do not use the data to rank states.

HO-3 average premium, 2023, by dwelling coverage band (Table 4):

| Coverage band (USD) | Utah | Idaho | Countrywide (all bands) |
|---|---|---|---|
| 250,000 to 274,999 | 853 | 885 | |
| 300,000 to 324,999 | 889 | 933 | |
| 350,000 to 399,999 | 948 | 1,028 | |
| 400,000 to 449,999 | 984 | 1,090 | |
| 450,000 to 499,999 | 1,055 | 1,185 | |
| 500,000 to 599,999 | 1,140 | 1,297 | |
| 600,000 to 699,999 | 1,282 | 1,460 | |
| 700,000 to 999,999 | 1,937 | 2,109 | |
| 1,000,000 and over | 2,594 | 3,074 | |
| All HO-3 policies | 1,107 | 1,135 | 1,737 |

### 5.2 Utah Insurance Department carrier table (one ZIP in the target area)

- Page: "2025 Comparison Tables", https://insurance.utah.gov/?p=20400 . Required by Utah Code 31A-2-208.5.
- ZIP codes: Ogden 84403, Taylorsville 84123, Fillmore 84631, Hurricane 84737. Taylorsville is in Salt Lake County.
- Scenario: HO-3, dwelling 450,000 USD, 10 years old, fire protection class 1 to 6, liability 300,000 USD, deductible 1,000 USD, no discounts.
- Taylorsville 84123, 15 carriers with an HO-3 price (my calculation):

| Measure | Brick | Frame |
|---|---|---|
| Lowest | 606 (Farmers Insurance Exchange) | 635 |
| 25th percentile | 939 | 956 |
| Median | 1,382 | 1,488 |
| 75th percentile | 3,057 | 2,652 |
| Highest | 4,924 (Auto Owners) | 5,057 |

- The spread is about eight times between the lowest and highest carrier. Shopping has a larger effect than most house facts.
- USAA prices are in the table. USAA has membership rules.

### 5.3 Idaho

- The Idaho DOI says it does not approve homeowners rates. It can disapprove them. Source: https://doi.idaho.gov/consumers/home-insurance/
- I did not find an Idaho comparison table by company or by county.
- Rate filings: https://doi.idaho.gov/industry/rates-and-forms/property-and-casualty/ . I did not read filings in this run.
- Third-party Boise averages differ from 857 to 2,251 USD each year. The sources use different scenarios. Examples: https://www.agilerates.com/home-insurance/home-insurance-in-idaho , https://lendingtree.com/home-insurance/homeowners-insurance-idaho , https://moneygeek.com/insurance/homeowners/best-cheap-homeowners-insurance-boise-id . Do not use them in the model.

### 5.4 Public rate filings

- Rate filings are public in both states through SERFF Filing Access. They give base rates and factor tables for each carrier. They are long PDF documents. I did not read one in this run. Use them only if the calibration in section 10 fails.

## 6. Question 6: hazard data with a free API

`slc.md` section 10 already has these Utah layers: faults, fault rupture zones, liquefaction (SGID), FEMA flood zones (NFHL layer 28) and the high risk wildfire boundary. `boise-compare.md` has the FEMA National Risk Index, USGS faults and Wildfire Risk to Communities for both states.

New in this run: **OpenFEMA NFIP policies (version 3)**.

- Endpoint: `https://www.fema.gov/api/open/v3/NfipPolicies`. Free. No key.
- 74,739,461 records. Last refresh 2026-10-14 (OpenFEMA metadata).
- Fields include `censusGeoid`, `reportedZipCode`, `ratedFloodZone`, `occupancyType`, `primaryResidenceIndicator`, `totalBuildingInsuranceCoverage`, `policyCost`, `totalInsurancePremiumOfThePolicy` and `fullRiskPremium`.
- Filter by county with `startswith(censusGeoid,'49035')`. The field `countyCode` does not exist in version 3.

Effect of each hazard on the premium of a standard HO-3 policy:

| Hazard | Free source | Effect on HO-3 | Effect on a separate policy |
|---|---|---|---|
| Flood zone | FEMA NFHL | None. HO-3 excludes flood. | Flood policy. A lender requires it in zone A. |
| Wildfire boundary (Utah) | FFSL layer | Higher premium or fewer carriers. HB 48 fee. | — |
| Wildfire (Idaho) | Wildfire Risk to Communities | Higher premium near the wildland edge (estimate) | — |
| Fault rupture zone, liquefaction | UGS, SGID | None. HO-3 excludes earthquake. | Earthquake policy price. |
| Hail and wind | FEMA National Risk Index tract table. NOAA SPC storm reports (not opened in this run). | Part of the county base rate. | — |

## 7. Question 7: risk score APIs

- First Street: no published price and no free tier found. Access goes through a request form under MSCI terms. Source: https://docs.firststreet.org/api
- RealtyAPI already resells First Street data for 1 credit each call (`realtyapi-test.md` section 12):
  - `floodInfo` returns the First Street Flood Factor, the FEMA zone, chance and depth values, and `lowInsurancePrice` and `highInsurancePrice` (507 and 1,088 for the test listing, probably USD each year).
  - `climateRisk` returns scores for flood, fire, heat and wind for a ZIP code or a city, not for one house.
- Conclusion: use RealtyAPI for the First Street values. Do not buy a separate risk score API.

## 8. Question 8: flood and earthquake cost

### 8.1 Flood (NFIP)

I queried OpenFEMA on 2026-11-14 (3 data requests). Filter: policies with an effective date from 2025-10-01 to 2026-09-30, single-family (`occupancyType` 1 or 11), primary residence. Value: `policyCost` in USD each year (premium plus fees).

| County | Flood zone group | Policies | 25th percentile | Median | 75th percentile | Median building coverage |
|---|---|---|---|---|---|---|
| Salt Lake (49035) | A zones | 211 | 540 | 723 | 957 | 250,000 |
| Salt Lake (49035) | X, B, C | 378 | 397 | 486 | 687 | 250,000 |
| Ada (16001) | A zones | 695 | 762 | 1,082 | 1,324 | 250,000 |
| Ada (16001) | X, B, C | 498 | 774 | 1,083 | 1,270 | 250,000 |

- These are real policies. They are not quotes for a new buyer.
- Under Risk Rating 2.0 the zone has less effect. The Ada values for zone A and zone X are almost the same.
- For one address, use RealtyAPI `floodInfo` (First Street low and high values). Use the table above as the default when the app did not call `floodInfo`.
- FEMA states the per-address price only through an agent quote. I did not find a free per-address NFIP quote API.

### 8.2 Earthquake

- The Utah Insurance Department says that homeowners policies do not cover earthquake. It says deductibles are usually 5 % to 20 % of the dwelling limit. Source: https://insurance.utah.gov/consumers/disaster-preparedness/ (from the search summary. I did not open the page.)
- I did not find a primary source for an earthquake premium in Salt Lake County or Ada County.
- Agency pages give 350 to 1,400 USD each year for Utah. These are secondary sources that I did not verify. Example: https://www.1800insurance.com/guides/utah-earthquake-insurance
- California's CEA has a public premium calculator. It covers only California. It does not apply.
- Recommendation: show earthquake as a separate line "quote required". Show the liquefaction class and the fault rupture flag next to it. Fill the value only after a calibration quote.

## 9. Question 9: the estimate model

All values are estimates. The UI must label them as estimates.

### 9.1 Step 1: dwelling coverage (replacement cost)

```
C = sqft * CPSF * k_region
```

| Term | Value | Source |
|---|---|---|
| `sqft` | Listing square feet (above-grade plus finished basement) | Listing |
| `CPSF` | 176 USD for wood frame (Type VB), 2026 ICC Building Valuation Data, R-3 one- and two-family | ICC table, copy published by a city: https://www.hermiston.gov/sites/default/files/fileattachments/community_development/page/2531/valuationdatatable2026.pdf . ICC says the table is for permit fees, not for construction estimates. |
| `k_region` | 1.0 at the start | Estimate. The calibration in section 10 replaces it. |

- Fallback when `sqft` is missing: `C = 0.75 * price`. This value is an estimate. It removes land value in a rough way.
- Unfinished basement: ICC gives 31.50 USD for each square foot. Use it if the listing gives the unfinished area.

### 9.2 Step 2: base premium

`N(C, state)` = NAIC 2023 HO-3 average for the coverage band of `C` (section 5.1). Interpolate between bands.

`T` = trend from 2023 to the current year. Start with 1.15. This value is an estimate. The calibration replaces it.

Utah (Salt Lake County and Lehi):

```
low  = 2.09 * C / 1000        # Taylorsville 2025, 25th percentile brick (939 / 450)
mid  = N(C, UT) * T
high = 3.07 * C / 1000        # Taylorsville 2025, median brick (1,382 / 450)
```

Idaho (Boise area):

```
low  = N(C, ID) * T * 0.80    # 0.80 is an estimate
mid  = N(C, ID) * T
high = N(C, ID) * T * 1.35    # 1.35 is an estimate
```

Check at C = 450,000 USD in Utah: low 939, mid 1,213, high 1,382.

### 9.3 Step 3: house factors (multiply low, mid and high)

| Factor | Value | Source |
|---|---|---|
| Frame construction (default when unknown) | 1.05 | Taylorsville 2025: frame median 1,488 / brick median 1,382 = 1.08. Many carriers 1.02 to 1.05. |
| Year built before 1960 | 1.10 | Estimate. Calibrate. |
| Year built after 2015 | 0.90 | Estimate. Calibrate. |
| Private pool | 1.05 | Estimate. Redfin uses the pool flag as an input. |
| Inside the Utah high risk wildfire boundary | 1.25, plus the HB 48 fee | Estimate. The fee depends on structure area (FFSL). |
| Idaho: tract wildfire rating "Relatively High" or higher in the National Risk Index | 1.15 | Estimate. |

When the roof age is unknown, widen the band: `high = high * 1.15`. This value is an estimate.

### 9.4 Step 4: separate lines (do not add them to HO-3)

| Line | Value |
|---|---|
| Flood | RealtyAPI `floodInfo` low and high when present. Else the OpenFEMA median and quartiles for the county and zone group (section 8.1). Mark "required by lender" for zone A or V. |
| Earthquake | "Quote required" until a calibration quote exists. Show the liquefaction class and the fault rupture flag. |

### 9.5 Output

```
{ ho3: {low, mid, high}, flood: {low, mid, high, required}, earthquake: {low, mid, high} | null,
  inputs: {C, sqft, cpsf, band, T, factors[]}, method_version, calibrated: true|false }
```

Store the output on each listing. The MCP server can return it. The AI can then explain each factor.

## 10. Question 10: calibration and labels

### 10.1 Calibration

1. Select three listings in each area: one older house, one newer house, one house in a hazard zone (wildfire boundary or flood zone A).
2. Ask one independent agent in each area for an HO-3 quote on each house. Use the same limits: dwelling = model `C`, liability 300,000 USD, deductible 1,000 USD. Ask for earthquake and flood quotes on the same houses.
3. An independent agent quotes several carriers. In Utah, ask for Bear River Mutual, Farmers, Allstate and American Family. They are low in the 2025 table.
4. Enter each quote in a `insurance_quotes` table: listing id, carrier, date, dwelling limit, deductible, premium, line (HO-3, flood, earthquake).
5. Calculate `k_area = median(quote / model_mid)` for each area. Multiply low, mid and high by `k_area`.
6. Repeat the calibration each year, or when the NAIC publishes a new report.

The quotes need the personal data of the couple. The couple must ask for the quotes themselves. The app only stores the results.

### 10.2 UI labels

- Label: "Insurance estimate (not a quote)".
- Show the range: "About 940 to 1,380 USD each year. Middle 1,210 USD."
- Show the status: "Calibrated with 3 quotes, 2026-12" or "Not calibrated".
- Show the sources in a detail panel: NAIC 2023, Utah 2025 table, OpenFEMA, hazard layers.
- Show flood and earthquake as separate lines: "Not included in home insurance".
- Show the Redfin value next to the model as a second opinion: "Redfin estimate: 1,039 USD".

## 11. Comparison of the options for this app

| Option | Accuracy (estimate) | Monthly cost | Effort | Fit |
|---|---|---|---|---|
| A. Calibrated model (section 9 and 10) | Medium after calibration. Explains each factor. | 0 USD | Medium | Strong |
| B. Redfin estimate from RealtyAPI, plus `floodInfo` | Low to medium. Method unknown. No hazard factors except the pool and the year. | 0 USD extra for HO-3 (in the detail response). 1 credit for each `floodInfo` call. | Low | Possible (fallback) |
| C. Partner quote API (Matic, Branch, Lemonade) | High | Not available to a private person | — | Not viable |
| D. Enterprise data (Verisk, Cotality, First Street direct) | High for replacement cost and risk | Not published. Enterprise contract. | High | Not viable |
| E. Canopy Connect | Reads existing policies only | 100 USD each month or more | Medium | Not viable |

## 12. Open questions

- What does the Redfin field `homeInsuranceRate` = 0.31 mean?
- Is there a primary source for earthquake premiums in Utah or Idaho?
- Does the Idaho DOI publish a carrier comparison table? I did not find one.
- The trend factor `T` from 2023 to 2026 has no primary source in this report.
- The OpenFEMA zone X values for Ada County are high. I did not find the reason.

## 13. Sources

- NAIC homeowners report, data for 2023, published July 2026: https://content.naic.org/sites/default/files/publication-hmr-zu-homeowners-report.pdf
- NAIC release for the 2022 report (2025-05-21): https://content.naic.org/article/naic-releases-homeowners-insurance-report-2022
- Utah Insurance Department, 2025 Comparison Tables: https://insurance.utah.gov/?p=20400
- Utah Insurance Department, disaster preparedness: https://insurance.utah.gov/consumers/disaster-preparedness/
- Idaho DOI, home insurance: https://doi.idaho.gov/consumers/home-insurance/
- Idaho DOI, P&C rates and forms: https://doi.idaho.gov/industry/rates-and-forms/property-and-casualty/
- OpenFEMA NFIP policies v3: https://www.fema.gov/api/open/v3/NfipPolicies
- OpenFEMA data set list: https://www.fema.gov/api/open/v1/OpenFemaDataSets
- FFSL wildfire law (from `slc.md`): https://ffsl.utah.gov/wildland-fire/prevention-preparedness/community-preparedness/
- First Street API: https://docs.firststreet.org/api
- Lemonade API: https://www.lemonade.com/blog/introducing-lemonade-insurance-api/
- Matic partners: https://matic.com/partners
- Branch API listing: https://apis.io/providers/branch/
- Hippo API review: https://supergood.ai/api-report-card/hippo
- Steadily API: https://www.steadily.com/api
- Canopy Connect API plans: https://www.usecanopy.com/api/api-plans
- Canopy Connect prices (third party): https://pricingsaas.com/companies/usecanopy
- Verisk 360Value integration: https://www.verisk.com/siteassets/media/underwriting-v/resources/360value-integration-options.pdf
- Cotality (secondary): https://insuranceaitools.pages.dev/tools/corelogic-cotality/
- ICC Building Valuation Data 2026 (city copy): https://www.hermiston.gov/sites/default/files/fileattachments/community_development/page/2531/valuationdatatable2026.pdf
- ICC BVD description: https://www.iccsafe.org/building-safety-journal/bsj-technical/building-valuation-data/
- Realtor.com value estimate providers: https://prnewswire.com/news-releases/buying-selling-or-just-curious----realtorcom-helps-you-determine-what-a-home-is-worth-301022111.html
- Earthquake cost (secondary, not verified): https://www.1800insurance.com/guides/utah-earthquake-insurance
- Boise averages (secondary, not used in the model): https://moneygeek.com/insurance/homeowners/best-cheap-homeowners-insurance-boise-id

## Verification

Verification date: 2026-11-14. The verifier opened each primary source again. The verifier did not use the text of this report as evidence.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | No self-serve quote API for a private person. Matic gives only partner integration after a demo request. | Confirmed (Matic part). The general "no API exists" part is a negative result. It cannot be fully proved. | https://matic.com/partners ("turnkey API integration", "Book a demo". No public API documents.) |
| 2 | First Street API access goes through a request form under MSCI terms. No published price. No free tier found. | Confirmed | https://docs.firststreet.org/api |
| 3 | NAIC data for 2023, published July 2026. HO-3 average: Utah 1,107, Idaho 1,135, countrywide 1,737 USD. Values for each band. | Confirmed. The title page says "Data for 2023" and "July 2026". All band values in section 5.1 agree with Table 4. | https://content.naic.org/sites/default/files/publication-hmr-zu-homeowners-report.pdf |
| 4 | Taylorsville 84123 HO-3 brick: 606 to 4,924 USD. Median 1,382 USD. | Confirmed. 15 carriers have a price. Median brick 1,382, 25th percentile 939, 75th percentile 3,057. Frame median 1,488. Caveat: Bear River Mutual uses a 2,500 USD deductible, not 1,000 USD. | https://insurance.utah.gov/?p=20400 |
| 5 | OpenFEMA NFIP v3 is free with premium, zone and census geoid fields. Medians: SLC zone A 723, zone X 486, Ada about 1,082 USD. | Confirmed. The verifier ran the same filter (2 requests). Results: Salt Lake A 211 policies, quartiles 540 / 723 / 957. Salt Lake X/B/C 378 policies, 397 / 486 / 687. Ada A 695 policies, 762 / 1,082 / 1,324. Ada X/B/C 498 policies, 774 / 1,083 / 1,270. | https://www.fema.gov/api/open/v3/NfipPolicies |
| 6 | Canopy Connect reads existing policies, does not quote. API production has a custom price. Agency plans start near 100 USD each month. | Corrected (small). The first-party price page says: Scratch 100 USD each month with annual billing (1,200 USD each year), or 120 USD each month with monthly billing. API Production and Enterprise: custom price. API Sandbox: free. | https://www.usecanopy.com/pricing , https://www.usecanopy.com/api/api-plans |
| 7 | Idaho DOI does not approve homeowners rates. No carrier comparison table found. | Confirmed. The DOI "does not approve homeowners policy rates" but can disapprove them. No premium comparison table was found. The DOI publishes complaint comparison tables, which are not premium tables. | https://doi.idaho.gov/consumers/home-insurance/ |
| 8 | 2026 ICC BVD: about 176 USD each sq ft for R-3 VB. ICC says the table is for permit fees. | Confirmed. The table is "effective 4/1/2026". R-3 VB = 175.92 USD. Unfinished basement = 31.50 USD. The permit-fee statement is on the ICC description page, not on this city copy. | https://www.hermiston.gov/sites/default/files/fileattachments/community_development/page/2531/valuationdatatable2026.pdf , https://www.iccsafe.org/building-safety-journal/bsj-technical/building-valuation-data/ |

### Calculation check

- 939 / 450 = 2.09 and 1,382 / 450 = 3.07. Correct.
- Mid at C = 450,000 USD: 1,055 * 1.15 = 1,213. Correct.
- Redfin: 1,039 / 430,000 = 0.24 %. Correct.
- Frame / brick median ratio 1,488 / 1,382 = 1.08. The arithmetic is correct. But the two medians come from different carriers (Benchmark and State Farm). The ratio is misleading.
- **Error (section 3 and 9.3):** "frame costs about 2 % to 10 % more than brick at most carriers" is not correct. The carrier-by-carrier frame/brick ratios are: 5 carriers cheaper or equal for frame (ASI -15 %, American Economy -2 %, USAA -1 %, USAA Casualty -1 %, CSAA 0 %). 8 carriers from +1 % to +5 %. 2 carriers about +10 % (State Farm, Benchmark). The median carrier ratio is about +2 %. A frame factor of 1.02 agrees better with the data than 1.05.
- **Error (section 9.2 design):** the Utah "high" value is the market median (1,382 USD). Seven of 15 carriers price above it (1,399 to 4,924 USD). The "high" value is therefore not high. The 75th percentile (3,057 / 450 = 6.79 for each 1,000 USD) is a correct "high" for the Taylorsville scenario.
- **Caveat (section 10.1 step 3):** Bear River Mutual is low in the table partly because its row uses a 2,500 USD deductible.

### Weakest part of the recommendation

- The calibration (section 10) is the weakest part. It needs 2 or 3 real quotes in each area. Agents may not quote a house that the couple does not plan to buy. Each quote needs personal data and may trigger a credit-based insurance score check. With 3 quotes, `k_area` is noisy, because carrier prices in one ZIP code differ by about 8 times.
- The trend factor `T` = 1.15 has no source.
- Until calibration, the "mid" value is a state average for all house ages and all carriers. It is not specific to one house.

### Decision

The recommendation stays correct with the corrected facts. All main data claims are confirmed. Apply these changes:

1. Utah high = 75th percentile of the Taylorsville table (6.79 USD for each 1,000 USD of C), not the median.
2. Frame factor = 1.02, not 1.05.
3. Label `T` = 1.15 as an unsourced estimate in the UI detail panel.
4. Do not use Bear River Mutual as a "low" reference without its 2,500 USD deductible.
5. Canopy Connect price: 100 USD each month billed annually, or 120 USD each month billed monthly.
