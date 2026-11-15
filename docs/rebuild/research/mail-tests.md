# Mail test results (T1 to T6)

The owner and the agents record the result of each mail test here. Each mail runbook in `scout/ops/runbooks/`
names its section. Add one section for each work package. Do not write a mail address, a subject or a key.

## M3: ingest job

### M3-1. Trust rule for the Cloudflare `Authentication-Results` header (review finding, 2026-11-15)

Status: NOT PROVEN. No real R2 object exists on the build computer. An agent cannot get one.

The rule in `scout/scout/mail/edge_verdict.py`: the job trusts the first `Authentication-Results` header of the
raw message when its service name is `mx.cloudflare.net`.

What is known:

- The rule is correct when Cloudflare Email Routing writes its header above each header of the sender,
  on each message, in the raw stream that the Email Worker stores.
- The rule is not safe when Cloudflare writes no such header, or writes it only on some messages.
  A sender can then write `Authentication-Results: mx.cloudflare.net; dmarc=pass header.from=<portal domain>`.
  The message gets `dmarc=pass`. A message to the alerts address with a portal From domain gets `alert=allowed`.
- The unit test `test_sender_headers_with_no_cloudflare_header_above_are_trusted_and_that_is_the_open_risk`
  records this limit.
- The tests use a header block in the form of public examples of Cloudflare Email Routing
  (`CF_TOP` in `scout/tests/mail/test_edge_verdict.py`). That form is not from a real object of this project.

What the owner must do (runbook `scout/ops/runbooks/mail-ingest.md`, sections 5.1 and 5.4):

1. T1 case 6: a normal message gets an `edge_verdict` that is not `verdict=none`.
2. T1 case 6b: a message with a forged header keeps the true result. The header of Cloudflare is above it.
3. Section 5.4 step 8: a message with no forged header has the same headers of Cloudflare.
4. Save the header block as `scout/tests/mail/samples/cloudflare-edge-headers.eml`.
   The test `test_real_cloudflare_header_block` then runs.

Rule until then: `SCOUT_MAIL_INGEST=on` only with the test address `mailtest@scoutguide.net`. No real address (M11).

Decision table for the result:

| Result | Action |
|---|---|
| Cloudflare writes the header at the top of each message | Keep the rule. Record the date here. |
| Cloudflare writes the header only on some messages, and an `ARC-Authentication-Results` header with `i=1` and `mx.cloudflare.net` is on each message | Change `read_verdict()`: give `verdict=none` unless that ARC header is above the first `Authentication-Results` header. Add the fixture and a test. |
| Cloudflare writes no header that a sender cannot write | The header cannot carry trust. Give `verdict=none` for each message. Change the design: the Email Worker (M2) must pass the result in the R2 object metadata, or the alerts rule must use another proof. |

| Check | Date | Result |
|---|---|---|
| T1 case 6 | | |
| T1 case 6b | | |
| 5.4 step 8 | | |
| Fixture saved, `test_real_cloudflare_header_block` passes | | |

### M3-2. Other review fixes of 2026-11-15 (automatic tests, no owner step)

| Fix | Test |
|---|---|
| The header block ends only at LF LF or CRLF CRLF. A forged `X-Scout-Edge` or `X-Scout-R2-Key` line behind CR CR LF or CRLF CR is removed. | `scout/tests/mail/test_edge_verdict.py` |
| The dedupe check compares the first `X-Scout-R2-Key` header (`header:X-Scout-R2-Key:asText:all`). | `scout/tests/mail/test_ingest_jmap.py` |
| The Held import takes a message of 25 MiB. | `scout/tests/mail/test_ingest.py`, `test_ingest_jmap.py` |
| Alert when the ingest job does not run or never listed R2. | `scout/tests/mail/test_ingest.py`, `scout/tests/jobs/test_m3_mail_job.py` |

Open check for the owner (T1 case 4 can cover it): Stalwart must accept a JMAP upload of 26 MiB.
The Stalwart configuration of M1 sets no upload limit, so the default of the server applies.
The live check `scout/ops/ci/mail-ingest-live.sh` does not test this size.

### M3-3. T1 results

Use the table of `scout/ops/runbooks/mail-ingest.md`, section 8.
