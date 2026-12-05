// Relay Worker scout-egress on egress.scoutguide.net (optional part OPT-RELAY, PLAN.md section 13.9).
// It sends the data requests of the Scout worker container from a Cloudflare address.
// Design sketch: docs/rebuild/research/cloudflare-platform.md section 9.
//
// Do not run this Worker with a plain "wrangler dev". The local runtime sends each request with the home
// IP address. Test with the mocked fetch in test/ only. The deploy steps are in
// scout/ops/runbooks/egress-relay.md.

import { createHandler } from "./lib/handler.js";

const handler = createHandler({
  fetch: (...args) => fetch(...args),
  now: () => Date.now(),
});

export default { fetch: handler };
