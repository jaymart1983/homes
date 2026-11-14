# Official MLS and portal data routes for a private person (Utah and Idaho)

Research date: 2026-11-14.
Scope: official routes only. This report does not examine scrape services.
Method: I read vendor documentation, price pages, MLS rules and terms of use. Each important fact has a source URL.
Each estimate has the label "Estimate". Each item that I did not find has the words "not found".

## 1. Short answer

- No official route gives a listing feed to a private person who has no licensed sponsor.
- Each MLS feed needs a member broker or agent behind it. This is true for Utah and for Idaho.
- Each reseller (Bridge, MLS Grid, Trestle, Spark, SimplyRETS, Repliers, Realtyna) needs the approval of the MLS first. A reseller does not replace the MLS license.
- Zillow, Redfin, Realtor.com and Homes.com do not give a listing API to individuals.
- Utah has one possible official route: an IDX license from UtahRealEstate.com with an agent as sponsor. The recurring fee is not published. Third-party pages report 10 to 25 USD each month. I did not verify this fee.
- Idaho has the same type of route, but the price is published: 100 USD one time plus 300 USD each quarter. This is more than the budget.
- Free official data sets give market numbers by metro, county, city, ZIP code and neighborhood. They do not give individual listings. They are sufficient for a Boise and Salt Lake comparison of markets.
- Zillow released an official Claude connector on 2026-10-19. It gives live listing search in Claude. It does not give a feed for the Scout database.

## 2. UtahRealEstate.com (Wasatch Front Regional MLS)

UtahRealEstate.com (URE) is the MLS for the Wasatch Front. Its legal name is Wasatch Front Regional Multiple Listing Service, Inc.
URE operates its own data service at https://vendor.utahrealestate.com. URE does not use a reseller platform.

### 2.1 Data products (question 1)

| Product | What it is | Listing statuses | Sold data |
|---|---|---|---|
| IDX feed | API access for a broker or agent business website, mobile app or audio device with a public listing search | Active, Backup, Under Contract | No |
| VOW feed | API access for a broker website. The consumer must register and have a broker-consumer relationship | Not stated on the public pages | Can include sold data |
| Full feed | API access for statistics tools, CMA products and broker back-office products with no public display | Not stated on the public pages | Can include sold data |
| Syndication license | For a third-party listing search website that is not a broker or agent site | Not stated | No, because the display is public |
| Custom feed | URE adjusts a feed for a specific product | By agreement | By agreement |

Facts:

- All access is through the URE API. RETS is closed for new licensees since 2019-11-01.
- The API is a RESO Web API on OData v4. The endpoint is `https://resoapi.utahrealestate.com/reso/odata`. A bearer token gives access.
- URE states RESO Web API 1.0.2 Platinum certification and RESO Data Dictionary 1.6 Platinum certification.
- Resources include Property, Member, Office, OpenHouse, Media and HistoryTransactional.
- The update job runs each 15 minutes.
- URE gives no sold data to a product that shows listings to the public. URE gives the reason: Utah is a non-disclosure state.

Sources:
- https://vendor.utahrealestate.com/faq
- https://vendor.utahrealestate.com/webapi/docs
- https://vendor.utahrealestate.com/

### 2.2 Who can get access (question 2)

The URE FAQ names two groups:

1. Third-party companies and vendors that supply products to real estate professionals who are URE members.
2. Brokers, employees of brokerages, and agents under the supervision of their broker.

Other rules from the same FAQ:

- The use of MLS data must be "exclusively for developing and providing a product" to a member broker, agent or appraiser.
- The license agreement has a "Product Description" section. The data use must agree with that section.
- A licensee cannot use the data for its own internal purposes, unless the agreement says so.
- The person who gets the data from the API must sign the license agreement. This includes an independent developer who works for an agent.
- URE examines unusual data requests one at a time.

Answer: a person who is not a licensed agent can sign a license as a developer. But the product must be for a URE member. I did not find a product type for the private tool of a consumer.

Source: https://vendor.utahrealestate.com/faq

### 2.3 Cost (question 3)

- URE does not publish the recurring license fee. The FAQ says that most licenses have an annual or monthly fee.
- The agent pays a one-time 50 USD setup fee for a new IDX subscription. The fee stays valid if the vendor or the URL changes.
- Accounts get a monthly bill by default. URE can change the bill frequency.
- The standard agreement has no long-term commitment. A licensee can stop with 30 days of notice.
- Third-party report: OSI says the URE IDX feed costs 25 USD each month. Not verified with URE.
- Third-party report: AddOnIDX shows a 10 USD monthly pass-through fee for URE. Not verified with URE.
- The VOW fee and the full-feed fee: not found.

Sources:
- https://vendor.utahrealestate.com/faq
- https://vendor.utahrealestate.com/documentation
- https://www.newmlsmember.com/idxsetup (PDF "How to Setup IDX")
- https://osiidx.com/mls-idx-utah-real-estate-mls-wfrmls/
- https://www.addonidx.com/mls/wfr-utahrealestate

### 2.4 Rules to store and show the data (question 3)

Storage:

- The Web API documentation has a "Replication" page. It tells the licensee to save all records to the licensee's database.
- The "Internet Visibility" page recommends that the licensee replicate the full data set first and then filter it.
- An older page for "IDX RETS Services" says that listing content cannot be downloaded. The current license agreement decides which rule applies.
- URE does not publish a sample of the current license agreement. You get it after you register.

Display:

- Each licensee must obey the Internet Visibility fields. Examples: `InternetEntireListingDisplayYN`, `InternetAddressDisplayYN`, `InternetAutomatedValuationDisplayYN`, `DelayedMarketingYN`.
- The older IDX RETS license agreement is public. It shows the pattern of the rules:
  - The license is for the display of listings on the websites of broker subscribers and agent subscribers.
  - Each display website needs a Display Website Agreement and a Broker Agreement.
  - The vendor must not sell, sublicense or give the listings to a third party.
  - The vendor must obey the Access Standards, Technology Standards and Display Standards. These documents are in the Data Services account. They are not public.
  - URE can audit the vendor, the servers and each display website. URE can use each function of the website, also functions behind a login.
- The MLS Rules and Regulations are available only after login to the Data Services account.

Scrape rule on the public URE website:

- The URE Terms of Use prohibit each automated tool that extracts content, unless URE gives written permission.
- The list of prohibited tools includes spiders, robots, screen scrapers and "artificial intelligence tools".

Sources:
- https://vendor.utahrealestate.com/webapi/docs/tuts/replication
- https://vendor.utahrealestate.com/webapi/internet_visibility
- https://vendor.utahrealestate.com/rets/current_license
- https://www.utahrealestate.com/page/do/public.license.agreement/

### 2.5 Can an agent or broker sponsor a client tool? (question 4)

The official process has a sponsor step:

1. The developer registers at vendor.utahrealestate.com and describes the product.
2. URE sends a license agreement through DocuSign. URE says this usually occurs in 24 business hours.
3. The agent starts the IDX Setup Wizard in the MLS and selects the developer as the vendor.
4. The broker of the agent approves the request and signs the Broker Agreement.
5. The agent pays the one-time 50 USD setup fee.
6. URE enables API access. URE says this usually occurs in 24 business hours after all signatures.

Limits:

- The product must be the product of the agent or broker. An IDX product is the business website or app of the agent.
- A VOW is nearer to a private tool. Only registered clients of the broker can use a VOW. A VOW can include sold data.
- The broker stays accountable for a VOW. The developer has no rights of its own. The Idaho VOW rules use the NAR model text and say this in plain words (see section 4.3).
- I did not find a URE statement that permits a tool for one client household. This needs a question to URE.
- I did not find a URE statement about AI or MCP access to licensed data. This also needs a question to URE.

Answer: a sponsor is possible in form. Approval is not certain. The honest product description decides the result.

Contact: licensing@utahrealestate.com, 801-676-5400 ext. 3.

Sources:
- https://vendor.utahrealestate.com/application_process
- https://www.newmlsmember.com/idxsetup
- https://vendor.utahrealestate.com/faq

### 2.6 Free URE routes for a consumer

- A consumer can create a free account on UtahRealEstate.com.
- An agent can connect to that account ("Client Connection") and send Listing Alerts. The agent can select express, daily or weekly alerts.
- The consumer sees the alert listings from the last 90 days, a favorites list and shared property lists.
- These are view functions. They do not give a feed. The Terms of Use prohibit automated extraction.

Sources:
- https://help.utahrealestate.com/index.php/knowledge-base/clients/how-to-guides-clients/client-connections-from-a-client-perspective
- https://help.utahrealestate.com/index.php/knowledge-base/clients/how-to-guides-clients/managing-client-connections

## 3. Resellers and feed platforms (question 5)

No reseller in this list gives MLS data without the approval of the MLS.
URE operates its own API. I did not find URE on Bridge, MLS Grid, Trestle or Spark.
Intermountain MLS delivers its data through Bridge.

| Service | What it is | Access rule | Published price | Use for this app |
|---|---|---|---|---|
| Bridge Interactive (Zillow Group) | Platform that MLSs use to license and deliver data | The MLS usually starts the access. Each data set needs approval from the data provider | No Bridge fee for vendors and brokerages. The MLS can charge its own fee | It is the delivery path for Intermountain MLS |
| MLS Grid | One license and one feed for the MLSs that participate | A broker gets data only from an MLS where the broker has participation rights. Each party with data access must accept the license | No MLS Grid fee. You pay the license fee of your MLS | I did not find URE or Intermountain MLS on it |
| Trestle (Cotality, before: CoreLogic) | Data platform for 105 MLS organizations | The MLS approves each connection by use case | Broker feed: 30 USD each month. Other feeds: 100 USD each month. Technology providers: 100 to 175 USD each month for each connection. Plus 5% from January 2027. MLS fees are extra | I did not find URE or Intermountain MLS on it. Over budget |
| Spark API (FBS) | API for MLSs that use Flexmls | The MLS sets the role of each key: IDX, VOW or Private. The MLS member must authorize the application | Not found | Intermountain MLS uses Paragon. I did not find URE as a Flexmls customer |
| SimplyRETS | Developer API on top of your own MLS feed | Step one is "Get RETS or RESO Web API credentials from your MLS" | 49, 99 or 199 USD each month. Plus 99 USD one time for each connection | Adds cost and no access. The URE API is RESO already |
| Repliers | Developer API with normalized MLS data | Real MLS data is for real estate professionals and for vendors that they hire. The broker of record must sign. The MLS must approve | Free plan with sample data only. Then 199, 299 or 399 USD each month for one MLS | Over budget. Does not remove the license step |
| Realtyna MLS Router API | RESO Web API across 150+ MLSs | Data access is the decision of each MLS. Each website needs MLS approval | The page lists plans at 1, 49, 149 and 499 USD each month. I did not verify the limits of each plan | Does not remove the license step. Coverage of URE and Intermountain MLS: not found |

Notes:

- Repliers says that a person cannot use the credentials of a friend who is an agent.
- Repliers says that one agent alone cannot register. The broker of record must sign.
- Bridge has a default limit of 5,000 requests each hour. The MLS decides if replication is permitted.
- The Repliers price page shows 199 USD for the Standard plan. One block on the same page shows 149 USD.

Sources:
- https://bridgedataoutput.com/docs/platform/API/bridge
- https://www.mlsgrid.com/faq
- https://trestle-documentation.corelogic.com/data-pricing/
- https://www.cotality.com/real-estate/multiple-listing-enterprise-solutions/trestle
- https://sparkplatform.com/docs/overview/api
- https://www.sparkplatform.com/docs/overview/which_api
- https://simplyrets.com/
- https://repliers.com/plans-and-pricing/
- https://help.repliers.com/en/article/mls-data-access-requirements-who-can-use-mls-apis-wyl8lw/
- https://realtyna.com/mls-router-api/

## 4. Boise: Intermountain MLS (question 8)

Intermountain MLS (IMLS) is the MLS for the Boise area. Its member site is https://imlsmembers.com.

### 4.1 Data products and prices

| Product | Who requests it | Published vendor price | Note |
|---|---|---|---|
| IDX | Agents and brokers complete the broker authorization form in BAM | 100 USD one time, plus 300 USD each quarter | Data comes through the Bridge Web API |
| VOW | Brokers complete the VOW agreement in BAM, with or without an Affiliated VOW Partner | 100 USD one time, plus 300 USD each quarter | Includes sold data behind a login |
| Full Access Data Transfer | Brokers only | 250 USD one time, plus 300 USD each quarter | For internal broker tools |

- 300 USD each quarter is equal to 100 USD each month. This is more than the 50 USD budget.
- The first year of an IDX feed costs 1,300 USD (100 + 4 x 300).
- New vendors must send the "Vendor Information and Billing" form to IMLS.
- Special data requests go to data@intermountainmls.com.
- An IMLS fee sheet from 2022 shows a much lower IDX fee. The current IDX page shows the prices in the table.

Source: https://imlsmembers.com/idx

### 4.2 Who can get access

- IDX is for IMLS participants who are REALTORS and who do real estate brokerage (rule 18.2).
- Agents can show IDX data on their own sites with the consent and control of their participant (rule 18.3.3).
- A person who is not a member has no IDX route of their own.
- IMLS has paid member classes for agents, appraisers, admin staff, appraiser trainees and home inspectors. It has no class for consumers.
- A non-member agent or appraiser pays 281.50 USD each quarter. This class is still for licensed professionals.

Sources:
- https://imlsmembers.com/api/public/imls/media_content?subFolder=pdfs/IMLS%20IDX%20Rules%20and%20Policies%20Section%2018%20Feb%202026.pdf
- https://imlsmembers.com/api/public/imls/media_content?subFolder=pdfs/Member%20Fees%202025.pdf

### 4.3 Rules to store and show the data

IDX rules (Section 18, 2026 v1):

- Refresh all downloads and displays one time each day or more (18.2.5).
- Use IDX listings only for display. Do not give the data to another person or entity (18.2.2, 18.2.6).
- Show the brokerage name and phone number of the participant who controls the display (18.2.7).
- Show the listing firm and its contact on each listing (18.2.11, 18.3.2).
- Show the IMLS icon and the text "Information provided by IMLS is deemed reliable but not guaranteed" (18.3.4, 18.3.5).
- State that the data is only for the personal, non-commercial use of consumers (18.3.5).
- Do not show expired listings, withdrawn listings or sold prices (18.3.6).
- Keep an audit trail of consumer activity (18.3.9).

VOW rules (Section 19, 2026 v1):

- A VOW is the website of a participant for consumers who have a broker-consumer relationship with that participant (19.1a).
- An Affiliated VOW Partner (AVP) operates a VOW for a participant. An AVP has no rights of its own to MLS data (19.1c).
- VOW data includes active listings and sold data (19.1d).
- Each registrant needs a name, a valid email address and a unique login (19.3a).
- Each registrant must accept terms of use. The data is for personal, non-commercial use (19.3d).
- The registrant must not copy or send the data, except to consider the purchase or sale of one property (19.3d).
- The registrant must reconfirm or change the password each 90 days (19.18).
- The VOW must work to prevent scraping (19.5). It must refresh one time each day or more (19.9).
- The participant and the AVP must sign the IMLS license agreement (19.22).

Source: https://imlsmembers.com/api/public/imls/media_content?subFolder=pdfs/IMLS%20VOW%20Rules%20and%20Policies%20Section%2019%20Feb%202026.pdf

### 4.4 Sponsor in Idaho

- The route exists in form: an Idaho broker completes the form in BAM and names the vendor.
- The price alone (100 USD each month) is two times the full budget.
- The data would be useful only for the Boise comparison.
- Conclusion: an IMLS feed is not a good fit for this app.

## 5. Portals: Zillow, Redfin, Realtor.com, Homes.com (question 6)

| Portal | Official API or license for an individual | Facts |
|---|---|---|
| Zillow | No listing API for individuals | The developer page lists "MLS Listings", public data, Zestimate and other APIs. It does not say who can get each one. Bridge delivers the Zillow Group data sets: Public Records, Zestimates, Economic Data, Agent Reviews. Each needs approval from Zillow Group. Zillow asks for 10 or more business days. The application asks if the use is personal or business. No listing data set is in that list |
| Redfin | No | The Terms of Use (updated 2025-09-29) prohibit automated crawl or query without written permission. Site data is for personal, non-commercial use. The terms name scraping and data mining as prohibited. I did not find a Redfin API or license program |
| Realtor.com | No | I did not find a first-party public API. Third-party sources say that none exists. I could not read realtor.com directly |
| Homes.com (CoStar) | No | I did not find a public API or a data feed program. Third-party sources say that listing data goes into Homes.com from MLS licenses and does not go out |

Official AI routes from Zillow:

- Zillow released a Claude connector on 2026-10-19. It gives for-sale and rental listings, maps, home values and affordability tools in Claude.
- Zillow says that its own MLS-approved listing display appears in Claude, with broker and MLS attribution.
- Zillow also has an app in ChatGPT.
- The Zillow experience in Gemini is for rentals only. It does not give for-sale search to a Gemini user.
- The tool list of this Claude session includes Zillow tools (for example `zillow_property_search`). Thus the owner's Claude account probably has the connector now.
- The connector is a consumer display. It is not a license to copy listings into the Scout database.

Sources:
- https://www.zillowgroup.com/developers/
- https://bridgedataoutput.com/docs/platform/API/bridge
- https://www.redfin.com/about/terms-of-use
- https://s25.q4cdn.com/975009107/files/doc_news/Zillow-brings-specialized-housing-intelligence-to-Claude-with-a-path-to-tours-agents-and-financing-2026.pdf
- https://www.inman.com/2026/10/21/zillow-brings-home-search-to-claude/

## 6. Free official data sets (question 7)

These data sets contain market numbers. They do not contain individual listings.

| Source | Content | Geography | Frequency | Use rule |
|---|---|---|---|---|
| Zillow Research | Home value index (ZHVI) by tier, home type and bedroom count. Rent index (ZORI). Forecasts. For-sale inventory, new listings, new pending listings, median list price. Sales count, sale price, sale-to-list ratio | ZHVI: metro, state, county, city, ZIP code, neighborhood. Rent: metro, county, city, ZIP code. Listing and sales metrics: metro and U.S. | Monthly files. Some files have weekly values | Zillow says the data is free for public use. Zillow requires clear attribution |
| Zillow Group Economic Data API (on Bridge) | The same metrics through an API. Zillow says it is for organizations and individuals who make their own tools | Same | Most metrics monthly | Needs approval from Zillow Group |
| Redfin Data Center | 14 data sets. Examples: Housing Market Tracker, price drops, delistings and relistings, home price index, investor purchases, migration, affordability | Third-party catalog: national, metro, state, county, city, ZIP code, neighborhood. I did not confirm this on the Redfin page | Weekly and monthly. Some quarterly | A search copy of the Redfin page says: use the data, cite Redfin, add a link. I did not confirm this on the live page |
| Realtor.com research data | Housing Inventory Core Metrics: active listing count, list prices and related metrics | County, metro, ZIP code (from secondary sources) | Monthly | FRED republishes the series with credit to Realtor.com. I could not read realtor.com directly |

Use for Scout: these files can supply the Boise and Salt Lake comparison (prices, inventory, days on market, trends by ZIP code).
They cannot supply the map of listings or the "Window Shop" function.

Sources:
- https://www.zillow.com/research/data/
- https://zillowgroup.com/developers/api/public-data/real-estate-metrics
- https://www.redfin.com/news/data-center/
- https://www.redfin.com/news/data-center/downloads/
- https://news.research.stlouisfed.org/2020/03/fred-adds-realtor-com-housing-inventory-core-metrics/
- https://www.realtor.com/research/data/ (not read directly)

## 7. The realistic official route (question 9)

### Utah

1. No sponsor: no feed. The official options are the free data sets, the URE consumer account and the Zillow connector.
2. With an agent as sponsor: an IDX license from URE is possible in form. It would give all Active, Backup and Under Contract listings in the URE database.
   URE says that it is the largest MLS in Utah. I did not find an official coverage map. Confirm with URE that the feed includes Lehi and the counties Salt Lake, Davis and Weber.
3. The couple may move to Utah. They will probably work with a Utah agent then. That agent is the natural sponsor.
4. The app must then obey the IDX rules. It must show the brokerage of the agent, the listing firm and the MLS text.
5. Sold prices are not available on this route. A VOW license can include sold data, but it has more rules.

### Idaho

1. No sponsor: no feed.
2. With a sponsor: the feed costs 100 USD one time and 300 USD each quarter. This is over budget.
3. The realistic official route for Boise is the free data sets. The database also has 13,132 Boise listings from before 2026-11-03.

### Other route: get a license

- Secondary sources say that Utah needs 120 hours of education and an exam for a sales agent license. They say that an agent must work under a broker.
- Fee numbers from secondary sources do not agree. Total cost: not found.
- A licensed agent still needs the approval of the broker for API access.
- This route is not realistic for a personal app.

Source: https://realestateu.com/utah-real-estate-license-requirements/

## 8. Comparison for this app

Conditions: personal use, two users, Salt Lake City area, about 50 USD each month.

| Option | Gives all listings | Monthly cost | In budget | Needs a sponsor | Fit |
|---|---|---|---|---|---|
| URE IDX license with agent sponsor | Yes, for on-market statuses. No sold data | Not published. Third-party reports: 10 to 25 USD. Plus 50 USD one time | Probably. Not verified | Yes | Possible |
| URE VOW license with broker sponsor | Yes, with sold data | Not found | Not known | Yes | Possible |
| URE license with no sponsor | No route found | - | - | - | Not viable |
| IMLS IDX or VOW through Bridge | Yes, for Boise | 100 USD (300 each quarter). Plus 100 USD one time | No | Yes | Weak |
| Resellers (SimplyRETS, Realtyna, Trestle, MLS Grid, Spark, Bridge) | Only after MLS approval | 0 to 199 USD, plus MLS fees | Some | Yes | Weak |
| Repliers | Only after MLS approval | 199 USD or more | No | Yes | Not viable |
| Portal APIs (Zillow, Redfin, Realtor.com, Homes.com) | No | - | - | - | Not viable |
| Zillow connector in Claude | Live search only. No feed | 0 | Yes | No | Possible as an addition |
| Free data sets | No. Market numbers only | 0 | Yes | No | Strong for the comparison |
| URE consumer account and agent Listing Alerts | View only | 0 | Yes | Agent for alerts | Possible as an addition |

## 9. Recommendation

### Recommended option

Request an IDX license from UtahRealEstate.com with a Utah agent as sponsor. Use the URE RESO Web API directly.

Reasons:

- It is the only official route that can give all on-market listings in the Utah area.
- The API has a replication method. The scraper container is then not necessary for Utah listings.
- All requests go to one licensed API with a token. The home IP address does not get a bad reputation.
- The cost is probably in the budget. This is not verified.
- The cost to ask is zero.

Steps:

1. Find a Utah agent who is a URE member and who agrees to sponsor the app.
2. Send a question to licensing@utahrealestate.com. Describe the product honestly: a private IDX app of the agent for one client household.
3. Ask for the recurring fee, the storage rules, and the rule for AI or MCP access.
4. Register at vendor.utahrealestate.com only after URE gives a positive answer.
5. Design the listing views to obey the IDX display rules from the start.

Conditions that the design must accept:

- The app shows the brokerage name of the agent and the listing firm on each listing.
- The app obeys each Internet Visibility field.
- The app does not show sold prices from the feed.
- URE can audit the display. The app must give URE access when URE asks.
- The MCP server does not give licensed listings to a third party.

### Fallback option

Use no MLS feed. Use the official free sources:

1. Load the Zillow Research, Redfin Data Center and Realtor.com files into the central database for the Boise and Salt Lake comparison.
2. Use the Zillow connector in Claude for live listing search. Tell the owner's wife that Gemini has rentals only.
3. Use a UtahRealEstate.com consumer account and agent Listing Alerts to follow individual homes.

Limit of the fallback: it does not put all listings on the Scout map. It does not supply "Window Shop".
If the couple needs listing rows in the database, they need a source that is not an official MLS route.
One licensed example for individuals is the RentCast API. It gives 50 requests each month at no cost. The first paid plan costs 74 USD each month, which is more than the budget.
RentCast says its data comes from public records, tax assessors and online directories. It is not an MLS license.
Other research topics of this rebuild examine those sources.

Source: https://www.rentcast.io/api

## 10. Key claims

| # | Claim | Source |
|---|---|---|
| 1 | URE gives API access only to vendors that supply products to URE members, and to brokers and agents | https://vendor.utahrealestate.com/faq |
| 2 | URE data use must be exclusively for a product for a member broker, agent or appraiser. The developer must sign the license | https://vendor.utahrealestate.com/faq |
| 3 | The URE IDX feed has Active, Backup and Under Contract listings. It has no sold data | https://vendor.utahrealestate.com/faq |
| 4 | URE does not publish the recurring fee. The agent pays 50 USD one time for a new IDX subscription | https://vendor.utahrealestate.com/documentation |
| 5 | The URE API documentation tells the licensee to replicate the full data set to the licensee's database | https://vendor.utahrealestate.com/webapi/internet_visibility |
| 6 | The IMLS IDX vendor price is 100 USD one time plus 300 USD each quarter, through the Bridge Web API | https://imlsmembers.com/idx |
| 7 | Bridge charges no fee of its own. Each data set needs the approval of the data provider | https://bridgedataoutput.com/docs/platform/API/bridge |
| 8 | Repliers gives real MLS data only to real estate professionals and their vendors. The broker of record must sign. Prices start at 199 USD each month | https://help.repliers.com/en/article/mls-data-access-requirements-who-can-use-mls-apis-wyl8lw/ |
| 9 | SimplyRETS needs credentials from your MLS first. It costs 49 USD or more each month plus 99 USD one time | https://simplyrets.com/ |
| 10 | Redfin prohibits automated crawl or query without written permission | https://www.redfin.com/about/terms-of-use |
| 11 | Zillow released an official Claude connector on 2026-10-19. The Gemini experience is for rentals only | https://s25.q4cdn.com/975009107/files/doc_news/Zillow-brings-specialized-housing-intelligence-to-Claude-with-a-path-to-tours-agents-and-financing-2026.pdf |
| 12 | Zillow Research gives free home value data down to ZIP code and neighborhood level | https://www.zillow.com/research/data/ |

## 11. Open questions

1. Does URE license an IDX or VOW product that only one client household of one agent uses?
2. What is the recurring URE fee for that license?
3. Does the URE license permit an MCP server to give licensed listings to Claude and Gemini for the two users?
4. Does the URE license permit a login-only app, and how does URE get access for an audit?
5. Does the couple have a Utah agent who agrees to sponsor the app, with approval of the broker?
6. Is a view of sold prices necessary? If yes, the VOW route or a different source is necessary.
7. Are market numbers sufficient for Boise, or does the owner want individual Boise listings?
8. Does Zillow Group approve a personal-use request for the Economic Data API on Bridge?

## 12. Limits of this research

- The URE fee, the URE VOW rules and the current URE license agreement are not public. I could not read them.
- The MLS Grid, Trestle and Realtyna lists of MLSs were not available on the pages that I read.
- I could not read realtor.com. Facts about Realtor.com come from secondary sources.
- The Redfin citation rule comes from a search copy of the page. I did not confirm it on the live page.
- Some vendor pages gave an HTTP 403 response to the fetch tool. I read those pages in a browser.
- Prices can change. I read all prices on 2026-11-14.

## Verification

Check date: 2026-11-14.
A second agent wrote this section. That agent did not write sections 1 to 12.

Method:

- I opened the primary source of each claim and read the text.
- The fetch tool got an HTTP 403 response from vendor.utahrealestate.com and zillow.com. I read those pages in a browser.
- The web search budget of this workflow run was at its limit. I made no new searches. I opened source URLs directly.
- Thus I could not search for sources that contradict a claim. This is a limit of this check.

### Verdicts

| # | Claim | Verdict | Evidence URL |
|---|---|---|---|
| 1 | URE gives API access only to vendors of members, and to brokers, brokerage employees and agents. A private person with no member customer has no listed route | Corrected | https://vendor.utahrealestate.com/faq |
| 2 | URE data use must be exclusively for a product for a member broker, agent or appraiser. The developer who gets the data must sign the license | Confirmed | https://vendor.utahrealestate.com/faq |
| 3 | The URE IDX feed has Active, Backup and Under Contract listings and no sold data. Sold data is only for VOW and products with no public display | Confirmed | https://vendor.utahrealestate.com/faq |
| 4 | URE does not publish its recurring fee. The published fee is a one-time 50 USD IDX setup fee. Third-party pages report 10 to 25 USD each month | Confirmed | https://vendor.utahrealestate.com/documentation |
| 5 | The URE documentation recommends full replication first, then the Internet Visibility fields | Confirmed | https://vendor.utahrealestate.com/webapi/internet_visibility |
| 6 | IMLS charges vendors 100 USD one time plus 300 USD each quarter for IDX or VOW. Data comes through the Bridge Web API after a broker authorization form | Confirmed | https://imlsmembers.com/idx |
| 7 | Bridge charges no service fee. Each data set needs approval from the data provider. The MLS usually starts the access | Confirmed | https://bridgedataoutput.com/docs/platform/API/bridge |
| 8 | Repliers gives real MLS data only to real estate professionals and their vendors. The broker of record must sign. Paid plans start at 199 USD each month for one MLS | Confirmed | https://help.repliers.com/en/article/mls-data-access-requirements-who-can-use-mls-apis-wyl8lw/ |
| 9 | The Redfin Terms of Use (updated 2025-09-29) prohibit automated crawl or query without prior written permission. Site data is for personal, non-commercial use | Confirmed | https://www.redfin.com/about/terms-of-use |
| 10 | Zillow released a Claude connector on 2026-10-19 for for-sale and rental search. The Gemini experience is for rentals only. Zillow offers no listing API to individuals | Confirmed | https://s25.q4cdn.com/975009107/files/doc_news/Zillow-brings-specialized-housing-intelligence-to-Claude-with-a-path-to-tours-agents-and-financing-2026.pdf |

### Evidence for each verdict

Claim 1: corrected.

- The FAQ answer to "Who can access the API?" names the two groups of the claim. It names no other group.
- The second sentence of the claim is too strong. The same FAQ lists one license for a party that is not a broker or agent.
- That license is for listing syndication, which the FAQ defines as a third-party listing search website.
- The FAQ also says that URE examines uncommon data requests one at a time.
- The syndication license does not fit this app. The Internet Visibility page says that a syndication website shows only listings of brokerages that opt in.
- Correct fact: one route exists in form for a party with no member customer. It is the syndication license. It does not give all listings. Its terms and its fee are not public.
- The conclusion of the report stays correct: a private person with no sponsor has no usable route.
- Evidence: https://vendor.utahrealestate.com/faq and https://vendor.utahrealestate.com/webapi/internet_visibility

Claim 2: confirmed.

- The FAQ says that the data use must be exclusively to develop and supply a product to a member broker, agent or appraiser.
- The FAQ says that the company or individual who gets API access must sign the license agreement.
- The FAQ gives this answer for an agent who works with an independent developer.
- Evidence: https://vendor.utahrealestate.com/faq

Claim 3: confirmed.

- The FAQ says that URE does not include sold listings in IDX feeds. It gives the reason that Utah is a non-disclosure state.
- The FAQ says that the IDX feed includes the Active, Backup and Under Contract statuses.
- The FAQ says that sold data can be in API access for statistics tools, CMA products, VOWs and broker back-office products with no public display.
- Added fact: an IDX product cannot show a listing that has `InternetEntireListingDisplayYN` = False.
- Added fact: an IDX product cannot show a listing that has `DelayedMarketingYN` = True. A VOW can show it.
- Thus an IDX display does not contain each on-market listing. The size of this gap: not found.
- Evidence: https://vendor.utahrealestate.com/faq and https://vendor.utahrealestate.com/webapi/internet_visibility

Claim 4: confirmed.

- The FAQ says that most licenses need an annual or monthly recurring fee. It gives no amount. The amount is in the license agreement.
- The documentation page describes the older IDX RETS product. It tells the reader to contact the licensing department for prices.
- The same page gives a broker or agent setup fee of 50.00 USD.
- The PDF "How to Setup IDX" gives a one-time 50 USD setup fee for a new IDX subscription. The agent pays it in the setup wizard.
- The PDF says that the fee stays valid if the URL or the vendor changes.
- The OSI page gives 25 USD each month. The AddOnIDX page gives a 10.00 USD monthly pass-through fee.
- Limit: each third-party number is a charge from an IDX vendor to its agent customer.
- These numbers are not evidence of the fee that URE charges a new developer with one product.
- Evidence: https://vendor.utahrealestate.com/documentation , https://www.newmlsmember.com/_files/ugd/660d02_6deb32e031dc4637a7da1874045129f4.pdf , https://osiidx.com/mls-idx-utah-real-estate-mls-wfrmls/ , https://www.addonidx.com/mls/wfr-utahrealestate

Claim 5: confirmed.

- The "Best Practices" part of the page recommends this sequence: replicate the full data set, then apply the Internet Visibility fields in your own system.
- The page says that a filter after replication is usually more efficient than a filter in the query.
- The Replication page tells the licensee to save each result set to its database.
- Evidence: https://vendor.utahrealestate.com/webapi/internet_visibility and https://vendor.utahrealestate.com/webapi/docs/tuts/replication

Claim 6: confirmed.

- The IMLS page gives the IDX vendor cost: 100 USD one time for setup or reactivation, plus 300 USD each quarter.
- The page gives the same vendor cost for a VOW.
- The page gives 250 USD one time plus 300 USD each quarter for Full Access Data Transfer.
- The page says that agents and brokers complete the broker authorization form in BAM. It says that the data is available through the Bridge Web API.
- The page links to rule files with the date February 2026. Thus the page is current.
- Evidence: https://imlsmembers.com/idx

Claim 7: confirmed.

- The FAQ part of the Bridge page says that Bridge charges vendors and brokerages no additional service fee. The MLS can charge its own license fee.
- The page says that each data set needs approval from the data provider.
- The page says that the MLS typically starts the access. It tells the reader to ask the MLS for an invitation.
- Evidence: https://bridgedataoutput.com/docs/platform/API/bridge

Claim 8: confirmed.

- The help article names two groups: real estate professionals, and developers or vendors that those professionals hire.
- The article says that the head broker (broker of record) must sign the data license agreement.
- The article says that one agent alone cannot get MLS data, also with an active license.
- The price page shows 199, 299 and 399 USD each month. The free plan has sample data only. The prices are for one MLS.
- The fetch tool reported 182 USD each month for the Standard plan with annual payment. I did not confirm this number in the browser.
- Both numbers are more than the budget.
- Evidence: https://help.repliers.com/en/article/mls-data-access-requirements-who-can-use-mls-apis-wyl8lw/ and https://repliers.com/plans-and-pricing/

Claim 9: confirmed.

- The page says that the Terms of Use were updated on September 29, 2025.
- Section 2.3.5 prohibits automated crawl or query of the services for any purpose, unless the Redfin company gave prior express written permission.
- Section 2.9.1 says that information from the Redfin website is for personal, non-commercial use.
- Section 2.9.4 names scraping and data mining as prohibited for MLS information.
- Evidence: https://www.redfin.com/about/terms-of-use

Claim 10: confirmed.

- The Zillow news release has the date 2026-10-19. It describes a Claude connector for homes for sale or rent, home values and affordability tools.
- The release describes the Gemini experience as focused on rentals.
- A Zillow article from 2026-07-09 says that the Gemini app is Zillow Rentals. It says that the launch is for rental tour scheduling.
- The Zillow Group developer pages list one listing API: "MLS Listings" on Bridge. The page says that the platform is invite only.
- The same page says that each MLS partner decides all data access. I found no listing API for individuals.
- Evidence: https://s25.q4cdn.com/975009107/files/doc_news/Zillow-brings-specialized-housing-intelligence-to-Claude-with-a-path-to-tours-agents-and-financing-2026.pdf , https://www.zillow.com/news/google-gemini-now-connects-renters-to-zillow-tour-booking/ , https://www.zillowgroup.com/developers/api/mls-broker-data/mls-listings/

### Recommendation check

Result: the recommendation stays correct. Nine claims are confirmed. One claim has a small correction that does not change the conclusion.

The plan must apply these conditions:

1. The URE license is a conditional route. It needs a Utah agent, the broker of that agent and approval from URE.
   The couple has no Utah agent now. The rebuild plan must not depend on this feed as its first listing source.
2. Ask URE which license type applies: IDX, VOW or a custom feed. Do not ask only for IDX.
   The URE definitions describe IDX as a public search on the business website or app of an agent.
   They describe a VOW as a login service for clients who have a broker-consumer relationship.
   A login-only app for one client household is nearer to the VOW definition. A VOW can also include sold data and Limited Marketing Listings.
3. Keep the URE fee as unknown until URE gives a number. The statement "probably in the budget" is an estimate.
4. An IDX display does not contain each on-market listing. Seller and broker restrictions remove some listings.
5. Ask URE for written permission before the MCP server gives licensed listings to Claude or Gemini.
   The older public IDX RETS license prohibits the vendor from giving or sending listings to another party. The current rule: not found.
6. The IMLS price is confirmed. It is 300 USD each quarter, which is more than the budget.
7. The free data sets give market numbers only. They do not give Boise listing rows.
   The owner wants Boise listing collection to continue. The owner also wants the "Window Shop" function.
   Thus a different research topic of this rebuild must supply the Boise listing rows.
