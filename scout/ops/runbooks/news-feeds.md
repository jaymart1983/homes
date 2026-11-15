# Runbook: news feed (work package NEWS-01)

The worker reads the publisher RSS feeds one time each day. Optionally, it also reads one Google News search
for each region. The Feed view shows the items as tiles at `/feed/news`. News is not a map layer.

Limits:

- The provider `news-publishers` sends 16 requests each day or fewer: one for each enabled feed.
  The table `core.news_feed` refuses a 17th enabled feed.
- The provider `news-google` sends 2 requests each day or fewer: one for each region.
- The code stops at 19 requests each day for both providers together. So the news feed sends fewer than 20.
- The worker follows no redirect and sends no retry. Each request goes through `scout.egress`.
- Both providers and both schedules are off after install.

## Before you start

1. Deploy the release that has the migration `0400_news_01_news_feeds.sql` (see `deploy.md`).
2. Log in to the app as the admin.

## Check the candidate feeds

The migration adds six candidate feeds. Each is off. The research did not verify the feed addresses.

1. Open **Feed > News > Sources** (`/feed/news/sources`).
2. For each candidate feed, open the publisher website in your own browser. Find the RSS or Atom link.
3. Compare the link with the feed URL in the list. If it is different, select **Change** and enter the correct URL.
   - The URL must start with `https://`.
   - Use the final address. The worker follows no redirect.
4. Write the check date in the note of the feed.
5. Select **Turn on** for each feed that you want.

Rules for the feed list:

- A Boise-area feed keeps only the items that name a Boise-area place (Ada County: Boise, Meridian, Eagle,
  Kuna, Garden City, Star). This applies to each Idaho feed.
- A Utah feed with the area filter on keeps only the items that name a place of Salt Lake County or Lehi.
  Turn the area filter off for a publisher that covers only the Salt Lake area.
- Place terms replace the default terms. Write them with commas, for example `Boise, Barber Valley`.
- A feed URL on a listing portal (Zillow, Redfin, Realtor.com, Homes.com, Trulia) is refused.

## Enable the daily read

1. Open the Jobs page of the app as the admin.
2. Enable the provider `news-publishers`. Do not change the gap (2000 ms) or the daily budget (16).
3. Enable the schedule `news.publishers`. The interval is 1 day.
4. Start one run by hand. Or wait for the scheduler.

## Optional: Google News

An automated read of Google News RSS can conflict with the terms of that site. Decide before you enable it.

1. Read the Google terms at `https://policies.google.com/terms`.
2. If you accept the risk, enable the provider `news-google` on the Jobs page.
   Do not change the daily budget (2).
3. Enable the schedule `news.google`. The interval is 1 day.
4. Google News rows expire after 30 days. Each Google run and each publisher run removes the expired rows first.
   The rows thus expire also when the Google News provider is off.
5. When a publisher feed has the same story, the publisher row wins. The tile then links to the publisher.

## Check the first run

1. On the Jobs page, find the last run of the source `news-rss`. The outcome must be `ok`.
2. The run must show one request for each enabled feed.
3. On **Feed > News > Sources**, each enabled feed must show `ok` with a count of items.
4. Open **Feed > News**. Select **Boise area**. Each tile must be about a Boise-area place.
5. In the explorer, run this query. The result must be 19 or less on each day:

   ```sql
   SELECT (at AT TIME ZONE 'America/Denver')::date AS day, count(*)
     FROM jobs.request_log
    WHERE provider_key IN ('news-publishers', 'news-google')
    GROUP BY 1 ORDER BY 1 DESC;
   ```

## When a feed or a run fails

- Feed status `redirect`: the feed moved. The error text shows the new address with no query string.
  Change the feed URL to the new address.
- Feed status `http_error` or `network_error`: the site was down. The next daily run tries again.
  Turn the feed off when the error stays for a week.
- Feed status `parse_error`: the address is not an RSS or Atom feed, or the feed has a DOCTYPE.
  Find the correct feed address.
- Feed status `denied`: the egress rules refused the address. Check the URL.
- Feed status `http_error` with HTTP 403 or 429: the publisher blocked the read. The run keeps the items of the
  feeds that it read before the block. The worker pauses the provider for 1 hour and reads this feed last in the next runs.
  Turn the feed off when the block stays.
- Feed status `skipped_limit`: the daily request limit stopped the read. Do not raise the limit.
- Run outcome `budget`: the news providers sent their requests for today. The next daily run continues.
- Run outcome `blocked`: a provider is off or paused. An HTTP 403 or 429 pauses the provider for 1 hour.
  After 3 blocks in sequence, the worker disables the provider. Find the feed that gives the block and turn it off.
  Then enable the provider again.

## What the tiles show

- Title, publisher, age, category and region. The summary is plain text.
- No tile shows a remote image. The E-7 image policy permits only the app and `img.scoutguide.net`.
- Each link passes the URL scheme check three times (worker, API, web app). Only http and https links open.
- **Hide** removes a tile for both persons. **Show hidden tiles** lists them. **Show again** restores a tile.
