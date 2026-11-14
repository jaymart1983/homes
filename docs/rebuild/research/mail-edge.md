# Research: mail delivery to and from a home server behind a Cloudflare Tunnel

Date: 2026-11-14.
Topic: the mail edge for the Scout Guide rebuild. The edge is the path between the internet and the mail server at home.
Scope: analysis and plan only. This report changes no code and no DNS record.

Method:

- I read `docs/rebuild/research/email.md`, `docs/rebuild/code/mail.md`, `mail-worker/worker.js` and the send functions in `scout/backend/app/services/mail.py`.
- I read vendor documentation and vendor price pages. Section 16 lists each URL.
- I did not read `.env`, `CREDENTIALS.local.txt` or the `realtyapi` file. I did not use SSH. I did not query the DNS records of the owner's domains.
- I sent no request to redfin.com, zillow.com, realtor.com or homes.com.

Each price is in USD unless the text says EUR. Each price is a list price from the date above. Tax is not included.
"Not verified" means that I did not find the fact in a vendor document in this session.

Relation to the first research run: `email.md` recommended a hosted mailbox provider. The owner rejected that on 2026-11-14. `email.md` also said that a mail server at home is not viable. Its reasons were port 25, the home IP address in public records and direct sends from the home IP address. The design in this report removes those three reasons. The other facts in `email.md` stay valid, and this report uses them.

---

## 1. Summary

1. **A Cloudflare Tunnel cannot carry inbound SMTP or IMAP for standard clients.** A public hostname carries HTTP and HTTPS. For other TCP, each client must run `cloudflared`. A sending mail server and a phone mail app cannot do that.
2. **Cloudflare Spectrum is not an option.** Generic TCP ports are a paid add-on on the Enterprise plan only. I found no list price. This exceeds the budget.
3. **Inbound design A works and costs 0 USD.** Cloudflare Email Routing receives the mail. An Email Worker stores the raw message in R2. The Worker then sends the message by HTTPS through the tunnel to the home server.
4. **The safe method is "store first, then deliver".** The Worker must not depend on the home server during the SMTP session. R2 keeps each message until the home server confirms the delivery.
5. **Outbound mail must go through a relay service.** The home server never connects to a recipient mail server. SMTP2GO (free, 1,000 messages each month) and Resend (free, 3,000 each month) fit 300 messages each month.
6. **Phones:** the Scout app with push notifications is the primary mail client. JMAP is HTTPS, so it passes through the tunnel. iPhone Mail and the Gmail app do not support JMAP. They need IMAP through Tailscale (free).
7. **Monthly cost of the recommended design: 0 USD.** Flag: R2 may require a payment method on the Cloudflare account. Not verified.
8. **Fallback:** a small virtual server as the MX host with WireGuard to the home server. Price: about 5.50 EUR to 6 USD each month.
9. **Conflict with one constraint:** a mail server is a fourth container. The owner prefers three.

---

## 2. Question 1: Tunnel, IMAP and Spectrum

### 2.1 Cloudflare Tunnel

| Question | Answer | Source |
|---|---|---|
| Can a public hostname carry inbound SMTP from other mail servers? | **No.** For arbitrary TCP, Cloudflare says: "`cloudflared` will need to be installed on each user device that will connect." The client runs `cloudflared access tcp`. A mail server of Gmail or of a listing portal cannot do that. | Arbitrary TCP page |
| Can it carry IMAP for a standard phone mail app? | **No.** The same rule applies. iPhone Mail and the Gmail app cannot run `cloudflared access tcp`. | Arbitrary TCP page |
| What does Cloudflare recommend for public TCP? | The Tunnel use-case page refers to Spectrum: "To expose a private origin to public TCP or UDP traffic, refer to" the Spectrum guide. | Tunnel use-case page |
| Which traffic passes with no client software? | HTTP and HTTPS. This includes a webhook, a web UI and JMAP. | Tunnel use-case pages |

One more method exists for enrolled devices only. The SSH page names the Cloudflare One Client as a client on-ramp to private services. A phone with that client could reach a private IMAP port. I did not verify the free plan limits for this method. It does not help for inbound SMTP from other mail servers.

### 2.2 Cloudflare Spectrum

| Plan | Spectrum | Protocols |
|---|---|---|
| Free | Not available | None |
| Pro | Paid add-on | SSH and Minecraft only. One application each. |
| Business | Paid add-on | SSH, Minecraft and RDP only. One application each. |
| Enterprise | Yes | TCP, UDP, HTTP and HTTPS as a paid add-on. All ports. |

- Ports 25, 465, 587 and 993 are generic TCP. They need the Enterprise plan.
- I found no list price for the Enterprise add-on. Cloudflare sells Enterprise by contract. **Flag: this exceeds the 50 USD budget (estimate).**
- Cloudflare says: "Spectrum can act as a TCP load balancer in front of an SMTP server but will not act as an intermediary mail server."
- Spectrum can use a Tunnel as the origin (a "virtual network origin"). So the method is technically possible on Enterprise only.

Verdict: neither Tunnel nor Spectrum can receive SMTP or IMAP for this system.

---

## 3. Question 2: inbound design A and its limits

Design A:

```
sender mail server -> Cloudflare MX -> Email Routing -> Email Worker
Email Worker -> HTTPS -> Cloudflare Tunnel -> Scout backend -> mail server (local network)
```

| Limit | Value | Source |
|---|---|---|
| Inbound message size | 25 MiB. Cloudflare rejects a larger message. | Email Service limits page |
| Routing rules | 200 for each domain | Limits page |
| Destination addresses | 200 for each account | Limits page |
| Price of Email Routing | Free and unlimited on Workers Free and Workers Paid | Email Service pricing page |
| Catch-all | Yes. The catch-all rule uses the same action list as other rules. One action is "Send to a Worker". | Rules and addresses page |
| Catch-all on a subdomain | No. "Catch-all entries support apex domains only." A subdomain needs one rule for each address. | Rules and addresses page |
| Worker CPU time, Workers Free | 10 ms for each invocation. The limits page gives this number for HTTP requests. It gives no separate number for the email handler. | Workers limits page |
| Worker CPU time, Workers Paid | 30 seconds by default, 5 minutes maximum | Workers limits page |
| Worker wall time for the email handler | Not stated | Workers limits page |
| Worker memory | 128 MB | Workers limits page |
| Subrequests for each invocation | 50 on Workers Free | Workers limits page |
| Worker requests each day | 100,000 on Workers Free | Workers limits page |
| Request body from Cloudflare to the tunnel hostname | 100 MB on a Free zone. A 25 MiB message fits. | Workers limits page |
| Checks before the Worker runs | Cloudflare rejects mail that fails SPF and DKIM together. Cloudflare rejects mail that fails the DMARC policy of the sender domain. Cloudflare rejects senders on blocklists. | Postmaster page, lifecycle page |

Notes:

- Cloudflare warns that a complex email handler can exceed the CPU limit on Workers Free. The log then shows `EXCEEDED_CPU`.
- Rule for the Worker: do not parse the message. Send the `message.raw` stream to R2 and to `fetch()`. A stream copy uses little CPU time (estimate, must be tested with a 20 MiB message).
- The current Worker (`worker.js:13`) reads the full message as text and runs a MIME extractor. The new Worker must not do that.
- The Worker gets the envelope sender (`message.from`), the envelope recipient (`message.to`), the headers, the raw stream and `rawSize`.

---

## 4. Question 3: the home server is offline

### 4.1 What the Worker can do

| Method | Result | Verdict |
|---|---|---|
| `message.setReject(reason)` | Cloudflare returns a **permanent** SMTP error to the sender. The sender does not try again. The sender gets a bounce. | Do not use for "home server offline". |
| Throw an error in the handler | The Cloudflare pages do not state the result. One third-party document (Alchemy) says that Cloudflare returns a temporary SMTP error and the sender tries again. **Not verified.** | Do not depend on it. Test it. |
| `message.forward(address)` | Cloudflare forwards the message to a verified destination address. | Useful as a last backup only. |
| Store in R2 | An R2 object can hold a 25 MiB message. Free tier each month: 10 GB storage, 1 million Class A operations, 10 million Class B operations, free egress. | **Use this.** |
| Store in Queues | Maximum message size is 128 KB. On Workers Free the retention is 24 hours and is not configurable. 10,000 operations each day. | Not for the message body. A queue can hold only a pointer. Not necessary. |
| Store in D1 | D1 permits about 2 MB for one row (`docs/rebuild/code/mail.md`, defect W4). The current design fails on this limit. | Not for the raw message. |

### 4.2 Recommended method with no message loss

"Store first, then deliver." The Worker accepts a message only after R2 has it.

1. The Worker writes `message.raw` to R2. The object key is the time plus a random value. The object metadata holds the envelope sender, the envelope recipient and `rawSize`.
2. If the R2 write fails, the Worker calls `message.forward()` to one verified backup address.
3. If the forward also fails, the Worker throws the error. The sender then gets an error and no message is lost silently.
4. After the R2 write, the Worker sends the object by HTTPS POST to the home server. The timeout is 10 seconds.
5. If the home server answers 2xx, the Worker deletes the R2 object.
6. If the home server does not answer, the object stays in R2. The Worker ends normally. The sender sees a successful delivery.
7. The home server pulls. At start and each 2 minutes it asks the Worker for the list of pending objects. It reads each object, delivers it, and then asks the Worker to delete it.
8. The home server records each object key in Postgres. A key that it already delivered is not delivered again.
9. An R2 lifecycle rule deletes objects after 30 days. This is a safety limit only.

Why this method:

- The answer to the sender never depends on the home server.
- An outage of some days loses nothing. Estimate: 150 messages each day at 75 KB are about 11 MB each day. A 30-day outage is about 340 MB. The free tier is 10 GB.
- No Cron Trigger and no queue are necessary. The pull in step 7 is the retry.
- The home server makes only outbound HTTPS requests to its own Worker for the pull.

Items to test before production:

- The result at the sender when the handler throws.
- CPU time for a 20 MiB message on Workers Free.
- Whether the Cloudflare account needs a payment method to enable R2. The R2 price page does not say.

---

## 5. Question 4: authentication results and Worker authentication

### 5.1 What Cloudflare adds

- Email Routing checks DMARC before it invokes the Worker.
- Email Routing prepends one `Authentication-Results` header. The header records the SPF, DKIM and DMARC results.
- Cloudflare gives this rule: read the **first** `Authentication-Results` header, confirm that its service identifier is `mx.cloudflare.net`, and ignore each other instance. The sender can supply the other instances.
- ARC: Cloudflare says that ARC is for downstream servers after a forward. A Worker does not need it, because Cloudflare invokes the Worker directly. The pages do not say if the raw stream contains ARC headers.
- I did not find a statement that the raw stream contains the prepended header. The current code reads the header from the raw message (`mail.py:107`), so it probably does. Test this.

### 5.2 Can the mail server use the results for spam decisions?

Yes, with these rules:

1. The ingest code in the Scout backend reads the first `Authentication-Results` header. It accepts the header only if the identifier is `mx.cloudflare.net`. The current code does not check the identifier (defect S1 in `docs/rebuild/code/mail.md`).
2. The ingest code converts the result into a verdict. Example: `dmarc=fail` puts the message in Junk.
3. The mail server cannot do its own SPF check. It sees the backend as the client, not the sender. Configure the mail server to skip the SPF check for the local ingest path.
4. The mail server can do its own DKIM check on the raw bytes, if the Worker sends the bytes without changes (estimate, must be tested).
5. Cloudflare already rejects the worst mail before the Worker runs: mail that fails SPF and DKIM together, and mail that fails the sender's DMARC policy.

I did not find how a specific open-source mail server reads an upstream `Authentication-Results` header. That belongs to the mail server topic.

### 5.3 How the Worker must authenticate to the home server

The ingest endpoint is a public HTTPS URL on the tunnel. Each internet host can call it. Use these controls:

1. **HMAC signature (mandatory).** The Worker and the backend share one secret. The Worker sends a time stamp and `HMAC-SHA256(secret, time stamp + object key + SHA-256 of the body)`. The backend rejects a wrong signature and a time stamp that is older than 5 minutes.
2. **A dedicated secret.** Do not use `CF_API_TOKEN` or a user API token for this. Store the secret as a Worker secret and in the backend secret store.
3. **A narrow endpoint.** The endpoint accepts POST only. It accepts no more than 26 MiB. It does nothing else.
4. **Optional second layer:** a Cloudflare Access service token on the endpoint path. Cloudflare then blocks other callers at its edge.
5. The pull requests in the opposite direction (home server to Worker) use the same HMAC method.

Future option: Workers VPC. It binds a Worker to a private service through a Cloudflare Tunnel. Then no public ingest endpoint is necessary. It is in beta. It is free for all Workers plans during the beta. Do not depend on a beta product now.

---

## 6. Question 5: inbound design B, an open port 25 at home

| Problem | Detail |
|---|---|
| Provider port blocks | Many home internet providers block port 25. Comcast says that it does not support port 25 for residential customers (`email.md`, section 6). I do not know the owner's provider. |
| Home IP address in the MX record | The MX target must resolve to the home IP address. The address becomes public and permanent. The current design hides it behind the tunnel. |
| Dynamic address | A home address can change. A dynamic DNS record has a delay. Mail goes to the old address during the delay. |
| Reverse DNS | A home customer usually cannot set the reverse record. Gmail requires valid forward and reverse records for a sending IP address. This matters only for outbound mail. |
| Blocklists | The Spamhaus PBL lists home address ranges (`email.md`, section 6). This matters for outbound mail, not for inbound mail. |
| Attack surface | An open port 25 receives spam and attack traffic directly at the home router. |
| Owner constraint | The home IP address must not get a bad reputation again. A public mail port at the home address is the opposite direction. |

Verdict: not viable for this owner.

---

## 7. Question 6: inbound design C, a virtual server as the MX host

Design: a small virtual server runs a mail relay (for example Postfix). The MX record points to the virtual server. The relay forwards each message through a WireGuard link to the mail server at home. The relay keeps its queue when the home server is offline.

| Provider | Lowest price found | Note |
|---|---|---|
| Hetzner Cloud | 5.49 EUR each month, without VAT | Lowest plan on the price page. Locations in Germany, Finland, the USA and Singapore. |
| IONOS VPS S+ | 2 USD each month for 3 months, then 6 USD each month (struck-through list price) | 1 vCPU, 2 GB RAM, 1 IPv4 address. 1-year term. |
| Vultr | Not verified | The price page returned HTTP 403. |
| Oracle Cloud free tier | Not verified | Not read in this session. |

**Lowest reliable price: about 5.50 EUR to 6 USD each month.** This is inside the budget, but it is not "near zero".

Good properties:

- A real SMTP server receives the mail. It has standard retry behavior and a normal queue.
- The virtual server can also forward ports 993 and 465 to the home server. Then iPhone Mail and the Gmail app work with no VPN app.
- The home IP address stays private.

Bad properties:

- One more machine to patch and to monitor. The owner wants a less complicated system.
- A monthly cost.
- The address of a new virtual server has no sender reputation. Outbound mail must still use a relay service.

Verdict: possible. It is the fallback.

---

## 8. Question 7: inbound design D, a hosted inbound service with a webhook

| Service | Price for this volume | How it delivers | Limits and notes |
|---|---|---|---|
| Amazon SES | 0.10 USD for 1,000 messages plus 0.09 USD for 1,000 chunks of 256 KB | SNS notification or S3 object | The SNS action has a maximum of 150 KB for each message. "Larger emails will bounce." Larger mail needs S3 plus more AWS parts. An AWS account is necessary. |
| Postmark | Inbound is in the Pro plan at 16.50 USD each month (`email.md`, section 8) | Webhook with parsed JSON | Not near zero. |
| Mailgun | Free plan: 100 messages each day, 1 inbound route, 1 day of log retention. Basic plan: from 15 USD each month. | Route to a webhook | The retry rules were not verified. |
| Resend | Free plan: 3,000 messages each month and 100 each day. Each received message counts (`email.md`, verification of claim 9). | Webhook POST. The app then reads the content and the attachments through the API. | The page does not mention raw message access, size limits or retries. |
| Forward Email | Free plan: 0 USD. Enhanced Protection: 3 USD each month. | Webhook POST with parsed JSON and the raw message | 60-second timeout. 3 attempts for each SMTP connection. Then the sender gets SMTP 421 and tries again "for days". On the free plan the DNS record with the webhook URL is public. Open source. |

Comparison with design A:

- Each service in this table is one more vendor. Cloudflare is already the DNS host and the tunnel host.
- Forward Email has the best failure behavior in this table: the sender tries again until the home server answers.
- Design A with R2 gives the same safety and does not depend on the retry time of the sender.

Verdict: design A is better for this system. Forward Email is the second choice in this class.

---

## 9. Question 8: outbound relay services

Volume: about 300 messages each month (from the task).

| Service | Free tier | Limits | DKIM with the owner domain | DMARC alignment | Fit |
|---|---|---|---|---|---|
| SMTP2GO | 1,000 each month, with no end date | 200 each day. 25 each hour until a sender domain is verified. Up to 5 sender domains. | Yes. The price page lists "Automatic DKIM/SPF" for all plans. | Yes, with a verified sender domain (DKIM and return path on the owner domain; record names not verified). | **Strong** |
| Resend | 3,000 each month | 100 each day. 3 domains. | Yes. DKIM at `resend._domainkey` (`email.md`). | Yes. SPF and MX on a `send` subdomain. | **Strong.** The current code already calls this API. |
| Amazon SES | No permanent free tier on the price page. New AWS customers get credits. | 0.10 USD for 1,000. 300 messages cost 0.03 USD. A new account has send restrictions until AWS approves it (general knowledge, not verified). | Yes (general knowledge, not verified in this session). | Yes with a custom MAIL FROM domain (general knowledge, not verified). | Possible. One more cloud account. |
| Mailjet | 6,000 each month | 200 each day. API and SMTP relay are in the free plan. | Not stated on the price page. | Not verified. | Weak. The page lists "No Mailjet logo" only from a paid plan. A logo in personal mail is not acceptable. |
| Brevo | Not verified | The price page did not load. General knowledge: 300 each day. | Not verified. | Not verified. | Not evaluated. |
| Mailgun | 100 each day | 1 custom domain. 1 day of logs. | Yes (1 custom sending domain). | Not verified. | Possible. |
| Postmark | 100 each month (`email.md`) | Too small for 300 each month. Next plan: 15 USD each month. | Not checked. | Not checked. | Weak. |
| Cloudflare Email Sending | Not available on Workers Free for arbitrary recipients. Sends to verified destination addresses are free. | Workers Paid: 3,000 each month included, then 0.35 USD for 1,000. Workers Paid has a base price (5 USD each month in third-party pages). 25 MiB. 50 recipients. | Yes. Selector `cf-bounce._domainkey`. | Yes. Cloudflare states SPF and DKIM alignment. | Possible. Cloudflare says: "Email Service supports transactional email only." Personal mail may not fit that rule. |

Notes:

- DMARC alignment needs one of two things: a DKIM signature with `d=scoutguide.net`, or an SPF pass on a name under `scoutguide.net`. SMTP2GO, Resend, SES and Cloudflare each support a signature with the owner domain.
- The mail server at home can also sign each message with its own DKIM key. Then the alignment does not depend on the relay.
- A relay returns bounces to its own return path. The relay shows them in its dashboard or sends a webhook. The mailbox does not get a standard bounce message unless the relay forwards it. Check this in the test.
- No service in this table costs more than the budget.

Selection: **SMTP2GO free plan.** It is a relay for mail servers. The quota is three times the necessary volume. **Second choice: Resend free plan**, because the account and the code exist. The header test in section 10 can change this order.

---

## 10. Question 9: the home IP address in headers, and port 587

### 10.1 Does the home IP address appear?

- A mail server normally adds a `Received` header for each hop. A relay can write the address of the client that submitted the message into that header.
- I found no vendor document from SMTP2GO, Amazon SES or Resend that states their behavior.
- Third-party reports disagree. One forum report says that SES shows only SES addresses. A different report says that Mailgun adds the origin address.
- Cloudflare says that it adds `Received` "per RFC 5321 at each hop". It does not say if the client address is in the header.
- Result: **the home IP address may appear. Test each relay.** Send one message to a Gmail address and read the full headers.

Effect if it appears:

- Reputation: receiving servers judge the address that connects to them. That is the relay address. A home address in a lower `Received` header has low risk (estimate).
- Privacy: each recipient can see the approximate location of the home.

### 10.2 How the design can prevent it

Listed from least work to most work:

1. Select the relay that does not write the client address. The test shows this.
2. Configure the mail server at home to add no `Received` header with internal names for submitted mail.
3. Submit through the HTTP API of the relay, not through SMTP. Not verified that an API hides the address.
4. Submit through a Worker. The home server sends the message by HTTPS to the Worker. The Worker calls the relay. The relay then sees only a Cloudflare address. This method is certain, and it needs more code.
5. Cloudflare Email Sending with a Worker binding (Workers Paid). The relay never sees the home server.

### 10.3 Does port 587 work from a home connection?

- Yes in the normal case. Providers block port 25 because it is the server-to-server port. Port 587 is the submission port with authentication.
- Spamhaus says that authenticated submission is the correct method for end-user addresses (`email.md`, section 7).
- Cloudflare Email Sending uses port 465 at `smtp.mx.cloudflare.net`.
- I do not know the owner's provider. Test ports 587 and 465 once.

---

## 11. Question 10: phone mail apps

### 11.1 Which phone apps support JMAP over HTTPS?

- JMAP is HTTPS. It passes through the tunnel with no client software.
- The jmap.io software list does **not** list Apple Mail or the Gmail app.
- Thunderbird and K-9 Mail are in the "Requested" group. They have no JMAP support.
- Phone apps with JMAP on that list: Allodia (iOS, Android), Boogie (iOS), Flectar Mail (iOS, Android), Ltt.rs (Android), Mailtemi (iOS, Android), Sterna Mail (Android), Twake Mail (iOS, Android), WMail (iOS).
- I did not test these apps. Most are small projects.

### 11.2 Comparison

| Method | iPhone Mail and Gmail app | Home IP address public | Cost | Work for the users | Verdict |
|---|---|---|---|---|---|
| A. No phone mail app. Scout UI plus push notifications. | Not used | No | 0 USD | None. Mail is in the Scout app. | **Primary.** This is the owner's requirement: mail is a part of the Scout UI. |
| B. A JMAP phone app through the tunnel | Not these two apps. A third-party JMAP app. | No | 0 USD, or the app price | Install one app. | Optional. Test one app first. |
| C. Tailscale | Yes, by IMAP and SMTP on the private network | No | 0 USD. The Personal plan has up to 6 users and unlimited user devices. | Each phone runs the Tailscale app. The VPN must be on when the mail app reads mail. | **Optional second path** for a native mail app. |
| D. Open IMAP port with a DNS-only record | Yes | **Yes.** The record publishes the home address. Ports 993 and 465 are open to all hosts. | 0 USD | None | Not recommended. It removes the protection of the tunnel. A dynamic address also breaks it. |
| E. Cloudflare Spectrum | Yes | No | Enterprise plan | None | Not viable. Exceeds the budget. |
| F. Virtual server that forwards ports 993 and 465 (design C) | Yes | No | About 5.50 EUR to 6 USD each month | None | Part of the fallback design. |

Notes for method C:

- A phone mail app needs a valid TLS certificate. Use a name such as `mail.scoutguide.net`, a DNS-only record with the private Tailscale address, and a certificate from the DNS challenge. The record shows only a private address.
- An iPhone runs one VPN at a time.
- The iPhone Mail app fetches mail on a schedule from a generic IMAP server. It does not get instant push (`email.md`, section 4.2).

Recommendation: start with method A. Add method C only if a person wants a native mail app.

---

## 12. Question 11: DNS records for scoutguide.net

Cloudflare stays the DNS host. I did not query the live DNS. Use the exact values that each dashboard shows.

### 12.1 Records for the recommended design

| Type | Name | Value | Origin |
|---|---|---|---|
| MX | `@` | The three records that Cloudflare creates. Names are under `mx.cloudflare.net` (for example `route1`, `route2`, `route3`). | Email Routing. Created and locked by Cloudflare. |
| TXT (SPF) | `@` | `v=spf1 include:_spf.mx.cloudflare.net ~all` | Email Routing. Only one SPF record can exist on a name. |
| TXT (DKIM) | `cf2024-1._domainkey` | Value from Cloudflare | Email Routing. Cloudflare uses it when it forwards mail. |
| CNAME (DKIM) | The selector that SMTP2GO shows | The target that SMTP2GO shows | Outbound relay. DNS only. |
| CNAME (return path) | The name that SMTP2GO shows | The target that SMTP2GO shows | Outbound relay. Gives SPF alignment on a subdomain. DNS only. |
| TXT (DKIM), optional | `scout2026._domainkey` | Public key of the mail server at home | Only if the mail server signs outbound mail itself. |
| TXT (DMARC) | `_dmarc` | Start: `v=DMARC1; p=none; rua=mailto:dmarc@scoutguide.net`. After 2 weeks of clean reports: `p=quarantine`. | Owner. |
| CNAME | `app` | The existing tunnel record | No change. The ingest endpoint and JMAP use the tunnel. |

If the relay is Resend, replace the two SMTP2GO rows: MX and SPF on `send`, and DKIM at `resend._domainkey` (`email.md`, section 7).

Rules:

- The apex SPF record does not need the relay. The relay uses its own return path on a subdomain.
- Do not add an A record or an MX record that contains the home IP address.
- Do not add a tracking record of the relay. Disable open tracking and link tracking at the relay. Personal mail must not have changed links.

### 12.2 Records that the owner must remove

Check for each record. Remove each one that exists.

| Record | Reason |
|---|---|
| TXT `scout._domainkey` | Key of the direct SMTP path (`mail.py:322-323`). Delete the private key also. |
| A home IP address in an SPF record (`ip4:` or `a`) | The home server must never be a permitted sender. |
| An A or AAAA record such as `mail.scoutguide.net` with the home IP address | It publishes the home address. |
| MX records of a different mail provider | Email Routing cannot operate with them (error 2008, `email.md` section 9). |
| Mailbox provider records from the first plan, if someone added them | That plan is not valid now. |
| Resend records (`send` MX and TXT, `resend._domainkey`) | Remove only if Resend is not the relay. |
| A second TXT record that starts with `v=spf1` on the apex | Two SPF records make SPF fail. |

Related cleanup outside `scoutguide.net`: the Worker text names `iamjason.net` and the host `mail.iamjason.net` (`worker.js:2-4`). Find which zone has the live routing rule before the change.

---

## 13. Question 12: delivery to Gmail, Outlook and iCloud

Rules that apply to a small sender:

| Provider | Rule for all senders | Rule only above 5,000 messages each day |
|---|---|---|
| Gmail | SPF or DKIM. A DKIM key of 1024 bits or longer. Valid forward and reverse DNS for the sending address. TLS. Spam rate below 0.3%. RFC 5322 format. Mail without authentication can get error 5.7.26. | SPF and DKIM together. DMARC. Alignment of the From domain. One-click unsubscribe. |
| Outlook.com | The article recommends authentication for all senders. It states no enforcement below the threshold. | SPF pass, DKIM pass, DMARC with at least `p=none` and alignment. Non-compliant mail goes to Junk first. |
| iCloud | iCloud checks SPF and DKIM. It honors the DMARC policy of the sender. It decides on IP reputation, domain reputation, content and user feedback. It has no allow list. | The page lists SPF, DKIM, a published DMARC policy and an unsubscribe link for bulk senders. |

How the recommended design satisfies the rules:

- The relay supplies the sending addresses, the reverse DNS records and TLS.
- The message has a DKIM signature with `d=scoutguide.net`. SPF passes on the return path. DMARC passes with alignment.
- The volume is about 10 messages each day. No bulk rule applies.

Expected result (estimate, not a measurement):

- Good delivery for replies and for mail to known contacts.
- A first message to a new Outlook.com or iCloud address can go to Junk. The domain has little mail history, and the relay address is shared with other customers.
- The domain may have a history from the direct SMTP path (`mail.py:374-400`). The repository does not show if that path ran.

Controls:

1. Test the two directions with Gmail, Outlook.com and iCloud before the couple uses the addresses for important accounts.
2. Read the DMARC reports for 2 weeks. Then set `p=quarantine`.
3. Send no automated bulk mail from the personal addresses. Send app alerts as push notifications.
4. Keep the old Gmail addresses as recovery addresses until the test is complete.

Inbound delivery has one known limit: Cloudflare rejects a message that fails SPF and DKIM together. A sender with a broken configuration gets a bounce. The owner cannot change this rule.

---

## 14. Question 13: recommended design

### 14.1 Diagram

```
INBOUND
  sender mail server
        |  SMTP port 25
        v
  Cloudflare MX  (Email Routing: SPF, DKIM, DMARC, blocklist checks)
        |
        v
  Email Worker "scout-mail-edge"
        |  1. write raw message to R2          (always)
        |  2. HTTPS POST with HMAC signature   (10 second timeout)
        v
  Cloudflare Tunnel -> Scout backend  /internal/mail/ingest
        |  3. check signature, read Authentication-Results (mx.cloudflare.net)
        |  4. deliver on the local network
        v
  mail server container (mailboxes, JMAP, IMAP)
        ^
        |  pull each 2 minutes: list pending R2 objects, read, confirm, delete
  Scout backend -> HTTPS -> Email Worker -> R2

OUTBOUND
  Scout UI (JMAP) or phone mail app
        v
  mail server container  (optional DKIM signature, d=scoutguide.net)
        |  SMTP submission, port 587 or 465, TLS, authentication
        v
  relay service (SMTP2GO free plan)  -> DKIM signature, return path on scoutguide.net
        |  SMTP port 25 from relay addresses
        v
  recipient mail server (Gmail, Outlook, iCloud)

PHONES
  Scout app  -> HTTPS -> tunnel -> Scout backend -> mail server      (primary)
  iPhone Mail or Gmail app -> Tailscale -> mail server IMAP and SMTP (optional)
```

### 14.2 Why this design

1. The home IP address is in no MX record, no SPF record and no A record.
2. The home server opens no inbound port. All inbound traffic uses the tunnel that exists.
3. The home server never connects to a recipient mail server. This removes the largest risk of the current code (defect O1 in `docs/rebuild/code/mail.md`).
4. A message is stored at Cloudflare before the sender gets an answer. The home server can be offline for days.
5. The design uses products that the owner already has: Cloudflare DNS, Email Routing, a Worker and the tunnel.
6. The Worker does one thing. It does not parse mail. The current defects W1 to W12 cannot occur.
7. The mail is a part of the Scout UI, as the owner asked.

### 14.3 Monthly cost

| Item | Cost each month |
|---|---|
| Cloudflare DNS, Tunnel, Email Routing, Workers Free | 0 USD |
| R2, inside the free tier | 0 USD. A payment method on the account may be necessary (not verified). |
| SMTP2GO free plan (or Resend free plan) | 0 USD |
| Tailscale Personal plan, optional | 0 USD |
| **Total** | **0 USD** |

Optional upgrade: Workers Paid (5 USD each month in third-party pages). It gives a higher CPU limit for the Email Worker and it enables Cloudflare Email Sending. It is not necessary at the start.

### 14.4 Known weak points

- Cloudflare does not document the result of an error in the email handler. The design does not depend on it, but the test must show it.
- The 10 ms CPU limit on Workers Free must be tested with a large message.
- Email Routing is not a full mail server. The owner cannot change its reject rules or its 25 MiB limit.
- The relay may show the home IP address in a header. Section 10 gives the test and the controls.
- A mail server is a fourth container. The owner prefers three.
- The mail server at home needs backups. A hosted provider did this work before.

### 14.5 Fallback

**Design C: a small virtual server as the MX host, with WireGuard to the home server.**

- Price: about 5.50 EUR to 6 USD each month (section 7).
- Use it if the Email Worker path fails the tests, or if native phone mail apps with no VPN app become necessary.
- Changes: disable Email Routing. Point the MX record to the virtual server. The virtual server holds the queue when the home server is offline. It can also forward ports 993 and 465.
- The outbound path does not change. Outbound mail still uses the relay service.

Second fallback for inbound only: Forward Email with a webhook (0 to 3 USD each month, section 8).

---

## 15. Open questions and items not verified

Open questions for the owner:

1. Which internet provider does the home have? This decides the tests for ports 587 and 465.
2. Is Email Routing active on `scoutguide.net`, on `iamjason.net`, or on the two domains?
3. Does the Cloudflare account have a payment method? R2 may need one.
4. Is a native phone mail app necessary, or is the Scout app with push notifications sufficient?
5. Is a fourth container for the mail server acceptable?
6. Does a Resend account with a verified domain exist? If yes, Resend can be the relay with no new account.

Items not verified:

- The SMTP result at the sender when the email handler throws. Only one third-party document states it.
- The wall time limit of the email handler.
- Whether `message.raw` contains the prepended `Authentication-Results` header and ARC headers.
- Whether R2 needs a payment method.
- The list price of Spectrum on the Enterprise plan.
- The free plan of Cloudflare Zero Trust for the Cloudflare One Client method.
- Whether SMTP2GO, Resend, SES or Cloudflare write the client address into a `Received` header.
- The DNS record names of an SMTP2GO sender domain.
- The Brevo free plan (the page did not load). The Vultr prices (HTTP 403). The Oracle free tier.
- SES sandbox rules and SES DKIM setup (general knowledge only).
- Mailgun webhook retry rules. Resend inbound size limits and retries.
- The Hetzner and IONOS port 25 rules for new accounts.
- The quality of each JMAP phone app.
- How a specific open-source mail server uses an upstream `Authentication-Results` header.
- The live DNS records of the owner's domains.

---

## 16. Sources

Cloudflare Tunnel and Spectrum:

- Tunnel use cases: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/use-cases/
- Tunnel SSH options: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/use-cases/ssh/
- Arbitrary TCP with `cloudflared`: https://developers.cloudflare.com/cloudflare-one/access-controls/applications/non-http/cloudflared-authentication/arbitrary-tcp/
- Spectrum protocols for each plan: https://developers.cloudflare.com/spectrum/protocols-per-plan/
- Spectrum get started (virtual network origin): https://developers.cloudflare.com/spectrum/get-started/
- Spectrum configuration options (SMTP note): https://developers.cloudflare.com/spectrum/reference/configuration-options/

Cloudflare email, Workers and storage:

- Email handler API: https://developers.cloudflare.com/email-service/api/route-emails/email-handler/
- Email Workers runtime API: https://developers.cloudflare.com/email-routing/email-workers/runtime-api/
- Email Service limits: https://developers.cloudflare.com/email-service/platform/limits/
- Email Service pricing: https://developers.cloudflare.com/email-service/platform/pricing/
- Postmaster page: https://developers.cloudflare.com/email-routing/postmaster/
- Email lifecycle: https://developers.cloudflare.com/email-service/concepts/email-lifecycle/
- Routing rules and addresses: https://developers.cloudflare.com/email-service/configuration/email-routing-addresses/
- Email headers (outbound): https://developers.cloudflare.com/email-service/reference/headers/
- Email Service FAQ: https://developers.cloudflare.com/email-service/reference/faq/
- Send emails: https://developers.cloudflare.com/email-service/get-started/send-emails/
- Workers limits: https://developers.cloudflare.com/workers/platform/limits/
- R2 pricing: https://developers.cloudflare.com/r2/pricing/
- Queues limits: https://developers.cloudflare.com/queues/platform/limits/
- Queues pricing: https://developers.cloudflare.com/queues/platform/pricing/
- Workers VPC: https://developers.cloudflare.com/workers-vpc/
- Handler error behavior (third party): https://alchemy.run/providers/cloudflare/workers/email

Inbound services:

- Amazon SES pricing: https://aws.amazon.com/ses/pricing/
- Amazon SES SNS action: https://docs.aws.amazon.com/ses/latest/dg/receiving-email-action-sns.html
- Mailgun pricing: https://www.mailgun.com/pricing/
- Resend inbound: https://resend.com/docs/dashboard/receiving/introduction
- Forward Email pricing: https://forwardemail.net/en/private-business-email?pricing=true
- Forward Email FAQ (webhooks): https://forwardemail.net/en/faq

Outbound relay services:

- SMTP2GO pricing: https://www.smtp2go.com/pricing/
- SMTP2GO sending limits: https://www.smtp2go.com/blog/know-your-sending-limits/
- SMTP2GO hourly limit before verification: https://support.smtp2go.com/hc/en-gb/articles/12922807451289
- SMTP2GO questions (5 sender domains): https://www.smtp2go.com/blog/smtp2go-questions-answered/
- Mailjet pricing: https://www.mailjet.com/pricing/
- Resend pricing: https://resend.com/pricing
- Postmark pricing: https://postmarkapp.com/pricing
- Header reports (third party): https://www.suped.com/knowledge/email-deliverability/technical/why-are-intermediate-sending-platform-ips-visible-in-email-received-headers-and-what-are-the-rep

Virtual servers and phones:

- Hetzner Cloud: https://www.hetzner.com/cloud/
- IONOS VPS: https://www.ionos.com/servers/vps
- Tailscale pricing: https://tailscale.com/pricing
- JMAP software list: https://jmap.io/software/index.html

Receiver rules:

- Gmail sender guidelines: https://support.google.com/a/answer/81126?hl=en
- Outlook.com rules for high-volume senders: https://techcommunity.microsoft.com/blog/microsoftdefenderforoffice365blog/strengthening-email-ecosystem-outlook%E2%80%99s-new-requirements-for-high%E2%80%90volume-senders/4399730
- iCloud Mail postmaster page: https://support.apple.com/en-us/102322

Repository files:

- `docs/rebuild/research/email.md`
- `docs/rebuild/code/mail.md`
- `mail-worker/worker.js`
- `scout/backend/app/services/mail.py` (lines 316-439)

---

## Verification

Date: 2026-11-14. A second agent checked the ten main claims against the primary pages. The agent sent no request to listing portals.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | A tunnel public hostname cannot carry SMTP or IMAP for standard clients. Each client needs `cloudflared`. | Confirmed for public hostnames. Note: an enrolled device with the Cloudflare One (WARP) client can reach a private IMAP port through the tunnel. The report says this in section 2.1. | https://developers.cloudflare.com/cloudflare-one/access-controls/applications/non-http/cloudflared-authentication/arbitrary-tcp/ |
| 2 | Spectrum: no Free plan. Pro has SSH and Minecraft. Business adds RDP. Generic TCP is an Enterprise paid add-on. | Confirmed. The claim text "Pro and Business support only SSH, Minecraft and RDP" is loose: RDP is on Business only. The table in section 2.2 is correct. | https://developers.cloudflare.com/spectrum/protocols-per-plan/ |
| 3 | Email Routing is free and unlimited on Workers Free and Paid. 25 MiB. 200 rules for each domain. | Confirmed. The price statement is on the pricing page, not on the limits page. A Worker that processes mail is billed as a Worker. | https://developers.cloudflare.com/email-service/platform/limits/ and https://developers.cloudflare.com/email-service/platform/pricing/ |
| 4 | `setReject` gives a permanent error. The result of a throw is not documented. | Confirmed. The handler page and the Email Workers runtime page do not state the result of an uncaught error. | https://developers.cloudflare.com/email-service/api/route-emails/email-handler/ |
| 5 | Email Routing prepends `Authentication-Results`. Trust only the first one with `mx.cloudflare.net`. | Confirmed. | https://developers.cloudflare.com/email-service/api/route-emails/email-handler/ |
| 6 | R2 free tier: 10 GB-month, 1 million Class A, 10 million Class B. Queues: 128 KB, 24-hour retention on Free. | Corrected (small). R2 and the 128 KB and 24-hour facts are correct. The Queues limits page shows no "10,000 operations each day" figure (section 4.1). Treat that number as not verified. The R2 page does not say if a payment method is necessary. | https://developers.cloudflare.com/r2/pricing/ and https://developers.cloudflare.com/queues/platform/limits/ |
| 7 | Workers Free: 10 ms CPU, 128 MB, 100,000 requests each day. | Corrected (small). The limits page gives 10 ms for each HTTP request and each Cron Trigger. It gives no number for the email handler. The Email Routing limits page says that Email Workers use the standard Workers CPU and memory limits, and that complex handlers can fail with `EXCEEDED_CPU`. Memory is 128 MB for each isolate, not for each invocation. Network wait time does not count as CPU time. | https://developers.cloudflare.com/workers/platform/limits/ and https://developers.cloudflare.com/email-routing/limits/ |
| 8 | SMTP2GO free: 1,000 each month, 200 each day, DKIM and SPF. | Confirmed. Also: 25 each hour until the sender domain is verified. No credit card is necessary. | https://www.smtp2go.com/blog/know-your-sending-limits/ and https://www.smtp2go.com/pricing/ |
| 9 | Gmail: SPF or DKIM, forward and reverse DNS, TLS for all senders. DMARC and alignment only above 5,000 each day. | Confirmed. | https://support.google.com/a/answer/81126?hl=en |
| 10 | jmap.io does not list Apple Mail or Gmail. Thunderbird and K-9 are "Requested". Native apps need Tailscale or a forwarded port. | Corrected. The jmap.io facts are correct. The last sentence is too narrow: a third path is the Cloudflare One (WARP) client with private network routing through the existing tunnel. The free Zero Trust plan limits were not verified in this check. Also, an iPhone runs one VPN at a time, so each of these paths has the same limit. | https://jmap.io/software/index.html |

### Calculations

- Section 4.2: 150 messages × 75 KB = 11.25 MB each day. 30 days = about 338 MB. The report says 11 MB and 340 MB. Correct.
- Section 9: 1,000 / 300 = 3.3. "Three times the necessary volume" is correct.
- No calculation error was found.

### Weakest part of the recommendation

The Worker code in section 4.2 has an implementation risk that the report does not name.

1. R2 `put()` throws a `TypeError` if a `ReadableStream` has no known length. Source: https://developers.cloudflare.com/r2/api/workers/workers-api-reference/. The Worker must pipe `message.raw` through a `FixedLengthStream` with `message.rawSize`, or buffer the message.
2. A stream can be read one time only. The report says "send the `message.raw` stream to R2 and to `fetch()`". That needs `tee()` or a buffer. A 25 MiB buffer fits in 128 MB, but it uses CPU time. Simpler: write to R2 only, then let the POST carry only the object key. The backend then reads the object.
3. The POST to the home server runs during the SMTP session. The wall-time limit of the email handler is not documented. A slow home server can hold the session open. Keep the 10-second timeout, or send only a notification.
4. The 10 ms CPU figure is not documented for email handlers. A large message can fail with `EXCEEDED_CPU`. If the R2 write fails for this reason, the forward fallback also runs in the same invocation and can fail. The throw result is not documented. So the "no silent loss" promise depends on the two tests in section 4.2.

These items can make the design fail. They do not change the selection. The fallback (Workers Paid at about 5 USD each month, third-party price) removes the CPU risk.

### Result

The recommendation stays correct with the corrected facts. Add two items to the test list: an R2 write of a 20 MiB message with `FixedLengthStream`, and the POST with only the object key.
