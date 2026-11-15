# Zillow and Redfin coverage check (2026-11-14)

The lead ran this check for the owner. Both sources come from RealtyAPI. The check sent no request to a portal.

## Method

- Redfin: `redfin.realtyapi.io/search/bylocation`, status `Active_ComingSoon_UnderContract`, Salt Lake County and Lehi. 7 requests.
- Zillow: `zillow.realtyapi.io/search/byaddress`, `listingStatus=For_Sale`, `listPriceRange` 225,000 to 1,200,000 USD, Salt Lake County and Lehi. Zillow returns 200 rows on each page and 1,000 rows at most for one search. The script split the price range until each slice had 1,000 rows or fewer. 38 requests.
- Match: the same street address and ZIP code, or a point less than 40 m away. A second, loose match uses the house number and the ZIP code.
- The raw files are in `.realtyapi-samples/zillow-2026-11-14/` and `.realtyapi-samples/live-2026-11-14/`. Git ignores both folders.

## Result

| Item | Count |
|---|---:|
| Redfin listings in the price band | 5,517 |
| Zillow listings in the price band | 5,064 |
| Matched (address or point) | 4,326 |
| More matches with the loose match (house number and ZIP) | 162 |
| Zillow only, active, after the loose match | 158 |
| Zillow only, marketing status `offMarket` | 418 |
| Redfin only | 1,673 |
| Matched rows with a price difference of more than 1 percent | 457 |

### Zillow only, active (158)

| Zillow subtype | Count |
|---|---:|
| New construction (builder spec homes) | 116 |
| Auction | 18 |
| For sale by owner (FSBO) | 13 |
| Agent listing | 11 |

All Zillow FSBO rows in the band: 34. Redfin also shows some FSBO rows (14 Redfin-only rows have the label "For Sale By Owner").

### Zillow only, `offMarket` (418)

The Zillow For Sale search returns these rows with the marketing status `offMarket`. Only 24 of them have the same house number and ZIP code on Redfin. They are probably expired or withdrawn listings. Do not show them as active.

### Redfin only (1,673)

| Redfin label | Count |
|---|---:|
| Under Contract | 546 |
| Ready to Build | 416 |
| Backup Offers | 218 |
| Floor plan | 156 |
| New Construction | 133 |

The Zillow For Sale search does not return pending or under-contract rows with the default parameters. The parameter `propertyStatus` can probably change this. This was not tested. Builder floor plans ("Ready to Build") are not real houses.

## Conclusions

1. Redfin covers nearly all agent (MLS) listings. Keep Redfin as the main source.
2. Zillow adds about 158 active listings: builder spec homes, auctions, FSBO and a few agent listings. A daily Zillow sweep costs about 40 credits (about 1,200 credits each month).
3. A Zillow link (`https://www.zillow.com/homedetails/<zpid>_zpid/`) is available for about 4,488 of the 5,517 Redfin listings.
4. For 457 matched rows, the two prices differ by more than 1 percent. The pipeline must keep the price of each source and show the newer one. A detail request can find which price is newer.
