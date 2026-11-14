# Research: full mailboxes on scoutguide.net and a reliable mail path for the app

Date: 2026-11-14.
Topic: email for the Scout Guide rebuild.
Scope: analysis and plan only. This report changes no code and no DNS record.

Method:

- I read `mail-worker/worker.js`, `scout/backend/app/services/mail.py` and `scout/backend/app/routers/mail.py` fully.
- I read the code analysis report `docs/rebuild/code/mail.md` and section 8 of `docs/rebuild/research/listing-apis.md`.
- I read vendor price pages, vendor documentation and vendor help pages. Section 17 lists each URL.
- The web search tool reached its session limit during this task. After that point I read vendor pages directly. Section 16 lists the items that I could not verify.
- I did not read `.env` or `CREDENTIALS.local.txt`. I did not use SSH. I did not query the DNS records of the owner's domains.

Each price is in USD. Each price is a list price from the date above. Tax is not included.

---

## 1. Summary

1. **The current mail feature is not a mailbox.** It is a custom mail client on three Cloudflare products. No phone mail app can connect to it.
2. **Full mailboxes cost money. The cost is small.** The smallest price that I found is 10 USD each year for the full account (about 0.83 USD each month).
3. **The free design does not give mailboxes.** Cloudflare Email Routing only forwards mail. Google says that Gmail stops "Send as" for third-party addresses in January 2027.
4. **A mail server at home is not viable.** It needs port 25, a clean static IP address and reverse DNS. It also adds a container.
5. **One domain name can have one mail provider.** The MX records of `scoutguide.net` must point to the mailbox provider. Cloudflare Email Routing must stop on that name.
6. **Recommendation:** Purelymail, one account, four mailboxes. Two mailboxes are for the two persons. Two mailboxes are for the app. The app uses IMAP to read and SMTP submission to send. This design adds no container and no second mail vendor.
7. **Fallback:** Fastmail Duo at 8 USD each month (yearly payment). Select it if the addresses become the primary personal addresses or if instant push on the iPhone is necessary.
8. **The mail client inside the Scout app is not necessary.** Remove it. Remove the Worker, the D1 store and the direct SMTP path.

Cost of the recommended design: about 0.83 USD each month. Cloudflare DNS stays free. The owner already owns the domain.

---

## 2. Question 1: the current mail code

### 2.1 How it works now

```
Inbound   sender -> Cloudflare Email Routing -> Worker email() -> D1 table "messages"
Read      SPA -> backend /mail/* -> Cloudflare REST API -> D1
Send A    backend -> Resend API -> recipient
Send B    backend -> SMTP port 25 from the home IP address -> recipient mail server
```

### 2.2 Parts that make it unreliable

| # | Part | Location | Problem |
|---|---|---|---|
| 1 | Message store | `worker.js:13-18` | The Worker reads the raw message as text. It truncates the raw message at 1,000,000 characters. A large message or a non-UTF-8 message is stored in a damaged form. |
| 2 | No error path | `worker.js:15-18` | The D1 insert has no `try` block and no backup forward. If the insert fails, the handler throws. The Cloudflare page that I read does not state the result of an uncaught error. The message may be lost. |
| 3 | Hand-written MIME code | `worker.js:121-157` | The extractor reads one header line for the boundary. It does not read nested parts. It decodes quoted-printable text one byte at a time. The code analysis report reproduced wrong output for common mail. |
| 4 | Cloud administration API as a database | `mail.py:38-51` | Each read is one HTTPS call to the Cloudflare REST API. The code has no status check and no retry. |
| 5 | Work inside each read | `mail.py:64`, `mail.py:225`, `mail.py:204-206` | Each list call first runs `classify_unfiled()`. That call can read up to 100 full raw messages. One error stops the folder list and the message list. |
| 6 | Polling | `app.js:1983`, `app.js:2488` | The Mail tab refreshes each 7 seconds. The badge refreshes each 60 seconds. This load goes to the Cloudflare REST API. |
| 7 | Silent second send path | `mail.py:336-345`, `mail.py:411-428` | If the code cannot read the Resend key and a DKIM key exists, the code sends by SMTP on port 25 from the home server. No log line reports the change. |
| 8 | Direct SMTP from home | `mail.py:374-400` | The home IP address connects to recipient mail servers. TLS certificate checks are off (`mail.py:385-386`). This path can harm the home IP reputation. |
| 9 | Sent copy | `mail.py:430-438` | The copy to the Sent folder ignores each error. The copy has no raw message. |
| 10 | Hidden failures | `routers/mail.py:65-72` | The unread route returns 0 for each error. A store failure looks the same as "no new mail". |
| 11 | No schema in the repository | `worker.js:15-18`, `mail.py:204-230` | The Worker writes 6 columns. The backend uses 6 more columns and a `folders` table. No file creates them. |
| 12 | Two domain names | `worker.js:2-4`, `mail.py:29` | The Worker text names `iamjason.net`. The backend default sender is `jason@scoutguide.net`. The repository does not show which Worker code is live. |

### 2.3 Parts that make it hard to use

- No IMAP and no SMTP submission. A phone mail app cannot connect.
- One shared mailbox for all users (`mail.py:227-230`). The `seen` flag is global.
- One sender address for all users (`mail.py:29`, `mail.py:357`).
- Plain text only. One recipient. No Cc, no attachment, no reply headers (`mail.py:414-416`, `routers/mail.py:13-16`).
- No attachment view. No search. No paging. The list returns at most 300 rows by default (`routers/mail.py:59`).
- No notification for new mail.
- A second web inbox on the Worker stores the password in a cookie (`worker.js:28`). It has no rate limit.

The code analysis report `docs/rebuild/code/mail.md` gives the full defect list and the tests.

---

## 3. Question 2: designs that give full mailboxes for two persons

"Full mailbox" here means: the provider stores the mail, and a phone mail app can read and send with standard protocols.

| Design | Full mailbox | Phone mail app | New container | Verdict |
|---|---|---|---|---|
| A. Hosted mailbox provider. MX records point to the provider. | Yes | Yes. IMAP and SMTP submission, or the provider app. | No | **Viable. Recommended class.** |
| B. Office suite (Google Workspace, Microsoft 365). | Yes | Yes. Gmail app or Outlook app. | No | Viable. Costs more. |
| C. Apple iCloud+ Custom Email Domain. | Yes | Yes on iPhone. IMAP on Android with an app-specific password. | No | Possible. Apple accounts are necessary. |
| D. Mail server at home (Stalwart, Mailcow, docker-mailserver). | Yes in theory | Yes | Yes, 1 or more | Not viable. See section 6. |
| E. Forward only (Cloudflare Email Routing to Gmail). | No | Only as part of the Gmail account | No | Does not satisfy the owner decision. See section 5. |
| F. Current design (Worker, D1, custom client). | No | No | No | Remove. |

Only designs A, B and C give what the owner asked for.

---

## 4. Question 3: hosted mailbox providers

### 4.1 Price for two mailboxes

| Provider | Plan for two persons | List price | Each month (calculated) | Source |
|---|---|---|---|---|
| Purelymail | Simple plan. One account. The price page states no hard limit on users or custom domains. | 10 USD each year | 0.83 USD | purelymail.com/pricing |
| iCloud+ | 50 GB plan. Custom Email Domain is in each iCloud+ plan. Share by Family Sharing. | 0.99 USD each month | 0.99 USD | support.apple.com/en-us/108047 |
| Migadu | Micro. Price is for the account, not for each mailbox. | 19 USD each year | 1.58 USD | migadu.com/pricing |
| Zoho Mail | Mail Lite 5 GB, two users, yearly payment only. | 1 USD for each user each month | 2.00 USD | zoho.com/mail/zohomail-pricing.html |
| MXroute | Small, 10 GB, unlimited domains and accounts. | 59 USD each year | 4.92 USD | mxroute.com |
| Migadu | Mini. | 90 USD each year, or 9 USD each month | 7.50 USD | migadu.com/pricing |
| Proton | Two Mail Plus accounts. 47.88 USD each year for each account after the first year. | 95.76 USD each year | 7.98 USD | proton.me/mail/pricing |
| Fastmail | Duo, 2 users, 60 GB for each user. | 96 USD each year, or 10 USD each month | 8.00 USD | fastmail.com/pricing |
| Microsoft 365 | Business Basic, two users. 7 USD since 2026-07-01. | 7 USD for each user each month | 14.00 USD | microsoft.com licensing news page |
| Google Workspace | Business Starter, two users, 1-year commitment. | 7 USD for each user each month | 14.00 USD | workspace.google.com/pricing |

Notes:

- No option exceeds the 50 USD monthly budget.
- The owner decision says "keep all other costs near zero". The options at 7.50 USD and above do not satisfy that. I flag them: Migadu Mini, Proton, Fastmail, Microsoft 365, Google Workspace.
- Google Workspace Flexible (no commitment): third-party pages give 8.40 USD for each user. The Google page that I read showed 7.00 USD for the two payment types. I did not resolve this difference.
- Microsoft Exchange Online Plan 1: third-party pages give 4 USD for each user each month. I did not confirm this at the Microsoft site.
- Proton Duo: third-party pages give 179.88 USD each year. The Proton page that I read does not list the Duo price.
- Zoho has a free plan for up to 5 users. Zoho says that IMAP is not available for new Free plan users. Zoho says that the free plan is available only in selected data centers. It does not satisfy the phone mail app requirement.
- Fastmail Basic (3 USD for each user) has no custom domain and no IMAP. It is not an option.
- The Purelymail owner said in March 2025 that he has no immediate plan to change the price. Third-party pages report a planned billing redesign. The price may change.

### 4.2 IMAP and SMTP

| Provider | IMAP for a phone mail app | SMTP submission | Note |
|---|---|---|---|
| Purelymail | Yes. `imap.purelymail.com:993` | Yes. `smtp.purelymail.com:465` (or 587) | App passwords exist. IMAP IDLE is supported. |
| Migadu | Yes. `imap.migadu.com:993` | Yes. `smtp.migadu.com:465` | Plain password over TLS. |
| MXroute | Yes | Yes | The vendor page lists SMTP, IMAP and POP3 access on each plan. |
| Zoho Mail (paid) | Yes. `imappro.zoho.com:993` | Not checked | New Free plan users have no IMAP. |
| Fastmail (Duo, Individual, Family, Standard, Professional) | Yes. `imap.fastmail.com:993` | Yes. `smtp.fastmail.com:465` | An app password is mandatory. JMAP is also available. |
| iCloud+ | Yes. `imap.mail.me.com:993` | Yes. `smtp.mail.me.com:587` | An app-specific password is mandatory. No POP. |
| Proton | **No on a phone.** IMAP and SMTP work only through Proton Mail Bridge. Bridge runs on macOS, Windows and Linux, not on mobile devices. | Only business plans have SMTP submission. | The Proton phone app works. A generic phone mail app does not. |
| Google Workspace | Yes | Yes | Since 2025-03-14 a legacy password does not work. Use OAuth or an app password. |
| Microsoft 365 | Yes, with OAuth only | Yes. Microsoft plans to retire Basic authentication for SMTP AUTH. | Basic authentication for IMAP and POP is disabled in all tenants. Code must use OAuth 2.0. |

Push on the iPhone Mail app:

- Purelymail says that Apple broke IMAP IDLE in the default iOS mail app. Purelymail recommends polling or a different app. With polling, new mail shows after a delay. Third-party pages give 15 minutes as the shortest fetch interval.
- Fastmail announced push for the iOS Mail app on 2015-07-17. One 2025 news report said that push had problems on iOS 18.3.2 for iCloud and Fastmail. I did not find a current status.
- Fastmail also has its own phone app with push.
- iCloud+ mail has push in the iPhone Mail app (general knowledge, not checked in this session).

### 4.3 Alias rules

| Provider | Alias rules | Source |
|---|---|---|
| Purelymail | No hard limit on users. Custom routing rules. Catch-all is supported. The features page lists automatic aliases as not supported at this time. A routing rule or a second user gives the same result. | Features page, Users page |
| Migadu | No limit on the number of addresses. Aliases, pattern rewrites, identities and catch-all. | Pricing page, guides, API page |
| MXroute | Unlimited accounts. I did not find the alias rules on the vendor page. | mxroute.com |
| Zoho Mail | Not checked. | - |
| Fastmail | 600 aliases plus 15 for each user. 100 domains plus 1 for each user. Catch-all is supported. | Account limits page, domains page |
| iCloud+ | Up to 5 domains. Up to 10 addresses for each domain. Share with up to 5 other persons. The page does not mention catch-all. | support.apple.com/en-us/102540 |
| Proton | Mail Plus: 10 addresses, 1 custom domain. Unlimited: 15 addresses, 3 domains. | proton.me/mail/pricing |
| Google Workspace | Not checked. | - |
| Microsoft 365 | Not checked. | - |

### 4.4 API and webhook support

| Provider | API | Inbound webhook |
|---|---|---|
| Purelymail | An API page exists (Swagger UI). The fetch tool could not read the endpoint list. I did not verify the functions. | Not found. |
| Migadu | Administration API, which Migadu labels as an early beta: mailboxes, identities, aliases, rewrites, forwardings. No endpoint reads message content. | Not found. |
| MXroute | Not found. | Not found. |
| Zoho Mail | Not checked. | Not checked. |
| Fastmail | JMAP API with bearer tokens. A token can be read-only. Scopes: Email, Email submission, Contacts, Masked Email. The help page also lists three MCP token levels: read data, change data and send mail. | Not found. |
| iCloud+ | Not found. | Not found. |
| Proton | Not found for mail. Bridge is the access method. | Not found. |
| Google Workspace | Gmail API (general knowledge, not checked in this session). | Not checked. |
| Microsoft 365 | Microsoft Graph API. The Microsoft page names it as the alternative to SMTP AUTH. | Not checked. |

No low-cost mailbox provider in this list documents an inbound webhook. IMAP is the common read method. See section 8.

### 4.5 Operations record of the two primary candidates

**Purelymail**

- The founder sold the company to Kevin Ryan. The announcement date is 2025-03-06. The company announced new team members on 2026-02-04.
- The status page lists six notices from 2025-11 to 2026-10:
  - 2025-11-05: rate limits at Gmail and slow IMAP.
  - 2025-11-23: failure of a cloud server instance.
  - 2025-12-06: a database migration that was not planned.
  - 2026-08-24: short database maintenance.
  - 2026-09-13: delays for inbound mail from Gmail.
  - 2026-10-09: notice of planned maintenance.
- I did not read the duration of each incident.
- Trustpilot has complaints from October 2026 about blocked mail and slow support. I could not verify them.
- The company policy page gives no formal uptime statement.

**Fastmail**

- The account limits page says that Fastmail is not a service for bulk mail. The limit is 8,000 sent messages each day for each user on Duo.
- I did not find a Fastmail incident list in this session.

---

## 5. Question 4: the free design (Cloudflare Email Routing plus Gmail)

Design: Cloudflare Email Routing forwards `name@scoutguide.net` to a Gmail account. Gmail "Send mail as" sends with the custom address through an SMTP relay.

Limits:

1. **It is not a mailbox.** Mail goes into the personal Gmail inbox. No separate mailbox exists on `scoutguide.net`. This conflicts with the owner decision.
2. **"Send as" ends.** The Google help page says: "Starting January 2027, Gmail will no longer support the 'Send as' feature" for third-party email addresses. The page gives `@yahoo.com` and `@outlook.com` as examples. The page says that Google Workspace aliases and other Gmail addresses are not affected. Third-party pages say that custom-domain addresses hosted outside Google are in scope. I did not find a Google sentence that names custom domains.
3. **Replies show the Gmail address.** Cloudflare says that replies come from the destination address, not from the custom address. "Send as" was the method that hid this.
4. **DMARC does not align with the Gmail relay.** One 2026 test report says that mail through `smtp.gmail.com` has a `gmail.com` envelope sender and a `gmail.com` DKIM signature. Then DMARC for `scoutguide.net` cannot pass. The DMARC policy must stay at `p=none`.
5. **A second relay removes the "free and simple" property.** A relay that signs with the custom domain is one more account and one more set of DNS records.
6. **Forwarding can fail.** Cloudflare says that a restrictive DMARC policy at the sender can stop the delivery of forwarded mail. Cloudflare rejects inbound mail that fails SPF and DKIM.
7. **Size and count limits.** 25 MiB for one message. 200 rules for each domain. 200 destination addresses for each account.
8. **Catch-all works only on the apex domain.**
9. **Non-delivery reports are not forwarded** to the original sender.
10. **The app cannot read the mail in a clean way.** The app needs access to a personal Gmail account, or the Worker and D1 chain that fails now.

Positive facts: Email Routing is free with unlimited inbound mail on Workers Free and Workers Paid. Forwarding into Gmail is not affected by the January 2027 change.

Verdict: the free design is a forwarder. It is acceptable for a throwaway address. It does not give full mailboxes, and its send function ends in January 2027.

---

## 6. Question 5: a mail server at home

Verdict: **not viable** for this system.

| Factor | Fact | Source |
|---|---|---|
| Port 25 inbound and outbound | Stalwart requires a static public IP address and an open port 25 for inbound and outbound traffic. Comcast says that it does not support port 25 for residential customers. I do not know the owner's internet provider. | stalw.art Docker install page, Xfinity support page |
| Home IP reputation | The Spamhaus PBL lists end-user IP ranges. Spamhaus says that these addresses should not deliver mail directly to recipient servers. The list covers about 40% of routable IPv4 space. | spamhaus.org PBL page |
| Reverse DNS | Google requires valid forward and reverse DNS records for sending IP addresses. A home customer usually cannot set the reverse record (general knowledge). | Google sender guidelines |
| Public exposure | The MX record must publish the home IP address. Port 25 must be open to the internet. The current design hides the home IP address behind a Cloudflare Tunnel. For public TCP, the Cloudflare page refers to Spectrum, not to Tunnel. | Cloudflare Tunnel use-cases page |
| Outbound relay | Mail from a home IP address needs an external relay to be accepted. That relay is a paid or limited service. Then the "free" benefit is gone. | Follows from the PBL and reverse DNS facts |
| Additional container | Stalwart is one container. Mailcow needs a minimum of 6 GiB RAM plus 1 GiB swap. Its page lists 10 inbound ports. I did not check the docker-mailserver requirements. | mailcow prerequisites page, Stalwart page |
| Availability | Mail delivery depends on the home server and the home connection. The server also runs Plex and four other media tools. | Context of this task |

Conflicts with the constraints:

- The owner prefers three containers. A mail server is a fourth container.
- The home IP address must not get a bad reputation. A mail server makes the home IP address a public mail sender.
- The owner wants a less complicated system. A mail server needs spam filtering, certificates, backups and blocklist checks.

---

## 7. Question 6: how the app must send its alert mail

Rule for each option: the app sends by authenticated submission to a provider. The app never connects to a recipient mail server. Remove `_deliver()` and `_build_signed()` (`mail.py:348-400`).

Volume (estimate, no measurement): fewer than 20 alert messages each day. The recipients are the two persons.

| Option | Cost | Limits | DNS work | Fit |
|---|---|---|---|---|
| **SMTP submission at the mailbox provider** | 0 USD more | Purelymail: I did not find a stated send limit. One third-party review reports about 3,000 external messages each day. Fastmail Duo: 8,000 each day. Migadu Micro: 20 each day for the full account. | None. The mailbox DNS records already cover it. | **Best for this app.** One vendor. The mail stays inside one provider when the recipient is on the same domain. |
| Resend | 0 USD on the free plan | 3,000 each month. 100 each day. 3 domains. | MX and SPF on a `send` subdomain. DKIM at `resend._domainkey`. | Good. The current code already calls this API (`mail.py:411-419`). One more vendor. |
| Cloudflare Email Service | 0 USD for sends to verified destination addresses, on Workers Free and Workers Paid. Other recipients need Workers Paid: 3,000 each month included, then 0.35 USD for 1,000. | The send function is in beta. Cloudflare says that a new account starts with a low daily quota. It gives no number. | Cloudflare adds records on a `cf-bounce` subdomain and a `_dmarc` TXT record. Cloudflare DNS is mandatory. | Possible. REST API and SMTP on port 465 exist. Beta status is a risk. |
| Postmark | 0 USD for 100 each month. Then 15 USD each month for 10,000. | The free plan permits no overage. | Not checked. | Weak. 100 each month is too small. 15 USD is not near zero. |
| Amazon SES | 0.10 USD for 1,000 messages | An AWS account is necessary. | Not checked. | Weak. Low price, but one more cloud account for fewer than 20 messages each day. |

Recommendation:

1. Create a dedicated mailbox `scout@scoutguide.net` at the mailbox provider.
2. Send with SMTP submission on port 465 with an app password for that mailbox only.
3. Keep a send log table in Postgres: recipient, subject, status, provider reply, time.
4. Retry a temporary failure with a delay. Do not select a second send path automatically.
5. Keep the Resend API call as a documented manual fallback, not as an automatic one.

Reasons:

- The app then holds no credential for a personal mailbox.
- App mail and personal mail use one DKIM configuration. The volume is too small to harm the domain reputation (estimate).
- The home server only makes one outbound TLS connection to the provider. This does not expose the home IP address to recipient servers. Spamhaus says that authenticated submission is the correct method for end-user IP addresses.

Note: push notifications can replace most alert mail. That decision belongs to the mobile app topic.

---

## 8. Question 7: how the app reads listing alert emails

Source mail: saved-search alert emails from Zillow, Redfin and Realtor.com. `docs/rebuild/research/listing-apis.md` section 8 gives their limits.

Volume (estimate, no measurement): 20 to 150 messages each day for the two areas.

| Method | How | Good | Bad |
|---|---|---|---|
| **IMAP on a dedicated mailbox** | The backend connects to the provider on port 993. It reads unseen messages in `alerts@scoutguide.net`. It moves each processed message to a folder. | Works at each provider in section 4 except Proton. No public endpoint. Mail waits at the provider when the home server is down. The Python standard library has an IMAP client and a MIME parser. | Polling adds a delay of some minutes. IMAP IDLE removes the delay but needs a long-lived connection. |
| JMAP | The backend calls the Fastmail JMAP API with a bearer token. | Clean JSON API. A token can be read-only. | Only Fastmail in this list. A token covers the full mailbox of one user. Fastmail Duo has no free third mailbox. |
| Inbound webhook | A mail service receives the message and sends an HTTP POST to the app. Examples: a Cloudflare Email Worker, Resend inbound, Postmark inbound. | Near real time. | Needs a public HTTPS endpoint, a signature check and a retry design for the time when the home server is down. Needs MX records on a subdomain or a vendor address. Resend inbound is in the free plan. Postmark inbound is in the Pro plan at 16.50 USD each month. The current Worker chain is this pattern, and it is the unreliable part now. |

Recommendation: **IMAP on a dedicated mailbox.**

Design rules:

1. Use one mailbox only for alerts: `alerts@scoutguide.net`. Register this address at Zillow, Redfin and Realtor.com.
2. Use an app password for that mailbox only. Store it in the encrypted secret store.
3. Poll each 5 minutes from the scheduler in the backend. No new container.
4. Store the raw message bytes in Postgres before the parse step. Use `Message-ID` as the duplicate key.
5. Parse with the Python `email` package and `policy.default`. The function `_parse_raw()` at `mail.py:235-259` already does this correctly.
6. Write one parser for each sender. Record a parse failure as a row with a status, not as a lost message.
7. **Do not open the links in the email from the server.** The links are tracking links. A request from the home server is portal traffic from the home IP address again.
8. Geocode the address text. An alert email has no coordinates.
9. Move a processed message to a `Processed` folder. Delete it after 30 days.

This path also satisfies target 2 (database centric). The mail becomes rows in the central database. The raw data explorer can show them.

---

## 9. Question 8: a mailbox provider and Cloudflare Email Routing on one domain

Short answer: **not on the same name.** A subdomain can use a second mail service.

The MX record limit:

- MX records belong to one DNS name. All mail for `@scoutguide.net` goes to the hosts in the MX set of `scoutguide.net`.
- A sending server tries the host with the lowest preference number first. It tries the other hosts only when the first host fails.
- If the MX set mixes two providers, each provider receives mail for mailboxes that it does not know. That provider rejects the mail.
- Cloudflare enforces this. Email Routing onboarding fails with error 2008 when MX records of a different provider exist. After onboarding, Cloudflare locks its MX, SPF and DKIM records.

The subdomain method:

- A subdomain such as `in.scoutguide.net` has its own MX set. The apex domain uses the mailbox provider. The subdomain uses the second service.
- Cloudflare documents subdomains for Email Routing under **Settings > Subdomains** of a zone that already uses Email Routing.
- One GitHub issue from 2026-11-01 reports the subdomain-only case with a foreign MX at the apex. The report says:
  - The dashboard does not offer it. Only the API does.
  - The API call also created an apex SPF record and a locked `cf2024-1._domainkey` record.
  - The zone status showed a configuration error, and the subdomain worked.
- That report is one user report, not Cloudflare documentation.
- A catch-all rule works only on the apex domain. A subdomain needs one literal rule for each address.
- Other services use the same method. Resend recommends a subdomain for sending. Resend inbound uses an MX record on the receiving name.

Result for the rebuild: the recommended design needs no second service. Cloudflare Email Routing stops on `scoutguide.net`. Cloudflare stays the DNS host.

---

## 10. Question 9: DNS records for scoutguide.net

### 10.1 Records for the recommended design (Purelymail)

| Type | Name | Value | Note |
|---|---|---|---|
| MX | `@` | `mailserver.purelymail.com` | Priority 50. The only MX record on the apex. |
| TXT | `@` | `v=spf1 include:_spf.purelymail.com ~all` | SPF. Only one SPF record can exist on a name. |
| TXT | `@` | Ownership proof value from the Purelymail portal | The value is different for each account. |
| CNAME | `purelymail1._domainkey` | `key1.dkimroot.purelymail.com` | DKIM. DNS only. |
| CNAME | `purelymail2._domainkey` | `key2.dkimroot.purelymail.com` | DKIM. DNS only. |
| CNAME | `purelymail3._domainkey` | `key3.dkimroot.purelymail.com` | DKIM. DNS only. |
| CNAME | `_dmarc` | `dmarcroot.purelymail.com` | DMARC. DNS only. |

Notes:

- In Cloudflare, set each CNAME to "DNS only". Purelymail states this for the DKIM and DMARC records.
- On 2026-11-14 the public record at `dmarcroot.purelymail.com` was `v=DMARC1; p=reject; ruf=mailto:dmarc@purelymail.com`. With this policy, each sender for the domain must pass aligned SPF or aligned DKIM.
- Alternative for DMARC: a TXT record that the owner controls, for example `v=DMARC1; p=quarantine; rua=mailto:dmarc@scoutguide.net`. Then the reports go to the owner. A name cannot have a CNAME record and a TXT record together.

### 10.2 Records to remove

I did not query the live DNS. Check for these records and remove each one that exists:

| Record | Origin |
|---|---|
| MX `route1.mx.cloudflare.net`, `route2.mx.cloudflare.net`, `route3.mx.cloudflare.net` | Cloudflare Email Routing. Disable Email Routing first, because the records are locked. |
| SPF text with `include:_spf.mx.cloudflare.net` | Cloudflare Email Routing. |
| TXT `cf2024-1._domainkey` | Cloudflare Email Routing DKIM. |
| TXT `scout._domainkey` | Direct SMTP path in the current code (`mail.py:322-323`). Delete the private key also. |
| MX and TXT on `send`, TXT `resend._domainkey` | Resend. Remove them only if the app stops using Resend. |
| A home IP address in an SPF record | Direct SMTP path. Must not remain. |

### 10.3 Records for the fallback design (Fastmail)

| Type | Name | Value |
|---|---|---|
| MX | `@` | `in1-smtp.messagingengine.com`, priority 10 |
| MX | `@` | `in2-smtp.messagingengine.com`, priority 20 |
| TXT | `@` | `v=spf1 include:spf.messagingengine.com ?all` |
| CNAME | `fm1._domainkey` | `fm1.scoutguide.net.dkim.fmhosted.com` |
| CNAME | `fm2._domainkey` | `fm2.scoutguide.net.dkim.fmhosted.com` |
| CNAME | `fm3._domainkey` | `fm3.scoutguide.net.dkim.fmhosted.com` |
| TXT | `_dmarc` | `v=DMARC1; p=none;` (Fastmail example. Make the policy stricter after tests.) |

Fastmail also lists optional SRV records for automatic client setup.

### 10.4 Records that do not change

- The Cloudflare Tunnel record for `app.scoutguide.net`.
- Each web record. Mail records and web records are independent.

---

## 11. Question 10: is the mail client inside the Scout app still necessary?

**No.**

- A phone mail app gives push or fetch, search, attachments, threads and offline use. The in-app client has none of these.
- Purelymail gives a web mail client (Roundcube). Fastmail gives a web client and phone apps.
- An in-app client must be built three times: web, Android and iPhone. This conflicts with the aim to simplify.
- The in-app client is also a second door to personal mail. Personal mail can hold password-reset links.

Remove:

- `mail-worker/worker.js`, the D1 database and the web inbox host.
- `scout/backend/app/routers/mail.py` and the mail tab in the SPA.
- The D1 access code, the folder code, the spam filter and the direct SMTP code in `mail.py`.
- The packages `dkimpy` and `dnspython`, if no other code uses them.
- The variables `CF_D1_DATABASE_ID`, `DKIM_PRIVATE_KEY_B64`, `DKIM_SELECTOR`, `DKIM_DOMAIN`.

Keep, in a new small form:

- One send function for alert mail with a send log (section 7).
- One ingest job for the alerts mailbox (section 8).
- The MIME parse function `_parse_raw()`.
- A view of the parsed alert rows in the raw data explorer. This view shows listing data, not a mail client.

Export the old mail from D1 before the removal, if the owner wants it. The code analysis report gives the steps.

---

## 12. Question 11: does email cost money?

**Yes, for full mailboxes. The amount is small.**

| Item | Cost |
|---|---|
| The domain `scoutguide.net` | Already paid by the owner. |
| Cloudflare DNS | Free. |
| Cloudflare Email Routing (forward only) | Free. It is not a mailbox. |
| Full mailboxes, smallest price found | Purelymail: 10 USD each year for the account. About 0.83 USD each month. |
| Full mailboxes, low price with daily limits | Migadu Micro: 19 USD each year. About 1.58 USD each month. 200 inbound and 20 outbound messages each day. |
| Full mailboxes, established provider with push | Fastmail Duo: 96 USD each year. 8 USD each month. |
| App alert mail | 0 USD more through the mailbox provider. 0 USD on the Resend free plan. |
| App reads the alerts mailbox by IMAP | 0 USD more. |

Smallest reliable monthly cost: **about 0.83 USD** with Purelymail, with the operations record in section 4.5 as the known risk.
If that risk is not acceptable, the cost is **8 USD each month** with Fastmail Duo.

I found no free option that gives full mailboxes on a custom domain with IMAP. The Zoho free plan has no IMAP for new users. The Cloudflare and Gmail design is a forwarder and loses "Send as" in January 2027.

This report does not cover map tiles.

---

## 13. Question 12: recommendation

### 13.1 Recommended design

**Purelymail, one account, the domain `scoutguide.net`, four mailboxes.**

| Mailbox | User | Access |
|---|---|---|
| `jason@scoutguide.net` (example name) | Owner | Phone mail app by IMAP and SMTP. Web mail. |
| Wife's address (name not decided) | Wife | iPhone Mail app by IMAP and SMTP. Web mail. |
| `alerts@scoutguide.net` | The app only | The backend reads it by IMAP. Listing portals send to it. |
| `scout@scoutguide.net` | The app only | The backend sends alert mail by SMTP submission. |

```
Portals  -> alerts@scoutguide.net (Purelymail) -> backend IMAP poll -> Postgres
Backend  -> SMTP 465 as scout@scoutguide.net (Purelymail) -> the two persons
Persons  -> phone mail app <-> Purelymail (IMAP 993, SMTP 465)
```

Why this design:

1. It gives full mailboxes that work in a phone mail app. This is the owner decision.
2. It adds no container. The backend container gets two small functions.
3. It removes four parts: the Worker, D1, the Resend dependency and the direct SMTP path.
4. It uses one mail vendor for mailboxes, alert mail and alert ingest.
5. The app never holds a credential for a personal mailbox. The price does not depend on the number of mailboxes.
6. It never sends mail from the home IP address to a recipient server.
7. The cost is about 0.83 USD each month.
8. It uses only standard protocols. A later move to a different provider is an MX change and an IMAP copy.

Known weak points:

- Purelymail is a small company with a recent owner change and six status notices in 12 months (section 4.5).
- The iPhone Mail app does not get instant push from a generic IMAP account. New mail shows after a fetch delay.
- I could not verify the Purelymail send limit and the API functions at the vendor site.

Controls for the weak points:

- Keep the old Gmail addresses as the recovery addresses for important accounts until the new mailboxes prove reliable.
- Enable two-factor authentication on each personal mailbox. Use app passwords in each mail app.
- Test delivery from Gmail and to Gmail for two weeks before the couple moves important accounts.
- Record the DNS records in the repository. Then a provider change is fast.

### 13.2 Fallback design

**Fastmail Duo, 8 USD each month with yearly payment (10 USD with monthly payment).**

Select the fallback if one of these conditions is true:

- The `scoutguide.net` addresses become the primary addresses for a bank, a lender or a title company.
- Instant push on the iPhone is necessary.
- Purelymail has a delivery problem during the two-week test.
- The couple wants Claude or Gemini to read personal mail. Fastmail lists MCP token levels on its API token page.

Changes in the fallback design:

- Duo has exactly two users. A dedicated app mailbox needs the Family plan at 11 USD each month with yearly payment.
- Without a third mailbox, `alerts@` is an alias into the owner's mailbox with a rule that files the mail into one folder. The app reads with a read-only JMAP token or an app password. That credential covers the full mailbox of the owner. This is weaker than the recommended design.
- The app sends alert mail through the Resend free plan, not through a personal mailbox. The current Resend code stays, with a send log and a retry.
- Section 10.3 gives the DNS records.

### 13.3 Options that I do not recommend

| Option | Reason |
|---|---|
| Cloudflare Email Routing plus Gmail | Not a mailbox. "Send as" ends in January 2027. |
| Mail server at home | Port 25, home IP reputation, reverse DNS, fourth container. |
| Proton | No IMAP on a phone. The app cannot read a mailbox without Bridge. |
| Google Workspace, Microsoft 365 | 14 USD each month. Microsoft needs OAuth for IMAP. More than this app needs. |
| Migadu Micro | 20 outbound messages each day for the full account is too tight for two persons plus app alerts (estimate). |
| iCloud+ | Possible for the two persons. Each person needs an Apple account. It gives no clean path for the app mailboxes. |
| Zoho Mail Lite | Possible at 2 USD each month. Price is for each user, so app mailboxes cost more. I did not check its API or alias rules. |
| MXroute | Possible at 59 USD each year. It gives no benefit over Purelymail for this app at six times the price. |

---

## 14. Migration sequence (short form)

1. Record the live DNS records for `scoutguide.net` and `iamjason.net`. Record which domain has Email Routing enabled.
2. Export the D1 messages if the owner wants the old mail. Follow `docs/rebuild/code/mail.md` section 12.
3. Create the Purelymail account. Add the domain. Create the four mailboxes.
4. Add the ownership TXT record and the three DKIM CNAME records. These do not change mail flow.
5. Decrease the TTL of the MX records one day before the change.
6. Disable Email Routing on `scoutguide.net`. Add the Purelymail MX record immediately. Replace the SPF record. Add the DMARC record.
7. Send test mail in the two directions for each mailbox. Test with Gmail and one other provider.
8. Add each personal mailbox to the phone mail app.
9. Change the saved-search alert address at each portal to `alerts@scoutguide.net`.
10. Remove the Worker, its route and its secret. Remove the `scout._domainkey` record and the Resend records that are not in use.
11. Delete the D1 database only after the export is correct.

Step 6 has a short time with no MX record. Sending servers retry later. Do this step at a quiet time.

---

## 15. Open questions for the owner

1. Is Cloudflare Email Routing active on `scoutguide.net`, on `iamjason.net`, or on the two domains? Which Worker code is live?
2. Will the `scoutguide.net` addresses become the primary personal addresses? If yes, select the fallback.
3. Is a fetch delay on the iPhone Mail app acceptable, or is instant push necessary?
4. Which address names are necessary for the two persons?
5. Must the new mailboxes contain the old mail from D1?
6. Does the couple already pay for iCloud+? Then the Apple option costs nothing more for the two personal mailboxes.
7. Must Claude and Gemini read or send personal mail? The target scope does not include this.
8. Must the app send alert mail, or are push notifications sufficient?
9. Does `iamjason.net` also need mailboxes? One Purelymail account can hold the two domains.
10. Will the backend use a proxy or a VPN for outbound traffic? Purelymail says that some VPN providers block the mail ports. The mail connections must go directly to the provider.

---

## 16. Items not verified

- The live MX, SPF, DKIM and DMARC records of the owner's domains.
- The Purelymail send limit. One third-party review gives about 3,000 external messages each day.
- The Purelymail API functions. The page is a Swagger UI that the fetch tool could not read.
- The duration and the effect of each Purelymail status notice.
- The current status of push for the iPhone Mail app with Fastmail.
- The scope of the January 2027 "Send as" change for custom-domain addresses. The Google page gives only `@yahoo.com` and `@outlook.com` as examples.
- The Google Workspace Flexible price, the Proton Duo price and the Exchange Online Plan 1 price. These come from third-party pages.
- The alias rules and the API of Zoho Mail, Google Workspace and Microsoft 365.
- The docker-mailserver requirements.
- Whether Cloudflare Tunnel can carry inbound SMTP. The Cloudflare page that I read refers to Spectrum for public TCP. Community pages say that Tunnel does not carry SMTP.
- Whether Cloudflare Email Sending can onboard a domain whose apex MX records point to a different provider.
- The result at Cloudflare when an Email Worker handler throws.
- The owner's internet provider and its port 25 policy.
- Each volume number in sections 7 and 8. These are estimates.

---

## 17. Sources

Fastmail:

- Prices: https://www.fastmail.com/pricing/
- Account limits: https://www.fastmail.help/hc/en-us/articles/1500000277382-Account-limits
- Developer page (JMAP, IMAP, SMTP): https://www.fastmail.com/dev/
- API tokens and MCP levels: https://www.fastmail.help/hc/en-us/articles/5254602856719-API-tokens
- App passwords: https://www.fastmail.help/hc/en-us/articles/360058752854-App-passwords
- Server names and ports: https://www.fastmail.help/hc/en-us/articles/1500000278342-Server-names-and-ports
- DNS records: https://www.fastmail.help/hc/en-us/articles/360060591153-Manual-DNS-configuration
- Custom domains: https://www.fastmail.com/features/domains/
- Push in iOS Mail, 2015-07-17: https://www.fastmail.com/blog/push-email-now-available-in-ios-mail/
- News report on push problems (third party): https://www.idropnews.com/news/has-push-email-stopped-working-in-apple-mail-its-not-just-you/242282/

Purelymail:

- Prices: https://purelymail.com/pricing
- Advanced prices: https://purelymail.com/advancedpricing
- Features: https://purelymail.com/docs/features
- Users and app passwords: https://purelymail.com/docs/users
- DNS records: https://purelymail.com/docs/domainDocs
- Server names and ports: https://purelymail.com/docs/setup/technical
- Phone setup: https://purelymail.com/docs/setup/phone
- Company policy: https://purelymail.com/docs/companyPolicy
- Status notices: https://news.purelymail.com/status/index.html
- Owner change, 2025-03-06: https://news.purelymail.com/posts/updates/2025-03-06-a-new-chapter.html
- New team members, 2026-02-04: https://news.purelymail.com/posts/updates/2026-02-04-new-team-members.html
- API page (not readable by the fetch tool): https://news.purelymail.com/api/index.html
- Reviews (third party): https://www.trustpilot.com/review/purelymail.com and https://www.frontendhero.dev/blog/purelymail-review/

Other mailbox providers:

- Migadu prices: https://migadu.com/pricing/
- Migadu guides and server names: https://www.migadu.com/guides/
- Migadu API: https://www.migadu.com/api/
- MXroute plans: https://mxroute.com/
- Zoho Mail prices: https://www.zoho.com/mail/zohomail-pricing.html
- Zoho IMAP access: https://www.zoho.com/mail/help/imap-access.html
- Proton prices: https://proton.me/mail/pricing
- Proton IMAP, SMTP and Bridge: https://proton.me/support/imap-smtp-and-pop3-setup
- Proton Duo price (third party): https://costbench.com/software/cybersecurity/proton/
- Apple Custom Email Domain: https://support.apple.com/en-us/102540
- Apple iCloud+ prices: https://support.apple.com/en-us/108047
- Apple iCloud Mail server settings: https://support.apple.com/en-us/102525
- Google Workspace prices: https://workspace.google.com/pricing
- Google Workspace Flexible price (third party): https://www.dragapp.com/blog/google-workspace-pricing/
- Google change from legacy passwords to OAuth: https://knowledge.workspace.google.com/admin/sync/transition-from-less-secure-apps-to-oauth
- Microsoft 365 price change, 2026-07-01: https://www.microsoft.com/en-us/licensing/news/2026-m365-packaging-pricing-updates
- Microsoft Basic authentication deprecation: https://learn.microsoft.com/en-us/exchange/clients-and-mobile-in-exchange-online/deprecation-of-basic-authentication-exchange-online
- Exchange Online Plan 1 price (third party): https://urbanit.com/insights/exchange-online-plan-1-vs-business-basic/

Gmail and the free design:

- Gmail "Send as" notice: https://support.google.com/mail/answer/22370?hl=en
- Gmail changes to third-party account support: https://support.google.com/mail/answer/16604719?hl=en
- Test report on Gmail relay and DMARC (third party): https://kobayaxi.com/en/blog/2026-07-09-cloudflare-gmail-custom-domain-email/
- Coverage of the "Send as" change (third party): https://www.smtp2go.com/blog/gmail-send-mail-as-ending/

Cloudflare:

- Email Service overview: https://developers.cloudflare.com/email-service/
- Email Service prices: https://developers.cloudflare.com/email-service/platform/pricing/
- Email Service limits: https://developers.cloudflare.com/email-service/platform/limits/
- Send emails: https://developers.cloudflare.com/email-service/get-started/send-emails/
- SMTP submission: https://developers.cloudflare.com/email-service/api/send-emails/smtp/
- Destination addresses: https://developers.cloudflare.com/email-service/configuration/email-routing-addresses/
- Email Routing limits: https://developers.cloudflare.com/email-routing/limits/
- Email Routing DNS records and error 2008: https://developers.cloudflare.com/email-routing/setup/email-routing-dns-records/
- Email Routing subdomains: https://developers.cloudflare.com/email-routing/setup/subdomains/
- Email Routing postmaster page: https://developers.cloudflare.com/email-routing/postmaster/
- Email Workers runtime API: https://developers.cloudflare.com/email-routing/email-workers/runtime-api/
- Tunnel use cases: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/use-cases/
- User report on subdomain-only Email Routing, 2026-11-01 (third party): https://github.com/marcusquinn/aidevops/issues/36401

Sending services:

- Resend prices: https://resend.com/pricing
- Resend inbound mail: https://resend.com/docs/dashboard/receiving/introduction
- Resend domains: https://resend.com/docs/dashboard/domains/introduction
- Resend DNS records in Cloudflare: https://resend.com/docs/dashboard/domains/cloudflare
- Postmark prices: https://postmarkapp.com/pricing
- Amazon SES prices: https://aws.amazon.com/ses/pricing/

Mail server at home:

- Spamhaus Policy Blocklist: https://www.spamhaus.org/blocklists/policy-blocklist/
- Google sender guidelines: https://support.google.com/a/answer/81126?hl=en
- Comcast port 25 statement: https://www.xfinity.com/support/articles/email-port-25-no-longer-supported
- Stalwart Docker install: https://stalw.art/docs/install/platform/docker
- mailcow prerequisites: https://docs.mailcow.email/getstarted/prerequisite-system/

Repository files:

- `mail-worker/worker.js`
- `scout/backend/app/services/mail.py`
- `scout/backend/app/routers/mail.py`
- `scout/backend/app/web/app.js` (lines 1976-2192 and 2488, by search)
- `docs/rebuild/code/mail.md`
- `docs/rebuild/research/listing-apis.md` (section 8)

---

## Verification

Date: 2026-11-14.
A second agent checked ten claims of this report. The aim was to prove each claim wrong.

Method:

- I opened each primary source again and read the page text directly.
- I queried the public DNS records of Purelymail. I did not query the owner's domains.
- I read each Purelymail status notice and four other Purelymail news posts.

Limit: the web search tool had no budget left in this session. I ran no search. All evidence comes from vendor pages and from pages that this report names. No independent third-party source supports the verdicts.

### Verdicts

| # | Claim (short form) | Verdict | Evidence |
|---|---|---|---|
| 1 | Purelymail simple plan costs 10 USD each year. The price page states no hard limit on users or custom domains. | Confirmed | https://purelymail.com/pricing |
| 2 | Fastmail Duo: 2 users, custom domains, 8 USD each month with yearly payment (96 USD), 10 USD with monthly payment. Basic at 3 USD has no custom domain. | Confirmed | https://www.fastmail.com/pricing/ |
| 3 | Gmail stops "Send as" for third-party addresses from January 2027. This removes the send half of the free design. | Corrected | https://support.google.com/mail/answer/22370?hl=en |
| 4 | Cloudflare Email Routing onboarding fails with error 2008 when foreign MX records exist. Cloudflare locks its records. One name cannot use Email Routing and a mailbox provider together. | Confirmed | https://developers.cloudflare.com/email-routing/setup/email-routing-dns-records/ |
| 5 | The Spamhaus PBL lists end-user IP ranges (about 40% of routable IPv4 space). Authenticated submission is the correct method. | Confirmed | https://www.spamhaus.org/blocklists/policy-blocklist/ |
| 6 | Stalwart requires a static public IP address and port 25 open in the two directions. | Confirmed | https://stalw.art/docs/install/platform/docker |
| 7 | Proton Mail Bridge is the only IMAP and SMTP path for Proton. It does not run on mobile devices. | Corrected | https://proton.me/support/smtp-submission |
| 8 | The Purelymail status page lists six notices from 2025-11 to 2026-10. | Confirmed | https://news.purelymail.com/status/index.html |
| 9 | Resend free plan: 3,000 messages each month, 100 each day, inbound mail included. | Confirmed | https://resend.com/pricing |
| 10 | Migadu Micro: 19 USD each year, 20 outbound and 200 inbound messages each day for the full account. | Confirmed | https://migadu.com/pricing/ |

Result: 8 confirmed, 2 corrected, 0 refuted, 0 unverifiable.

### Details for each claim

**Claim 1. Confirmed.**

- The price page gives 10 USD each year for simple pricing.
- The page says that no hard limit applies to users, custom domains or storage.
- The page gives one soft limit. An account that uses much more than 10 USD of resources each year may have to change to advanced pricing.
- Advanced rates, from https://purelymail.com/advancedpricing: 4.00 USD account fee each year, 0.56 USD for each GB each year, 0.03 USD for 1,000 received messages, 0.23 USD for 1,000 messages sent to external addresses.
- Estimate: this design uses 6 to 9 USD each year at those rates. The estimate assumes 150 inbound alerts each day and 1 to 5 GB of stored mail. The design stays below the soft limit.

**Claim 2. Confirmed.**

- Duo: 10 USD each month, or 8 USD each month with yearly payment (96 USD for 12 months). Two users. Custom domains and third-party mail apps are in the plan.
- Basic: 3 USD for each user each month with yearly payment, 4 USD with monthly payment. The comparison table marks custom domains and third-party mail apps as not supported on Basic.
- The Fastmail help page for server names also says that Basic has no IMAP or SMTP access: https://www.fastmail.help/hc/en-us/articles/1500000278342-Server-names-and-ports

**Claim 3. Corrected.**

- The quoted sentence is correct. The notice gives `@yahoo.com` and `@outlook.com` as examples. It says that Google Workspace aliases and other Gmail addresses are not affected.
- The second sentence of the claim is an inference. Google does not state that a custom-domain address with an external SMTP server is in scope.
- The same page still lists a work, school or business domain as an address type. It still has a setup step for an SMTP server.
- The linked page about third-party account changes covers Gmailify and POP fetch only. It does not contain the words "Send as": https://support.google.com/mail/answer/16604719?hl=en
- I read one third-party page that states the custom-domain scope (the SMTP2GO blog in section 17). It does not quote Google on this point.
- Correct statement: the end of "Send as" for a custom-domain address is probable, not confirmed.
- Read sections 1, 5, 12 and 13.3 with this correction. The verdict on the free design does not change. The free design gives no mailbox, and that fact alone fails the owner decision.

**Claim 4. Confirmed.**

- The page names error 2008 for a domain that has MX records of a different provider.
- The page says that Email Routing cannot operate with external mail servers on the same name.
- The page says that managed records are locked against edits in the DNS record list.
- Addition: the owner can unlock the MX, SPF and DKIM records of the root domain in the Email Routing settings. The step "disable Email Routing first" in section 14 stays correct.

**Claim 5. Confirmed.**

- The page says that the list has more than 1.4 billion IPv4 addresses, almost 40% of routable IPv4 space.
- The policy text says that a listed address must submit mail with authentication to an SMTP server. That server delivers the mail.

**Claim 6. Confirmed.**

- The Docker page lists a static public IP address, a hostname that resolves to it, port 25 open in the two directions, and control of the DNS zone.
- The requirements page also asks for a reverse DNS record that matches the hostname: https://stalw.art/docs/install/requirements
- Addition: Stalwart permits a relay host for outbound mail when the provider blocks port 25. Inbound mail still needs port 25 and the static address.

**Claim 7. Corrected.**

- Confirmed part: Bridge runs on macOS, Windows and Linux, and not on mobile devices. Source: https://proton.me/support/imap-smtp-and-pop3-setup
- Wrong part: Bridge is not the only SMTP path. Proton has SMTP submission with a token. It needs no Bridge. It is send-only.
- The SMTP submission page says that the function is available for all paid Proton Mail plans with custom domain addresses.
- The IMAP page says "business plans". The two Proton pages disagree about the plans. Section 4.2 of this report follows the IMAP page.
- Correct statement: Bridge is the only IMAP path for Proton. SMTP submission by token is a second send path.
- The result does not change. A generic phone mail app cannot read a Proton mailbox, and the app cannot read one by IMAP without Bridge.

**Claim 8. Confirmed, with additions.**

The count of six notices is correct. I read each notice. The report did not have this data:

| Date | Event | Duration and effect |
|---|---|---|
| Late 2025-10 to 2025-11-05 | Gmail limited the rate of mail from Purelymail. Spectrum rejected mail. IMAP was slow. | About 1 to 2 weeks of intermittent failures for mail to Gmail. Purelymail stopped new sign-ups for a time. |
| 2025-11-21 | One server instance failed. | About 1 hour 47 minutes of IMAP errors. About 3,900 messages were delayed until 2025-11-23. About 30 messages were not sent or received because of corruption. |
| 2025-12-04 | Database migration that was not planned. | 44 minutes with no sending and no receiving. |
| 2026-08-24 | Planned database maintenance. | 8 minutes. |
| 2026-09-10 to 2026-09-14 | Purelymail's own rate limit deferred inbound mail from Gmail. | About 4 days of delays. Purelymail says that no mail was lost. |
| 2026-10-16 and 2026-10-17 | Planned database upgrade. | 2 to 3 minutes on the first day. About 45 minutes of login and mail access problems on the second day. |

The status page is not the full record. Two more events are in the "Updates" list of the news site:

- 2026-02-28: a login attack on IMAP from about 805 IP addresses. The first alarm was at 04:00 UTC. The fix was complete at 17:36 UTC. Users could have failed or slow IMAP connections in that time. Source: https://news.purelymail.com/posts/updates/2026-03-01-successfully-defended-against-brute-force-attack.html
- 2026-10-21: two PHP vulnerabilities in the webmail client. The full fix was live about 18.5 hours after the public leak. Purelymail reports no sign of compromise. IMAP, POP3 and SMTP do not use PHP. Source: https://news.purelymail.com/posts/updates/2026-10-21-webmail-patched-for-php-zero-day-cve-2026-109618-cve-2026-109619.html

Total: 8 events in about 12.5 months. Two events concerned mail to or from Gmail. One event lost about 30 messages.

**Claim 9. Confirmed.**

- Free plan: 3,000 messages each month, 100 each day, 3 domains, inbound mail included.
- Addition: each received message counts against the 3,000 monthly quota.

**Claim 10. Confirmed.**

- Micro: 19 USD each year, no monthly payment, 200 inbound and 20 outbound messages each day, 5 GB.
- The page says that prices and limits apply to the account, not to each mailbox.

### Other facts that I checked

DNS records of the recommended design. Public DNS on 2026-11-14 agrees with section 10.1:

- The MX record of `purelymail.com` is `mailserver.purelymail.com` with priority 50.
- `_spf.purelymail.com` has an SPF record. It lists three IPv4 addresses and the range `167.104.49.0/24`.
- `key1`, `key2` and `key3.dkimroot.purelymail.com` each hold an RSA DKIM key.
- `dmarcroot.purelymail.com` holds `v=DMARC1; p=reject; ruf=mailto:dmarc@purelymail.com`.
- `imap.purelymail.com` and `smtp.purelymail.com` are aliases of `mailserver.purelymail.com`.
- The Purelymail DNS page gives the same seven records as section 10.1: https://purelymail.com/docs/domainDocs
- The server page gives IMAP on port 993 and SMTP on port 465, or 587 with STARTTLS: https://purelymail.com/docs/setup/technical

iPhone push: the Purelymail features page says that IMAP IDLE does not work in the default iOS mail app. The fetch delay in section 13.1 is correct. Source: https://purelymail.com/docs/features

Owner change: the post of 2025-03-06 confirms the sale to Kevin Ryan. The new owner wrote that he had no immediate plan to change the price and that a later change is possible.

New Purelymail functions that change the design details:

- Since 2026-11-07 an app password can be send-only (SMTP) or read-only (IMAP). Source: https://news.purelymail.com/posts/updates/2026-11-07-platform-updates.html
- Since 2026-09-14 the `From` address of an authenticated SMTP message must belong to the sender. Source: https://news.purelymail.com/posts/updates/2026-09-14-platform-updates.html
- Since 2026-09-14 Purelymail exempts Gmail, Outlook, Apple and Yahoo from its inbound connection rate limit. Other senders stay subject to the limit. The mail systems of the listing portals are other senders.
- Purelymail added its own IP range to SPF and warms it now. Delivery results can change in this period.
- The advanced pricing page says that a rate limit applies to large numbers of external messages. It gives no number. The send limit stays not verified.

### Effect on the recommendation

**The recommendation stays correct.** No corrected fact changes the choice.

- The price of 10 USD each year is confirmed. It satisfies "keep all other costs near zero".
- The seven DNS records and the server names are confirmed.
- The two corrections (claims 3 and 7) concern options that the report rejects. Each rejection has a second, independent reason.
- The fallback price (Fastmail Duo, 96 USD each year) is confirmed.

Changes to the text of the recommendation:

1. State the risk more strongly. The record is 8 events in about 12.5 months, not six notices. Two events delayed or blocked Gmail traffic. One event lost about 30 messages.
2. The two-week test with Gmail is necessary, not optional. Test the two directions.
3. Keep the rule from section 13.2. If the addresses become the primary addresses for a bank, a lender or a title company, select Fastmail Duo.
4. Send alert mail to the `scoutguide.net` mailboxes of the two persons, not to their Gmail addresses. This mail stays inside the Purelymail account. It does not depend on Gmail.
5. Use a send-only app password for `scout@`. Send only with `scout@` as the `From` address.
6. The ingest job moves and deletes messages in `alerts@` (section 8, rule 9). A read-only app password cannot do that. Use a full app password for `alerts@` only. This mailbox holds only portal mail.
7. In sections 1, 5, 12 and 13.3, write "Send as probably ends" for custom-domain addresses.
