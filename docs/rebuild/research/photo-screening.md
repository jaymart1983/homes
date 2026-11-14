# Research: AI photo review of listings (method, accuracy and volume)

Date: 2026-11-14.
Scope: two cloud agents that use the Scout MCP server.

1. **Favorite research agent.** It runs when the couple marks a listing as a favorite. It collects data that code cannot collect easily, and it reviews the photos.
2. **Candidate search agent.** It finds listings that match the couple's criteria. It reviews the photos for criteria that are not in the data fields, and it shows the matches as candidates.

Method:

- I read `realtyapi-test.md`, `mcp-claude.md`, `realtyapi-source.md`, `design/subsystem-listings.md`, `design/subsystem-property-context.md` and `design/proposal-data-first.md`.
- I measured counts from the raw RealtyAPI test responses in the session scratchpad. I made no request to RealtyAPI and no request to a listing portal or a portal image host.
- I read Anthropic documentation, research papers and vendor pages. Each important fact has a URL.
- Each number that I calculated from assumptions has the mark "estimate".

## 1. Summary

- **Token cost of one photo.** Claude counts one visual token for each 28 x 28 pixel patch: `ceil(width / 28) x ceil(height / 28)`. A medium listing photo (640 x 460) costs 391 tokens. One listing with 28 medium photos costs 10,948 image tokens.
- **Volume.** About 66 new listings each day enter the three areas (builder plans removed, measured from the listing dates in the test data). A sample filter (house, 400,000 to 900,000 USD, 3 or more beds) passes about 31 each day. This is November data. Spring volume is probably higher (estimate).
- **Accuracy.** I found no published evaluation of Claude, or of any model, on US listing photos for criteria like "large living-room windows" or "mountain view". Two near studies show useful but imperfect results, and large differences between criteria (section 5).
- **Method.** Use code first, then a cheap AI screen, then Opus only for a short list:
  1. SQL filters in the Scout backend.
  2. Code signals: description keywords, Redfin photo tags, lot size.
  3. A small model reviews one "contact sheet" image that holds all photos of a listing at thumbnail size (about 2,700 tokens).
  4. Opus reviews only the selected photos at full size for the short list.
- **Where it runs.** Claude Code cloud scheduled tasks (Anthropic's new name for "routines") on the owner's Ultra plan. They can use the Scout MCP server as a claude.ai connector. They use subscription usage, not API payment. A schedule trigger runs the candidate agent each day. An API trigger runs the favorite agent when the backend sees a new favorite.
- **Photos never come from the home IP address.** The cloud session downloads photos from the planned image proxy `img.scoutguide.net` (a Cloudflare Worker). The Worker fetches from the Redfin image host from Cloudflare addresses.
- **Plan use.** Estimate: about 1.7 million new input tokens each week for the candidate agent, and about 0.6 million for 5 favorite reports. Anthropic does not publish the Ultra weekly limit in tokens. The owner must measure the real share in the first week (section 10.3).
- **Recommendation:** plan-based cloud scheduled tasks with the staged screen (section 12).
- **Fallback:** the same staged screen in the Scout worker through the paid Messages API. Estimate: about 4 to 8 USD each month for the candidate screen and about 1 USD for each favorite report. This is above "near zero", so it is flagged.

## 2. Facts from earlier research that this report uses

| Fact | Source file |
|---|---|
| 10,946 unique properties in Salt Lake County, Lehi and Ada County. Median 28 photos (25 in Lehi). | `realtyapi-test.md` sections 4 and 6 |
| Photo URLs: medium `islphoto/.../genIslnoResize...jpg` at 640 x 460 pixels. Large `bigphoto/...jpg`. Size of the large photo not measured. | `realtyapi-test.md` section 7 |
| The search result has no description. The detail request (1 credit) has the description, history, amenities and schools. | `realtyapi-test.md` sections 6 and 8 |
| Planned detail rule: details only for new listings. Price and status changes come from the daily search. | `realtyapi-source.md` section 8.6, `subsystem-listings.md` |
| Price changes: 2,590 to 3,630 each month in the three areas (estimate from FRED data). | `realtyapi-source.md` section 8.4 |
| The app never returns a portal photo URL. It returns a signed proxy URL on `img.scoutguide.net` that expires after 7 days. The Worker caches photos for 30 days. | `subsystem-listings.md` section 7.1 |
| Code collectors already store tax, assessed value, permits (partial), flood, wildfire, earthquake, zoning and an insurance estimate. | `subsystem-property-context.md` section 2 |
| Claude reaches the Scout MCP server from Anthropic's cloud with OAuth. Tool annotations set the default permission behavior. The server must enforce roles. | `mcp-claude.md` sections 3, 6 and 10 |
| The MCP tool `save_note` stores favorites in `core.note` (`is_favorite`). | `proposal-data-first.md` |

## 3. Question 1: image tokens for one listing

### 3.1 Formula (Anthropic documentation)

- "Each patch is a 28×28-pixel block of the image, referred to as a visual token. An image, therefore, costs `⌈width / 28⌉ × ⌈height / 28⌉` visual tokens." Source: https://platform.claude.com/docs/en/build-with-claude/vision
- Each model has a resolution limit. Larger images are reduced before processing. Source: same page.

| Resolution tier | Models | Maximum long edge | Maximum visual tokens |
|---|---|---|---|
| High resolution | Claude 4.7 and later models | 2,576 px | 4,784 |
| Standard | All other models | 1,568 px | 1,568 |

- Opus 5.5, Sonnet 5.5 and Haiku 5.5 are later than 4.7, so they use the high-resolution tier. Source: same page (supported model list and tier table).
- Other limits from the same page: 600 images for each API request, 20 images for each message on claude.ai, and a lower size limit for each image when a request has more than 20 images. The documentation says that Claude "might hallucinate or make mistakes when interpreting low-quality, rotated, or very small images under 200 pixels".

### 3.2 Calculation

| Photo | Size | Tokens for one photo | 28 photos (median listing) | 52 photos (90th percentile, measured) |
|---|---|---|---|---|
| Medium (measured size) | 640 x 460 | 23 x 17 = **391** | **10,948** | 20,332 |
| Large, if 1024 x 683 (estimate, size not measured) | 1024 x 683 | 37 x 25 = 925 | 25,900 | 48,100 |
| Large, if 1024 x 768 (estimate) | 1024 x 768 | 37 x 28 = 1,036 | 29,008 | 53,872 |
| Large, if 2048 x 1365 (estimate) | 2048 x 1365 | 74 x 49 = 3,626 | 101,528 | not useful |
| Thumbnail tile in a contact sheet | 320 x 230 | about 95 inside a sheet | one 4 x 7 sheet of 1280 x 1610 = **2,668** | two sheets, about 5,300 |

- The size of the large photo is not measured. The first implementation step must measure it through the image proxy (section 12, step 2).
- Text tokens are additional. A listing's facts and description are about 600 to 1,500 tokens (estimate).
- API price for comparison: Opus 5.5 input is 4 USD for each million tokens. 28 medium photos thus cost about 0.044 USD on the API. Source: https://platform.claude.com/docs/en/about-claude/pricing

Measured photo counts for each listing (builder plans removed):

| Area | Listings | Median | 90th percentile | Maximum | Mean |
|---|---|---|---|---|---|
| Salt Lake County | 4,455 | 27 | 52 | 293 | 29.8 |
| Lehi (city of Lehi only) | 425 | 24 | 51 | 104 | 25.9 |
| Ada County | 3,579 | 29 | 50 | 103 | 28.0 |

The maximum of 293 photos shows that the agent must have a photo cap for each listing.

## 4. Question 2: the two-stage screen and the daily volume

### 4.1 Stage 1: structured filters in SQL (code, no AI)

- Inputs: one saved search profile for the couple. Fields: areas or polygons, price range, beds, baths, square feet, lot size, property type, status, HOA maximum, year built range.
- Exclude builder plans (`listingType = 5`, "FLOOR PLAN" and "Ready to Build" labels). Their photos are renderings or model homes, not the house for sale.
- Exclude listings that the couple already dismissed or marked as a favorite.
- Exclude listings that a model already reviewed with the same photo set and the same criteria version.

### 4.2 New listings each day (measured from the test data)

Method: I counted unique properties whose `daysOnMarket.listingAddedDate` is in the last 7, 14 and 30 days before 2026-11-14. Builder plans are removed. For Lehi, I kept only rows with the city "Lehi".

| Area | Added in last 7 days | Per day (7 days) | Per day (14 days) | Per day (30 days) |
|---|---|---|---|---|
| Salt Lake County | 213 | 30.4 | 31.4 | 31.2 |
| Lehi | 32 | 4.6 | 4.8 | 4.3 |
| Ada County | 221 | 31.6 | 28.1 | 31.5 |
| **Total** | **466** | **about 66** | **about 64** | **about 67** |

Limits of this measure:

- It counts only listings that were still in the result on 2026-11-14. A listing that came and went in the period is absent. The real rate is thus a little higher.
- It is November data. I did not find a seasonal factor for these areas in this run. A spring rate of 1.5 to 2 times the November rate is an estimate, not a measured value.

### 4.3 Example stage 1 filter

I do not know the couple's real criteria. I used a sample filter: property type 6 (probably a single-family house), status active, price 400,000 to 900,000 USD, 3 or more beds.

| Area | Active listings that pass | Added in last 7 days | Per day |
|---|---|---|---|
| Salt Lake County | 1,391 | 92 | 13.1 |
| Lehi | 142 | 13 | 1.9 |
| Ada County | 1,326 | 116 | 16.6 |
| **Total** | **2,859** | **221** | **about 31** |

### 4.4 Listings for stage 2 each day (estimate)

| Source of stage 2 work | Listings each day | Basis |
|---|---|---|
| New listings that pass stage 1 | 10 to 40 | Measured 31 with the sample filter. A narrower filter gives fewer. Spring gives more. |
| Price change that moves an old listing into the filter | 4 to 12 | Estimate. 85 to 120 price changes each day in all areas (from 2,590 to 3,630 each month). I assume 5 to 10 percent enter the price band for the first time. |
| New photo set on a listing that failed only on photo criteria | 0 to 3 | Estimate. The photo URL has a version number. A new version means new photos. |
| **Total** | **about 15 to 55, typical 30** | Estimate |

Stage 2 output: about 10 to 30 percent of the reviewed listings become candidates (estimate). The real share depends on the criteria. That is about 3 to 10 candidates each day.

### 4.5 First-run backlog

- With the sample filter, 2,859 active listings pass stage 1 today.
- Do not send the backlog to Opus.
- Options:
  1. Review only listings added in the last 30 days at the start. About 900 with the sample filter (estimate from the 30-day rates).
  2. Spread the backlog over several weeks with a daily cap, for example 40 listings each day.
  3. Run only code signals (keywords, tags) on the backlog.

## 5. Question 4: how reliable are vision models for these criteria

### 5.1 What I found

I found no published evaluation of Claude, or of any other model, on US listing photos for the owner's criteria. The nearest evidence:

1. **Property features from listings, Brazil.** Campos et al., "Multimodal Vision-Language Models for Automated Property Feature Extraction", 200 properties in Goiânia, 11 construction categories, six Gemini and Gemma models. Source: https://sol.sbc.org.br/index.php/erigo/article/download/39521/39293
   - Text only gave the best result. Gemini 2.5 Pro F1 was 0.81 with text, 0.78 with images only, and 0.8121 with text and images together.
   - Results changed much between categories. "Structure" F1 was 0.73 with images and 0.90 with text. "Ceiling" averaged F1 0.37 and "Internal Cladding" averaged 0.47 across all models and inputs.
   - Visual features that the text omits (roof type, wall coverings) did better with images.
   - Effect for Scout: read the listing description before the photos. Expect large differences between criteria.
2. **Building condition from street-view images, USA.** Yao et al., arXiv 2604.21102 (April 2026), 12 housing attributes on Google Street View images. Source: https://arxiv.org/html/2604.21102
   - Agreement with the expert majority on 25 images (300 pairs), Pearson correlation: Gemini-3.1-Pro 0.844, Claude-Opus-4.6 0.803, GPT-5.4 0.788.
   - The six human experts agreed with each other at only Krippendorff alpha 0.635. Each model agreed with itself across runs at 0.94 to 0.98.
   - Effect for Scout: a vague criterion such as "condition" also gives disagreement between humans. The model is consistent, but it can be consistently wrong. Define each criterion in operational words.
3. **Object hallucination.** Li et al., "Evaluating Object Hallucination in Large Vision-Language Models" (EMNLP 2023). Models "tend to generate objects that are inconsistent with the target images". Objects that frequently co-occur with objects in the image are more likely to be hallucinated. Source: https://arxiv.org/abs/2305.10355
4. **Confidence that a model states in words.** Xiong et al. (2023): models that state their confidence in words "tend to be overconfident". Source: https://arxiv.org/abs/2306.13063
5. **Anthropic's own limits.** Approximate counts, approximate locations, mistakes on small or low-quality images. "Always carefully review and verify Claude's image interpretations." Source: https://platform.claude.com/docs/en/build-with-claude/vision
6. **Altered listing photos.** California requires disclosure of digitally altered listing photos from 2026-01-01, with access to the originals. MLS rules on virtual staging differ. Sources: https://www.inman.com/2026/01/23/what-you-should-know-about-californias-new-listing-photo-law/ and https://northstarmls.com/insights/guidelines-for-virtual-staging-and-ai-enhanced-listing-photos/. I did not find the Utah or Idaho MLS rule text in this run.

### 5.2 Expected reliability and failure modes for each criterion

The reliability column is my judgment from the evidence above. It is not a measured value.

| Criterion | Expected reliability from photos | Known failure modes | Better or additional signal |
|---|---|---|---|
| Large windows in the living room | Medium to high when a living-room photo exists | Wrong room type (family room, great room, bonus room). Wide-angle lenses make rooms and windows look larger. Bright windows lose detail in HDR photos. Curtains hide windows. No living-room photo in the set. | Redfin photo tag "Living". Description words: "wall of windows", "vaulted", "floor-to-ceiling". |
| Mountain view | Medium for "mountains visible in some photo", low for "view from the main living area" | Drone photos taken above the roof show mountains that the house cannot see. Community or area photos (parks, trails) appear in the listing. Sky replacement and AI edits. Winter haze or inversion hides mountains. In the Salt Lake valley, mountains are visible from most streets, so "mountains in a photo" proves little. Co-occurrence bias (Utah context suggests mountains). | Description words: "mountain views", "view lot". Later, a code-based view model with elevation data (not designed here). |
| Updated kitchen | High for visible finishes, medium for "updated" as a judgment | Virtual staging and renderings. Photos reused from an earlier listing. "Updated" means different things to different people. | Define it: for example quartz or granite counters, cabinets less than about 15 years old in style, stainless appliances. Description words: "remodeled", "new cabinets". Remodel permits from code collectors where they exist. |
| Backyard size | Low from photos | No scale in photos. Wide-angle lenses. Partial views. | Use code: lot size minus building footprint from parcel data. Use photos only for use and condition (slope, trees, fence, grass). |
| Deferred maintenance | Low recall, medium precision | Listing photos are chosen and edited to hide defects. Absence of evidence is not evidence of absence. Small defects at 640 x 460 are hard to see. | Description words: "TLC", "as-is", "handyman", "investor". Year built, roof and HVAC age from MLS amenities. Inspection remains necessary. |

General failure modes for all criteria:

1. The model reports an object that is not in the photo (hallucination).
2. The model gives high confidence when it is wrong.
3. The model counts and measures approximately only.
4. The photo shows a different property, a model home, or a rendering. Builder plans are the clearest case.
5. Text inside a photo (a sign, a flyer) can carry instructions to the model (section 11.2).
6. Photos change. The listing agent can reorder, add or remove photos. A photo index alone is not stable evidence.

### 5.3 How to measure accuracy for Scout

- Make a small test set before the agents go live: 40 to 60 listings, labeled by the couple for each criterion (estimate of the necessary size).
- Measure precision (candidates that were correct) and recall (matches that the agent found) for each criterion.
- Keep the "wrong" feedback from the UI (section 7.3) as a running precision measure.
- Change the criterion wording when precision for one criterion is low.

## 6. Question 3: design of the photo review step

### 6.1 Options compared

| Option | Image tokens for each listing | What it sees | Strength | Weakness |
|---|---|---|---|---|
| A. All photos at medium size to Opus | 10,948 (median) | Everything at 640 x 460 | Best recall | Most plan use. Context grows fast in an agent loop. |
| B. First N photos (for example 10) | 3,910 | The cover and early photos | Cheap and simple | Listing agents put the best photos first. Bad rooms and yards are often late. Low recall for "deferred maintenance" and "backyard". |
| C. Redfin photo tags select photos | Depends on the criterion. For example "Living" plus "Exterior" = 6 photos = 2,346 | Only tagged rooms | Uses a field that the detail response already has | Tags are coarse (All, Kitchen, Living, Bed, Bath, Exterior, Interior). Coverage measured on one listing only (19 of 19 photos tagged, one "Living" photo). Tags come from Redfin and can be wrong. Needs the detail request (1 credit), which the plan already makes for new listings. |
| D. Contact sheet to a small model, then Opus on selected photos | About 2,700 (small model) plus about 3,000 to 6,000 (Opus, short list only) | All photos at thumbnail size, then chosen photos at full size | Sees every photo. Small model use is light. Opus sees detail only where it matters. | Thumbnails lose small details. Needs a short script to build the sheet. Two model calls. |
| E. Small model on all medium photos, Opus on short list | 10,948 (small model) plus Opus | All photos at 640 x 460 | Better recall than D in the first pass | Four times the image tokens of D in the first pass |

### 6.2 Recommended step (option D with C as a guide)

1. **Code pass (no AI).**
   - Search the description for keyword lists for each criterion.
   - Read the Redfin photo tags.
   - Calculate the yard area from parcel data where the code collectors have it.
   - Store each code signal with the listing.
2. **Contact sheet pass (small model).**
   - A script in the cloud session downloads all medium photos through `img.scoutguide.net`.
   - It builds one 4 x 7 grid image (1280 x 1610) for each 28 photos. Each tile has its photo number printed in a corner.
   - The small model (Haiku 5.5, or Sonnet 5.5 if the test shows that Haiku misses too much) gets the sheet, the facts, the description and the criteria.
   - It returns, for each criterion: a verdict, a confidence, the tile numbers to check, and a short reason.
   - Cap: at most 60 photos (three sheets) for each listing.
3. **Rules after the contact sheet pass (code).**
   - Reject the listing if a "must" criterion has a "no" verdict with high confidence.
   - Send the listing to Opus if each "must" criterion is "yes" or "unclear".
4. **Verification pass (Opus 5.5).**
   - Opus gets only the photos that the small model named, plus the tagged photos for each criterion. Medium size by default. Large size for at most 3 photos when a detail matters, such as a view through a window.
   - Opus writes the final verdicts and the evidence (section 7).
5. **Store.** The agent calls one MCP write tool with the results for the whole batch.

Estimate for each listing that reaches Opus: 8 medium photos (3,128 tokens), 2 large photos (about 2,000 tokens, size not measured), 1,000 tokens of text. About 6,100 input tokens.

### 6.3 Why not send photos through the MCP tool result

- An MCP tool can return images. Then the Scout backend at home must load each image through the proxy. This puts photo traffic on the home connection, and large tool results fill the agent's context.
- The cloud session can download the photos directly from `img.scoutguide.net`. The traffic then goes from Anthropic's cloud to Cloudflare. The home IP address has no part in it.
- The MCP tool thus returns signed proxy URLs only, when the call asks for photos. `subsystem-listings.md` section 6 already has this rule.

## 7. Question 5: the match report format and the UI

### 7.1 Record format

The agent writes one record for each listing and criterion. The MCP tool validates the record with a strict schema.

```json
{
  "listing_id": 123456,
  "photo_set": "2196291_v4",
  "criteria_version": 3,
  "run_id": "cand-2026-11-15",
  "stage": "verify",
  "model": "claude-opus-5-5",
  "findings": [
    {
      "criterion": "living_room_large_windows",
      "verdict": "yes",
      "confidence": "medium",
      "evidence": [
        {"photo_key": "2196291_11_4", "seq": 11, "region": "left half"}
      ],
      "reason": "Living-room photo shows three tall windows across most of one wall.",
      "source": "photo"
    },
    {
      "criterion": "mountain_view",
      "verdict": "unclear",
      "confidence": "low",
      "evidence": [{"photo_key": "2196291_1_4", "seq": 1}],
      "reason": "Mountains appear only in a drone photo above the roof. No interior view photo.",
      "source": "photo"
    }
  ]
}
```

Field rules:

| Field | Values | Rule |
|---|---|---|
| `verdict` | `yes`, `no`, `unclear`, `not_shown` | `not_shown` means no photo shows the relevant area. It is different from `no`. |
| `confidence` | `high`, `medium`, `low` | Use words, not a number. Stated numbers are usually overconfident (Xiong et al.). The UI shows the words. |
| `evidence` | 1 to 3 photos | Each photo has the stable `photo_key` (MLS ID, photo number and version from the URL) and the current `seq`. A `yes` or `no` verdict must have at least one photo, or `source = text`. |
| `region` | Optional words or an approximate box | Anthropic says that coordinates are approximate. The UI marks a box as approximate. |
| `reason` | 25 words or fewer | One observation. No advice. |
| `source` | `photo`, `text`, `both`, `code` | `text` cites the description. `code` cites a stored code signal. |

Storage (proposal, names to be agreed in the data design):

- `core.photo_review`: one row for each listing, criterion and run. It keeps the model, stage, criteria version and photo set.
- `core.candidate`: listing, score, state (`new`, `favorite`, `dismissed`), first and last review date.
- `core.review_feedback`: user, finding, "correct" or "wrong", note.

Scoring (code, not the model):

- A candidate needs a `yes` or `unclear` on each "must" criterion.
- Sort order: number of `yes` with high or medium confidence, then the "nice to have" criteria, then the listing date.

### 7.2 Re-review rules

- Review a listing again only if the photo set version changes, the criteria version changes, or the listing enters stage 1 again after a price change.
- Never review a listing again only because a day passed.

### 7.3 UI

1. A "Candidates" list and a candidate layer on the map. Candidate pins have their own color.
2. Each card shows the cover photo, the price and the facts. It shows one chip for each criterion: green for `yes`, amber for `unclear`, grey for `not_shown`.
3. Each chip shows the evidence thumbnail. A tap opens the gallery at that photo. The caption shows the reason, the confidence, the model and the date.
4. An optional box shows the region. Its label says "approximate".
5. The card shows the label "AI finding. Check the photo." The UI never shows a verdict without its photo or its text quote.
6. Buttons: "Favorite", "Not for us", and a "Wrong" toggle on each chip. "Wrong" writes a `core.review_feedback` row.
7. The gallery loads photos through the image proxy with `referrerpolicy="no-referrer"`. This is the existing rule in `subsystem-listings.md` section 7.1.
8. If the evidence photo is gone (`gone_at` is set), the chip shows "photo removed" and keeps the reason.

## 8. Question 6: extra data for the favorite research agent

### 8.1 Rule: no repeat of code data

- The agent first calls one MCP tool, for example `get_listing_context`. It returns all facts that code collectors already store: price history, tax, assessed value, permits, flood, wildfire, earthquake, zoning, insurance estimate, schools, POIs and events nearby.
- The agent must not restate these facts. It can refer to them ("see the Flood panel"). It can interpret a combination that code cannot interpret.

### 8.2 Data that is difficult to get with code

| Data | What the agent does | Sources that a cloud agent can use | Status of the terms |
|---|---|---|---|
| Listing text analysis | Finds claims in the description that the photos or the facts do not support. Finds seller signals ("as-is", "motivated", "TLC"). Finds what the text omits (no mention of the roof age, the basement). | The description and history in the Scout database (from RealtyAPI) through MCP | Personal use. The MLS notice permits personal, non-commercial use to find a home (`realtyapi-test.md` section 8). |
| Photo review in depth | Reviews all photos at medium size and up to 6 at large size. Lists positives, concerns and questions for the showing. | Photos through `img.scoutguide.net` | Same personal-use notice. See section 11.4. |
| Street-level view | Reviews the street, the neighbors, power lines, slope, traffic signs. | Mapillary images. Mapillary says its images are under CC BY-SA and the platform is free. An account and a token are necessary. Coverage in the three areas not checked. Sources: https://help.mapillary.com/hc/en-us/articles/8348198426396-Mapillary-FAQ and https://help.mapillary.com/hc/en-us/articles/115001770409-Licenses | CC BY-SA. Keep the attribution. |
| Google Street View | Do not send Street View images to the model. Give a link for the couple. | Google Maps link | Google Maps Platform terms prohibit uses that the terms do not expressly permit, and third-party summaries describe a broad AI clause. I did not confirm the exact text on Google's page. Source of the summary: https://conductatlas.com/platform/google-maps/google-maps-platform-terms-of-service/ai-and-ml-training-data-prohibition/ |
| News about the street, the subdivision and the area | Searches for development, rezoning, road projects, crime incidents at the address area, lawsuits about the subdivision or builder. Gives the date and the URL of each item. | The Claude Code web search tool and public news sites | Public pages, low volume, one person's research. Do not pass paywalls. |
| Planned construction and land use | Searches planning commission and city council agendas for nearby parcels. | City planning pages and agenda systems. I did not verify the agenda system for each city in this run. | Public records |
| HOA | Finds the registered association name and manager. Searches for HOA news, special assessments and disputes. Finds public CC&R or rules documents if the HOA publishes them. | Utah HOA registry: https://commerce.utah.gov/hoa-registry-search/. The registry does not hold CC&Rs. Idaho: I found no state registry in this run. | Public registry |
| School changes | Searches for boundary studies, school closures and new schools that affect the listed schools. | District websites and local news | Public pages |
| Noise sources | Checks distance and direction to the airport, flight paths, rail lines, freeways and industry, with sources. | Public airport noise maps and transport maps. I did not verify the exact pages in this run. Some of these can become code collectors later. | Public data |
| Questions for the showing and the inspection | Writes a check list from all findings. | The findings above | Not applicable |

Do not use:

- Listing portal pages (Redfin, Zillow, Realtor.com, Homes.com). The project rule forbids automated requests to them. Put a deny rule in the repository settings for these domains (section 11.2).
- Searches about named persons (sellers, neighbors, agents). The Scout data design already excludes owner fields.

## 9. Question 7: sections of the favorite research report

The agent writes Markdown with fixed headings. It saves the report with one MCP tool (`save_research_report`, append-only). The UI shows it in the listing panel.

1. **Header.** Listing, date, model, number of sources. The label "AI research. Check each item before you act."
2. **Summary.** Five points or fewer: the most important positive and the most important concern.
3. **What the photos show.** Positives, concerns and open questions. Each item has the photo number as evidence (section 7.1 format).
4. **What the listing text says and does not say.** Claims without support, seller signals, omissions.
5. **Street and surroundings.** Street-level findings with image links and attribution.
6. **News and planned changes.** Each item with a date, a source URL and the distance from the house.
7. **HOA.** Name, registry status, published documents, news. "Not found" when the agent found nothing.
8. **Schools: changes only.** Boundary or closure news. No repeat of ratings that code stores.
9. **Noise and nuisance.** Sources, distance and direction.
10. **Questions for the agent, the showing and the inspection.**
11. **What the agent could not check.** Each gap and the reason.
12. **Sources.** All URLs, with the access date.

Rules:

- Each statement in sections 5 to 9 has a source URL.
- The report has no facts from `get_listing_context` unless it interprets them.
- The report has a length limit of about 1,500 words (estimate of a useful length).

## 10. Question 8: plan use each week

### 10.1 Where the agents run and what they use

- Claude Code cloud scheduled tasks are available on the Ultra plan. "Scheduled tasks draw down subscription usage the same way interactive sessions do." Source: https://code.claude.com/docs/en/routines.md
- The owner selects the model for each task. Subagent files can set `model: haiku`, `sonnet`, `opus` or a full model ID. Source: https://code.claude.com/docs/en/sub-agents.md
- Pin each model explicitly. The owner's Fable limit is separate and must not be used. If a subagent has no model field, Claude Code picks one by its default order. Source: same page.
- Anthropic does not publish the Ultra weekly limit in tokens. Third-party pages say that Ultra has 10 times the weekly usage of Pro. I did not confirm this on an Anthropic page. Source of the third-party statement: https://contextbolt.com/blog/claude-ultra/

### 10.2 Assumptions

1. Stage 2 gets 30 listings each day (section 4.4).
2. 20 percent of them reach Opus (6 each day).
3. The session start (system prompt, tools, repository instructions, task prompt) is about 25,000 tokens. Each subagent start is about 12,000 tokens. These are estimates.
4. Facts and a description excerpt are about 600 tokens for each listing.
5. Contact sheet pass: 2,668 image tokens plus about 1,100 text tokens for each listing.
6. Opus verification: about 6,100 input tokens for each listing (section 6.2).
7. Favorite report: about 115,000 new input tokens (section 10.4).
8. "New input tokens" counts each token one time. An agent loop also sends the earlier context again on each turn. On the API that part is a cache read at 5 percent of the input price for Opus 5.5 and Sonnet 5.5. I did not find how the subscription meter counts cache reads.

### 10.3 (a) Candidate agent, daily run

| Part | Model | New input tokens each day | Output tokens each day |
|---|---|---|---|
| Session start and task prompt | Opus 5.5 (orchestrator, low effort) | 25,000 | 2,000 |
| Review queue from MCP (30 x 600) | Opus 5.5 | 18,000 | |
| 3 screener subagents, start (3 x 12,000) | Haiku 5.5 | 36,000 | |
| 30 contact sheets and text (30 x 3,800) | Haiku 5.5 | 114,000 | 12,000 |
| Verifier subagent, start | Opus 5.5 | 12,000 | |
| 6 listings verified (6 x 6,100) | Opus 5.5 | 37,000 | 5,000 |
| **Total each day** | | **about 242,000** | **about 19,000** |
| **Total each week** | | **about 1.7 million** (Opus about 0.64 million, Haiku about 1.05 million) | **about 133,000** |

Context sent again on each turn: about 2 to 4 times the new input (estimate), so about 3.4 to 6.8 million cache-read tokens each week.

### 10.4 (b) Favorite agent, 5 favorites each week

| Part for one favorite | New input tokens |
|---|---|
| Session start and task prompt | 25,000 |
| `get_listing_context` (description, history, amenities, code facts) | 10,000 |
| All photos at medium size (28) | 11,000 |
| Up to 6 large photos (size not measured, about 1,000 each) | 6,000 |
| Street-level images (4) | 1,600 |
| Web search results (10 searches) | 25,000 |
| Web pages read (6) | 36,000 |
| **Total for one favorite** | **about 115,000** |
| Output (reasoning and report) | about 12,000 |

- Each week: about 575,000 new input tokens and 60,000 output tokens, mostly Opus.
- Put the web reading in a Sonnet 5.5 subagent that returns summaries. Then the Opus context stays near 50,000 tokens. This lowers the context sent again on each turn (estimate: 1 million or fewer cache-read tokens for each favorite).

### 10.5 How to measure the real share of the weekly limit

1. Note the usage meter at claude.ai/settings/usage.
2. Run one favorite report and one candidate run with "Run now".
3. Note the meter again. The difference is the real share of each run.
4. Set the daily caps (listings for each run, photos for each listing) from this result.

Owner state on 2026-11-14: all-models limit at 39 percent, Fable limit at 76 percent. The agents must not use Fable.

### 10.6 API cost of the same work, for comparison (fallback)

Prices from https://platform.claude.com/docs/en/about-claude/pricing: Opus 5.5 is 4 USD input and 20 USD output for each million tokens. Haiku 5.5 is 0.10 USD and 0.50 USD (prompts up to 100,000 tokens). The Batch API gives 50 percent off. Web search costs 10 USD for each 1,000 searches.

| Work | Design on the API | Cost estimate |
|---|---|---|
| Candidate screen, 30 listings each day | Direct Messages calls, not an agent loop. Haiku 5.5 contact sheet pass, Opus 5.5 verification of 6 listings. | About 0.26 USD each day, about 8 USD each month. With the Batch API, about 4 USD each month. |
| Favorite report | Opus 5.5 with web search | About 0.80 to 1.00 USD for each report, about 17 to 22 USD each month at 5 each week |
| Backlog of 2,859 listings, contact sheet pass only | Haiku 5.5 with the Batch API (about 10.9 million input and 1.1 million output tokens) | About 0.85 USD one time |

These costs are above "near zero" (except the backlog). The owner said that he does not want to pay for API use now. They are thus flagged, and they are only the fallback.

## 11. Question 9: risks

### 11.1 Wrong findings

| Risk | Control |
|---|---|
| A wrong `yes` brings a bad candidate | The couple decides. The UI shows the evidence photo with each verdict. The "Wrong" toggle measures precision. |
| A wrong `no` hides a good house | Reject only on a "must" criterion with high confidence. Keep `unclear` and `not_shown`. Show a "Rejected by AI" list that the couple can open. |
| A drone or area photo is taken as a view from the house | The criterion text says "from inside the main living area or the yard". The prompt names drone and area photos as not valid evidence for a view. |
| Altered or staged photos | The prompt tells the model to report signs of staging or editing. Builder plans are excluded in stage 1. |
| A finding about a defect is taken as an inspection | The report label says that it is not an inspection. |

### 11.2 Prompt injection

Sources of untrusted text: listing descriptions, agent remarks, web pages, text inside photos, and the fire payload of the API trigger.

Controls:

1. The fire payload holds only a listing ID. Anthropic wraps fire text in a `<routine-fire-payload>` block that labels it as untrusted data. Source: https://code.claude.com/docs/en/routines.md
2. The MCP server returns listing text inside a field that is marked as untrusted listing content.
3. The agent's MCP write tools are only `submit_candidate_reviews` and `save_research_report`. Both only add rows (`destructiveHint: false`). The server validates each field. The agent cannot mark a favorite, delete a row, or run SQL.
4. Give the agent an OAuth scope or a role with only these tools. Block the other Scout tools for the task on the connector's tool permission page.
5. Set the cloud environment network to "Limited" with `img.scoutguide.net` and the package registries. Add a deny rule for the portal domains in `.claude/settings.json` for the web fetch tool and for shell downloads. The web research subagent uses the web search and web fetch tools.
6. Store no secret in the cloud environment. The MCP connector uses OAuth through Anthropic's servers. Source: https://code.claude.com/docs/en/cloud-environments.md
7. The scheduled task runs in auto mode. A classifier allows or blocks actions. Source: https://code.claude.com/docs/en/routines.md

### 11.3 Cost growth

| Cause | Control |
|---|---|
| A wider filter or the spring season | A daily cap of listings in stage 2, read from a Scout setting through MCP. The run stops at the cap and reports the remainder. |
| A listing with very many photos (293 measured) | At most 60 photos in the contact sheets. At most 10 medium and 3 large photos for Opus. |
| The backlog | Never send the backlog to Opus. See section 4.5. |
| Repeated reviews | The re-review rules in section 7.2. |
| An agent loop that does not stop | Keep turns few: one MCP read for the whole queue, one script call for all photos, one MCP write for all results. |
| Plan usage for the owner's own work | Measure the share (section 10.5). Pause the task when the weekly meter is above a set value, for example 80 percent (estimate of a useful value). |

### 11.4 Photo terms of use and data handling

- The MLS notice permits personal, non-commercial use by consumers to find a home (`realtyapi-test.md` section 8). Two persons who search for their own house fit this use. A photo review by an AI model for the same purpose is, in my reading, the same personal use. I did not find an MLS rule that names AI analysis.
- Do not store copies of photos in the cloud session or in the repository. The session is a temporary VM. The contact sheet files stay in the VM.
- Anthropic consumer terms: users of Free, Pro and Max (and Claude Code with those accounts) choose whether Anthropic can use their chats and coding sessions for model training. With training on, retention is five years. With training off, retention stays at 30 days. Source: https://www.anthropic.com/news/updates-to-our-consumer-terms. Ultra replaced Max 20x, so the same choice probably applies. **The owner must check that the training setting is off**, because the photos and listing texts are third-party copyrighted content.
- The Cloudflare Worker sends about 850 photo requests each day to the Redfin image host on a cache miss (30 listings x 28 photos, plus large photos, estimate). Cloudflare marks each Worker subrequest with the zone name `scoutguide.net` (`subsystem-listings.md` section 7.1). The requests do not come from the home IP address. Test T6 of the listings design checks that the Worker can load these photos.
- Google Street View images: do not send them to the model (section 8.2).

### 11.5 Product risk

- Claude Code cloud scheduled tasks are in research preview. "Behavior, limits, and the API surface may change." The `/fire` endpoint uses the beta header `experimental-cc-routine-2026-04-01`. Source: https://code.claude.com/docs/en/routines.md
- Hourly limits: 30 "Run now" or API fires for each task, 100 API fires and 100 scheduled runs for each account. Source: same page. Five favorites each week are far below these limits.
- A task needs GitHub access to clone its repository. After 72 hours without a GitHub connection, the task turns off. Source: same page.

## 12. Options and recommendation

### 12.1 Options for this app

| Option | Monthly cost | Fit | Main points |
|---|---|---|---|
| 1. Claude Code cloud scheduled tasks on the Ultra plan, staged screen (code, Haiku contact sheet, Opus short list) | 0 USD extra | Strong | Uses the plan. Runs in Anthropic's cloud. Photos never touch the home IP address. Research preview. Plan share not known before a test. |
| 2. Same staged screen through the paid Messages API in the Scout worker | About 4 to 8 USD (candidates) plus about 17 to 22 USD (favorites at 5 each week), estimate | Possible (fallback) | Stable API. Exact cost control. Photos must then be loaded by the worker at home through the proxy (Cloudflare traffic, not portal traffic). Costs money, which the owner does not want now. |
| 3. Opus on all medium photos for each stage 1 listing, through the plan | 0 USD extra | Weak | About 11,000 image tokens for each listing, about four times option 1 in the first pass. Highest plan use. |
| 4. Manual: the couple asks Claude in the phone app ("review listing X") with the Scout connector | 0 USD extra | Possible for favorites only | No automation. The claude.ai app accepts 20 images for each message. The connector would need to return images. |
| 5. Code only (keywords, tags, lot size), no AI | 0 USD | Weak | Cannot judge the photos. Useful as stage 1.5 in all options. |

### 12.2 Recommendation: option 1

**Candidate agent: a daily scheduled task.**

1. Store the task files in the Scout GitHub repository: the task prompt, `.claude/agents/photo-screener.md` (`model: claude-haiku-5-5`), `.claude/agents/photo-verifier.md` (`model: claude-opus-5-5`), the contact sheet script, and `.claude/settings.json` with the domain deny rules.
2. Create the task at claude.ai/code/routines. Model: Opus 5.5 at low or medium effort. Trigger: daily at a time a few minutes after the hour, after the 04:30 listing refresh. Connectors: only the Scout connector.
3. Environment: "Limited" network, package managers allowed, plus `img.scoutguide.net`.
4. The run calls `get_review_queue` (stage 1 and code signals done by the backend), runs the screener on contact sheets, runs the verifier on the short list, and calls `submit_candidate_reviews` one time.

**Favorite agent: an API-triggered task.**

1. When a user marks a favorite, the Scout backend waits 10 minutes. If the favorite still exists, the backend sends `POST /v1/claude_code/routines/<id>/fire` with `text` = the listing ID. The task token is a Scout secret.
2. The task model is Opus 5.5. A web research subagent uses Sonnet 5.5 and returns summaries.
3. The run calls `get_listing_context`, reviews the photos, does the research in section 8, and calls `save_research_report`.
4. The backend sends a push notification when the report exists.

**Implementation steps in order.**

1. Finish the MCP server with OAuth (`mcp-claude.md`).
2. Deploy the image proxy. Measure the size of the large photo. Measure photo tag coverage on 20 detail responses already fetched.
3. Make the test set of 40 to 60 listings labeled by the couple (section 5.3).
4. Run the candidate task by hand on the test set. Measure precision, recall and plan use (section 10.5). Try Haiku 5.5 and Sonnet 5.5 as the screener.
5. Turn on the daily schedule with a daily cap.
6. Add the favorite task. Run it on two existing favorites. Measure plan use.

### 12.3 Fallback: option 2

- Use it if the scheduled tasks stop working, if the plan share is too high, or if the research preview changes in a way that breaks the design.
- The Scout worker calls the Messages API directly. It uses the Batch API for the daily screen.
- Cost estimate: about 4 to 8 USD each month for the candidate screen, and about 1 USD for each favorite report. This is above the "near zero" target and needs the owner's approval.

## 13. Key claims

| # | Claim | Source |
|---|---|---|
| 1 | Image cost is `ceil(w/28) x ceil(h/28)` visual tokens. Claude 4.7 and later models allow 2,576 px and 4,784 tokens. A 640 x 460 photo is 391 tokens. | https://platform.claude.com/docs/en/build-with-claude/vision |
| 2 | Cloud scheduled tasks run on Pro, Max, Ultra, Team and Enterprise, use subscription usage, take schedule and API triggers, and use claude.ai connectors. | https://code.claude.com/docs/en/routines.md |
| 3 | API fire text arrives wrapped as untrusted data, and the feature is a research preview with a beta header. | https://code.claude.com/docs/en/routines.md |
| 4 | Cloud environments have Limited network access with a custom allowlist. Connector traffic goes through Anthropic's servers. | https://code.claude.com/docs/en/cloud-environments.md |
| 5 | Subagent files can pin `haiku`, `sonnet`, `opus` or a full model ID, and each subagent has its own context. | https://code.claude.com/docs/en/sub-agents.md |
| 6 | In a listing feature study, text only beat images only (F1 0.81 against 0.78), and F1 for some categories was as low as 0.37. | https://sol.sbc.org.br/index.php/erigo/article/download/39521/39293 |
| 7 | On street-view housing attributes, Claude-Opus-4.6 had Pearson 0.803 with the expert majority. The human experts agreed with each other at alpha 0.635. | https://arxiv.org/html/2604.21102 |
| 8 | Vision-language models hallucinate objects, more often for objects that co-occur with objects in the image. | https://arxiv.org/abs/2305.10355 |
| 9 | Opus 5.5 costs 4 USD and 20 USD, Haiku 5.5 costs 0.10 USD and 0.50 USD for each million input and output tokens. Batch gives 50 percent off. | https://platform.claude.com/docs/en/about-claude/pricing |
| 10 | Consumer plan users choose whether their data is used for model training. Retention is 30 days with training off. | https://www.anthropic.com/news/updates-to-our-consumer-terms |

## 14. Items that I did not find

- A published evaluation of any vision model on US listing photos for the owner's criteria.
- The pixel size of the Redfin large photo (`bigphoto`). I did not request a portal image.
- The coverage of Redfin photo tags across many listings. I saw one detail response only.
- The Ultra weekly limit in tokens, and how the meter counts cache reads.
- Whether Haiku 5.5 is available as a subagent model in Claude Code cloud sessions on the Ultra plan. The subagent documentation lists `haiku` as a value. A test must confirm it.
- Whether the web search tool works in a cloud session with "Limited" network access.
- The exact Google Maps Platform text on AI analysis of Street View images.
- Mapillary coverage in Salt Lake County, Lehi and Ada County.
- Utah and Idaho MLS rules on altered or AI-edited photos.
- A seasonal factor for new listings in these areas.

## 15. Questions for the owner

1. What are the couple's stage 1 filters (areas, price, beds, type)?
2. Which visual criteria are "must" and which are "nice to have"? Owner examples: large living-room windows, mountain view.
3. How many candidates each day is useful? This sets the daily cap.
4. Is the Claude training setting off on both accounts?
5. Is a small API cost acceptable later if the plan share is too high?

## 16. Sources

Anthropic:

- https://platform.claude.com/docs/en/build-with-claude/vision
- https://platform.claude.com/docs/en/about-claude/pricing
- https://code.claude.com/docs/en/routines.md
- https://code.claude.com/docs/en/cloud-environments.md
- https://code.claude.com/docs/en/sub-agents.md
- https://code.claude.com/docs/llms.txt
- https://www.anthropic.com/news/updates-to-our-consumer-terms

Research:

- https://sol.sbc.org.br/index.php/erigo/article/download/39521/39293
- https://arxiv.org/abs/2604.21102 and https://arxiv.org/html/2604.21102
- https://arxiv.org/abs/2305.10355
- https://arxiv.org/abs/2306.13063

Photos, terms and public records:

- https://www.inman.com/2026/01/23/what-you-should-know-about-californias-new-listing-photo-law/
- https://northstarmls.com/insights/guidelines-for-virtual-staging-and-ai-enhanced-listing-photos/
- https://help.mapillary.com/hc/en-us/articles/8348198426396-Mapillary-FAQ
- https://help.mapillary.com/hc/en-us/articles/115001770409-Licenses
- https://conductatlas.com/platform/google-maps/google-maps-platform-terms-of-service/ai-and-ml-training-data-prohibition/
- https://commerce.utah.gov/hoa-registry-search/

Third-party pages (lower confidence):

- https://contextbolt.com/blog/claude-ultra/

Repository files:

- `docs/rebuild/research/realtyapi-test.md`
- `docs/rebuild/research/realtyapi-source.md`
- `docs/rebuild/research/mcp-claude.md`
- `docs/rebuild/design/subsystem-listings.md`
- `docs/rebuild/design/subsystem-property-context.md`
- `docs/rebuild/design/proposal-data-first.md`

## Verification

Date: 2026-11-14. A separate agent checked each key claim against the primary source. It tried to prove each claim wrong. It sent no request to a listing portal or to RealtyAPI.

### Verdicts

| # | Claim (short) | Verdict | Evidence |
|---|---|---|---|
| 1 | Image tokens `ceil(w/28) x ceil(h/28)`. 4.7 and later: 2,576 px, 4,784 tokens. 640 x 460 = 391. 28 photos = 10,948. | Confirmed | https://platform.claude.com/docs/en/build-with-claude/vision. The page gives the formula and the tier table. Opus 5.5, Sonnet 5.5 and Haiku 5.5 are in the supported model list. The page example (1920 x 1080 = 2,691) matches the formula. |
| 2 | Cloud scheduled tasks (formerly routines) on Ultra, use subscription usage, schedule and API triggers, claude.ai connectors. | Confirmed | https://code.claude.com/docs/en/routines.md. "Scheduled tasks draw down subscription usage the same way interactive sessions do." Plans: Pro, Max, Ultra, Team, Enterprise. |
| 3 | Fire text arrives in a `<routine-fire-payload>` block labeled untrusted. Research preview. Beta header `experimental-cc-routine-2026-04-01`. | Confirmed | https://code.claude.com/docs/en/routines.md. Added fact: the saved prompt must opt in. It must name the payload block, or the run treats the text as inert context. |
| 4 | Limited network with custom allowed domains. Connector traffic goes through Anthropic and needs no allowlist entry. | Confirmed | https://code.claude.com/docs/en/cloud-environments.md |
| 5 | Subagent files pin `haiku`, `sonnet`, `opus` or a full model ID. Own context. Returns a summary. | Confirmed | https://code.claude.com/docs/en/sub-agents.md. The field also accepts `fable` and `inherit`. If the field is absent, the subagent uses the parent model, unless the per-call parameter or `CLAUDE_CODE_SUBAGENT_MODEL` sets one. |
| 6 | Brazil study: text only F1 0.81 beat images only 0.78. Some categories at F1 0.37 to 0.47. | Corrected | https://sol.sbc.org.br/index.php/erigo/article/download/39521/39293. 0.8091 and 0.7810 are correct (Gemini 2.5 Pro). 0.37 (Ceiling) and 0.47 (Internal Cladding) are averages across six models, including Gemma 3-4b. The best model got 0.74 (Ceiling, text+image) and 0.78 (Internal Cladding, image). Text+image (0.8121) had the highest F1. Text only had the highest accuracy. |
| 7 | Street view: Claude-Opus-4.6 Pearson 0.803 with expert majority. Experts agreed at alpha 0.635. | Confirmed | https://arxiv.org/html/2604.21102. Sample: 25 images, 300 image-attribute pairs, six experts. Model run-to-run alpha and ICC: 0.940 to 0.980 (Table 7). |
| 8 | VLMs hallucinate objects, more often objects that co-occur with image objects. | Confirmed | https://arxiv.org/abs/2305.10355 (EMNLP 2023). |
| 9 | Opus 5.5 4/20 USD, Haiku 5.5 0.10/0.50 USD per million tokens. Batch 50 percent off. Web search 10 USD per 1,000. | Confirmed | https://platform.claude.com/docs/en/about-claude/pricing. Haiku 5.5 prices apply to prompts up to 100,000 tokens. Above that: 0.50/2.50 USD. |
| 10 | Consumer users choose about training. 30-day retention with training off. | Confirmed | https://www.anthropic.com/news/updates-to-our-consumer-terms (Free, Pro, Max). https://code.claude.com/docs/en/data-usage.md now names Ultra: 5 years with training on, 30 days with training off. The report said "probably". The docs remove that doubt. |

### Calculation check

All table calculations are correct, with these exceptions:

1. Section 4.2: 466 / 7 = 66.6 each day. "About 67" is closer than "about 66". The effect is small.
2. Sections 6.2 and 10.2 use one contact sheet (2,668 tokens) for each listing. The median photo count is 24 to 29 and the mean is 26 to 30. The 28-photo sheet is thus full or too small for about half of the listings (estimate from the medians). The mean image cost of the screen is about 3,300 tokens if the second sheet is cropped to its rows, and about 3,900 tokens if each sheet has the full size (estimate). Daily Haiku input goes up by about 15 to 30 percent (estimate).
3. Section 10.6, favorite report on the API: 0.80 USD counts each input token one time. An API agent loop with server-side web search sends earlier context again on each turn, at cache-write and cache-read prices. A more probable value is about 1.00 to 1.30 USD for each report (estimate). The monthly favorite cost is then about 22 to 28 USD at 5 each week (estimate). The total fallback cost is about 26 to 36 USD each month (estimate). The summary line "about 1 USD for each favorite report" hides this monthly total.

Checked and correct: 391, 10,948, 20,332, 925, 25,900, 48,100, 1,036, 29,008, 53,872, 3,626, 101,528, 2,668, 3,910, 2,346, 6,128, 242,000 per day, 1.69 million per week (Opus 0.64 million, Haiku 1.05 million), 133,000 output, 115,000 per favorite, 0.26 USD per day, 0.85 USD backlog, 0.044 USD for 28 photos on Opus.

### New facts that change the design

1. **WebFetch runs from the session VM.** The tools reference says that WebFetch "fetches the page". The data-usage page says that all outbound traffic of a cloud session goes through the security proxy. WebSearch runs on Anthropic's backend and returns only titles and URLs. Source: https://code.claude.com/docs/en/tools-reference.md and https://code.claude.com/docs/en/data-usage.md.
   - Result: with "Limited" network, the favorite agent can search, but it cannot read news, city agenda or HOA pages that are not on the allowlist. Section 11.2 item 5 and section 12.2 do not handle this.
   - The report lists only the WebSearch question in section 14. The WebFetch problem is larger.
2. **The fire prompt must opt in.** The favorite task prompt must tell Claude to read the listing ID from the `routine-fire-payload` block. Otherwise the run ignores the ID. Source: https://code.claude.com/docs/en/routines.md.
3. **Fired runs give no consent.** "The fired prompt is therefore not live user input and can't act as approval or consent for actions during the run." Auto mode decides each action. The MCP write tools must be safe without approval. The report design meets this (append-only tools). Source: same page.

### Weakest part of the recommendation

The weakest part is the favorite agent's web research inside a Limited network.

- If the environment stays "Limited", WebFetch fails for most research sources. The report then has empty sections 5 to 9.
- If the owner sets "Full" network to fix this, the portal ban depends only on `WebFetch(domain:...)` deny rules and Bash deny rules. Bash rules do not reliably stop every download command. A prompt injection in a listing text could then try a portal request from Anthropic's cloud. The home IP address is still not used.

Other conditions that can make the plan fail:

1. Plan share. The owner's all-models meter was at 39 percent on 2026-11-14. The estimate adds 1.7 million new input tokens and 3.4 to 6.8 million cache-read tokens each week for candidates, plus the favorites. The real share is unknown until the first measured run.
2. Haiku 5.5 as a subagent model on the Ultra plan in a cloud session is not confirmed in the model-config page. A test must confirm it.
3. The photo path depends on the unbuilt `img.scoutguide.net` Worker. If the Redfin image host blocks Cloudflare Worker requests, the photo review has no input.

### Decision

The recommendation stays correct with these changes:

1. Use two cloud environments.
   - Candidate task: "Limited", only `img.scoutguide.net` added, package managers on or off as the script needs.
   - Favorite task: "Limited" with a curated allowlist of research domains (local news, city and county planning sites, the Utah HOA registry, school districts). Use "Full" only if the allowlist is too narrow, and then add `WebFetch(domain:...)` deny rules for the four portal domains and their image hosts.
2. Write the favorite task prompt so that it reads the listing ID from the `routine-fire-payload` block and rejects any other content in that block.
3. Budget the screen at about 3,300 to 3,900 image tokens for each listing (estimate), not 2,668. Crop the last sheet to its filled rows.
4. State the fallback as a monthly total: about 26 to 36 USD each month at 5 favorites each week (estimate). This is above "near zero" and needs the owner's approval.
