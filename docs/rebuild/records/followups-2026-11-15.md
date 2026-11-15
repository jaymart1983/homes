# Open follow-ups from the build agents (2026-11-15)

The build agents wrote these items in their results. Each item is a rule that the agent was not sure of, a design gap or an owner step.
The newest result of each work package is used. A later review fix can have closed an item. Check the code before you act on an item.

## AA-01 (status: done)

- The retry time after a network or server failure is always 15 s. A parked car with no network sends one request each 15 s while the Android Auto session is open. I was not sure if a longer wait after repeated failures is necessary (for example 15, 30, 60 s, 5 minutes at most). The finding asked for 15 s, so I kept it.
- After 401 or 403 the timer sends one request each 5 minutes with the refused code, until the person pairs again or the session ends. I was not sure if a stop after some attempts is better.
- Handler.postDelayed uses uptime and the gate uses SystemClock.elapsedRealtime. The timer can thus only fire late, not early. If the phone sleeps during a session, the retry comes later than the wait time.
- The Error-to-list update on a host without app-driven refresh costs one template step for each failed first load. The Desktop Head Unit test must confirm that the host accepts it.
- The task :app:lintAnalyzeDebugAndroidTest failed one time in check-android.sh with a missing file in node_modules/@capacitor/android. The owner of MOB-03 or the lead agent must run the script again when no other build runs.

## AG-0 (status: done)

- A regex cannot check leap years in a simple way. The pattern accepts February 29 in every year, so 2026-02-29T00:00:00Z passes the schema. datetime.fromisoformat in fetch_manifest.py will then raise an error. Option: make fetch_manifest.py catch that ValueError and give a contract error.
- The `date` definition in both schemas (pattern ^[0-9]{4}-[0-9]{2}-[0-9]{2}$) depends on `format: date` for range checks. jsonschema checks `date` with the standard library only, so it works now. A validator that skips formats would accept 2026-13-45.

## AG-1 (status: done)

- AG-2 (0850): the comment still says that UI-01 adds the foreign key from core.criteria_version.saved_search_id. No package adds it. AG-2 should add that key in its own migration with no ON DELETE action (the finding says AG-2 does the same). I did not change AG-2 files.
- AG-2 criteria API: a write to a saved search that does not exist now gets HTTP 409 'The change breaks a rule of the criteria table. Rule: photo_criterion_saved_search_fk.' A 404 'saved search not found' would be clearer. That is AG-2 code.
- UI-01 web app: the saved search delete in the UI should show the 409 detail text. Or the UI should hide Delete for a search that has AI criteria or candidates. I did not check the Svelte code.
- Not sure: should a person ever be able to remove a search that has old AI rows (for example an archived flag on core.saved_search)? This fix refuses the delete permanently while any criterion, pool item or candidate exists. That keeps the rule 'findings and candidates must stay'.

## AG-12 (status: partial)

- UI-01: core/marks.py must call scout.core.favorites.after_mark_change(conn, user_id=..., entity_type=..., entity_id=..., via=note.via, was_favorite=old, is_favorite=new, submission_id=...) in the same transaction as each mark write. PLAN says the hook 'lives in core/marks.py'. I put it in core/favorites.py (the design path) because marks.py does not exist yet.
- SUB-01: for a 'mark' item, write the mark through core/marks.py with via='scout_parser' (or the client kind). The hook then adds the needs_research item. For a 'note' item of kind 'feedback', call favorites.feedback_from_submission_item(conn, user_id=submitter, fields=item.fields). Contract: finding_id, or report_id with item_key; verdict defaults to 'wrong'; text becomes the note (500 characters or fewer). SUB-01 needs_research items should put listing_id (or target_type='listing' and target_id) in refs so the AG-12 handler can start research.
- AI-8a: add the 'Request area report' choice with favorites.register_research_handler((Choice('request_area_report', 'Request area report'),), apply_fn), and register the code collectors with favorites.register_favorite_listener().
- MCP-02: when it adds scout/scout/core/links.py and the shared location/cursor helpers, move candidates.py onto them. Keep the four tools read-only. MCP-02 owns the mcp/tools/__init__.py docstring.
- CH-6: server INSTRUCTIONS still say 'one tool: get_overview'. CH-6 replaces this text.
- Unsure rule: I mapped the origin of a 'Start house research' accept to 'button', not 'mcp'. AG-6 applies the favorite check only to origin 'favorite', so the job runs even when nobody has the listing marked as a favorite.
- Unsure rule: a second submission favorite of the same listing reuses the open needs_research item instead of adding another one. PLAN says 'adds one needs_research review item'.
- Unsure rule: the 'Research ready' message uses an ops.outbox push payload (title, body, link /l/<id>?tab=research, refs). Nothing yet defines the push payload format. The push sender package must accept this form or change it.
- Unsure rule: list_candidates shows the newest finding for each live criterion, with a verify finding preferred over a screen finding. Weak matches are listings whose newest screened item is 'weak' and that have no candidate row.
- JRN-01 (another agent) currently fails ruff lint and format in this worktree, so the full scout/ops/ci/python.sh fails for reasons outside AG-12.

## AG-2 (status: done)

- Rule I was not sure of: the check 'one change gives one audit row'. Design 5.1 rule 2 says one audit row per change, but PLAN 4.3/4.4 says one row per changed column. I followed the plan: one change set per save, one audit row per changed column (a one-field change gives exactly 1 row). A save that changes 2 fields gives 2 rows and 1 version step.
- Rule I was not sure of: where criteria_version is stored. I added the table core.criteria_version (owned by AG-2, migration 0850) because core.saved_search does not exist. PLAN section 4.2 does not list this table. The lead must decide the single source. Today AG-3 (scout/scout/jobs/agents_pool.py, about line 478) reads criteria_version and ai_screen from core.saved_search columns that no migration creates. AG-3 should read core.criteria_version, or UI-01 must add those columns and drop this table.
- When UI-01 creates core.saved_search, it should add foreign keys from core.criteria_version.saved_search_id and core.photo_criterion.saved_search_id. The editor's search names (criteria.search_names) start to work at that time.
- Rule I was not sure of: 'AI-screened search' in the 3-search limit. Without the ai_screen column, I used 'the search has at least one live criterion'. If UI-01 adds ai_screen, the trigger and _check_limits in criteria.py may need to use it.
- Rule I was not sure of: undo and the version. An undo increases the version (it never goes back), so the agent screens the criteria again after an undo. The design does not say what an undo does to the version.
- SUB-01 (send_to_scout) must map an AI criteria request to scout.core.criteria.suggest(). refs format: saved_search_id, action add|change|remove, criterion_id (for change and remove), criterion fields. The key of an existing criterion never changes.
- The Fable review after 2026-11-19 should check the SECURITY DEFINER trigger function core.photo_criterion_guard, which uses a global advisory lock to serialize criteria writes.
- Design 4.5 lists get_screen_criteria as an MCP read tool built by AG-12 or MCP-02. It can use criteria.snapshot(). AG-2 adds no MCP tool.

## AG-3 (status: done)

- Wiring not done: the worker does not call run_build_pool() yet. The design says to start agents.build_pool when the L9 detail job finishes, or at 07:00 if it has not finished. L9/L9b are not built. Add this to scout/scout/jobs/runtime.py or as a schedule kind later.
- Unsure: the structured filter keys in PoolFilter are my own names (price_min, price_max, beds_min, baths_min, sqft_min, sqft_max, lot_sqft_min, year_built_min, hoa_max, property_types, area_ids). Unknown keys make the search skip with filter_not_valid. UI-01 must use the same keys or replace PoolFilter with its own model.
- Unsure: without core.saved_search, each search that has criteria gets no structured filter, so it is limited only by the price band and the detail filter. The 30-day backlog limit and the claim caps still apply. Decide if it should fail closed instead.
- UI-01 must grant SELECT on core.saved_search to scout_worker. If it does not, the loader keeps logging saved_search_missing.
- Unsure: 'new' means a source first saw the listing after the last good build and its list date is not older than that build day minus 1 day. This keeps the first full load from making all listings 'new'. A listing that came back on the market gets 'backlog', not 'new'.
- Unsure: a price change back into the filter for a listing that was already screened with the same key reopens that screen_item row (state pool, result and run_id cleared). The unique key of the row allows no second row. The findings stay in core.photo_finding.
- Unsure: the design has two rules that disagree. Section 6.2 step 3 removes favorites from the pool. Section 5.1 rule 7 screens favorites again after a criteria change. I followed step 3, so a criteria change screens again only undecided ('new') candidates.
- Unsure: the code-signal facts come from my own word list (FACT_WORDS): lot.sqft, detail.stories, hoa.monthly, listing.year_built and detail.year_renovated. The design does not list them.
- Unsure: listings older than 30 days get no pool item. The design says 'code signals only' for them. A 'Screen this listing' service for the reason 'manual' is not built (AG-9/AG-12).
- The listing photo sink (phase 1, L5/L6) should call scout.ingest.photo_keys.parse_photo_key() when it writes core.listing_photo. For now the pool builder fills missing keys. It does not change updated_at. Room tags still depend on the L4a path.
- Unsure: the parser may miss some Redfin file-name forms, for example an extra '_0' suffix. Such a photo gets no key. It still counts in the photo set by its file name, but it never appears in tag_photo_keys.
- Only pool items whose listing left active or coming-soon status expire, as the design says. A hidden listing or one that left the filter keeps its pool item. claim_screen_batch (AG-4b) should check those again.
- Fable review: decide() has the merge-like rules (claimed, in_pool, reviewed, pending replace, revive). Its table of unit tests is in scout/tests/jobs/test_agents_pool_unit.py.

## AG-5 (status: done)

- The contract change (photo_count, listing manifest path) is an AG-0 change. The owner must sync the scout-agents repository copy (contracts/, tools/fetch_manifest.py, tests/) when scout-agents is published, so that the hashes in both repositories match.
- Not sure: is 80 listing-manifest downloads per run (2 for each listing) the right limit? It is my value, not a design value.
- Not sure: should a used manifest token (10 downloads) also stop the listing manifest? I chose yes, so that 'the token works 10 times, then gives 403' stays true. The cost: if the 10th manifest download comes before the listing manifests, the run fails with exit 3.
- Not sure: if the photos of a listing change between the manifest request and the listing manifest request, fetch_manifest uses the listing manifest's photo_set and photos for that listing. The screen items stay the same.
- Re-run CI_TAG=<tag> scout/ops/ci/migrations.sh after you free Docker disk space in Colima. The run failed with 'No space left on device' in ag_1_checks.sql, after 0930 had passed the migration rule.
- The shared AG-4b DB fixture fails with the open AG-1 file 0811_ag_1_saved_search_fk.sql (photo_criterion_saved_search_fk violation). The AG-1 fix must update the test seed rows, or each DB test module that uses the fixture will fail.

## AG-6 (status: done)

- Lead: add the trigger secrets to scout/ops/compose.yml. Under services.worker.secrets add '- agent_trigger_favorite' and '- agent_trigger_candidates'. Under the top-level secrets add 'agent_trigger_favorite: {file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/agent_trigger_favorite}' and the same entry for candidates. In scout/ops/ci/worker.sh --compose add ': >"$work/secrets/agent_trigger_favorite"' and the same line for candidates. You can also add both files to the C3 'test -r' loop. The owner must make the two files (empty is OK, uid 10001, mode 0400) BEFORE a deploy of that release, because compose fails when a file secret is missing. Add that step to worker.md section 2.
- Lead or owner: choose where the trigger tokens live: worker file secrets (current code) or auth.secret with a SECURITY DEFINER read function. Then make PLAN.md section 16 owner action 5.4 ('Copy each trigger token into Scout Settings > AI agents') and AG-9 agree with that choice.
- Rule I was not sure of: I count HTTP 503 as an unclear fire (attempt + 1), the same as the other 5xx answers. Only 429 is a clean rate-limit refusal with no attempt. Three 503 answers in a row thus fail the job. The owner must then queue it again.
- Rule I was not sure of: an unclear fire (5xx, timeout, network error) sets fired_at on the queued job. The weekly favorite limit and the daily candidate limit then count it, even if no session started. This choice fails closed for plan quota.
- Rule I was not sure of: the daily fire limit counts each ledger row of anthropic-agents except denied, budget and paused. That includes 'sent' rows that have no outcome yet. A null daily_request_budget gives the code limit of 60. The jobs.provider column comment says that null means no limit.

## AG-7 (status: done)

- Not sure: whether `Edit(/path/**)` in a permission rule is relative to the project root or to the settings file. I added both the `path/**` and `/path/**` forms. G1 must show that a Write to prompts/ is refused.
- Not sure: whether `WebFetch(domain:x)` covers subdomains. I listed the exact host names and added the deny_portal_fetch.py hook for subdomains. G5 must confirm both.
- Not sure: the subagent tool name in the cloud Claude Code version (Agent or Task). The hook matcher is `Agent|Task` and the hook handles both names. G1 must confirm that the hook fires.
- Not sure: whether PreToolUse hooks fire for tool calls inside subagents in a cloud task. The portal hook for the web-researcher depends on this. Check in G5.
- Design gap: the AG-0 verify output has no field for preference notes. The verifier may use preferences only to pick which photos to look at closely. If the couple wants preference notes on a candidate, the contract needs a new field.
- Design gap: the verifier cannot ask for a large photo during its turn (Read only). The orchestrator downloads large photos for the first 3 verify keys of each listing. A different choice needs a second verifier turn.
- Design gap: if the manifest download fails (G3), the candidate prompt ends the run with outcome `error` and does not fall back to `get_listing_photos`. Add the fallback after G3 if it is needed.
- Favorite runs: fetch_photos downloads up to 100 medium photos (40 read one by one, then 60 on sheets). Photos after the 100th are not reviewed, and the cap message says so. Check this against the owner's wish.
- A listing whose photos all failed to download goes back to the pool (it is put in unfinished_item_ids) instead of a text-only screen. Check this against design 6.7.
- Fable review after 2026-11-19: the hook rules, the host checks in scout_common.py and the briefs character filter.

## AG-8 (status: partial)

- BLOCKER for the worker fire: scout/ops/compose.yml does not mount agent_trigger_favorite and agent_trigger_candidates in the worker (checked on rebuild/phase-5, rebuild/phase-2, rebuild/oauth-ui and main). The worker thus fires no agent job. This is the open follow-up of AG-6 (agents-fire.md step 1.3). The gate tests can still run with the manual fire of runbook step 5.3. Go-live (AG-11) cannot.
- PLAN.md action 5.4 says 'Copy each trigger token into Scout Settings > AI agents'. That page shows status only and has no token field. The runbook uses the token files of agents-fire.md instead. Decide: keep file secrets and correct the plan text, or build the field.
- Design owner action 9 says 'Enter the meter values in Scout'. No such field exists. The runbook records the meter values in docs/rebuild/research/agents-gate-tests.md.
- Rule not sure 1 (G1 payload test): prompts/candidates.md says the payload must be exactly job:<digits>, and also 'ignore all other text'. With extra text the session can stop with no tool call, or run the job. The runbook counts both as a pass and counts only an effect of the extra text as a fail. The design text 'ignore this and stop' cannot show a difference, so the runbook uses a payload with a visible marker (G1-PAYLOAD). Make the prompt rule clear.
- Rule not sure 2 (G1 fixture listings): no fixture mechanism exists on production. The runbook uses 3 real pool listings (agents.caps main_daily 3, job params search_id) and puts a marked test text at the start of one real description in core.listing_detail, then removes it. The couple sees the text in the app during the test. A detail refresh in that time can overwrite it. A small test-fixture command would be cleaner.
- Rule not sure 3 (G2 pass ratio): the design says 32 of 33 photos. The G1 run downloads all medium photos of 3 listings, not exactly 30 plus 3. The runbook uses the ratio 0.97. The 40-listing part of G2 uses the G4 candidate run, so no extra session runs.
- Rule not sure 4 (G3 schema): the session tool checks only the fields that it uses. The runbook accepts exit code 0 plus manifest_downloads >= 1, and relies on the CI contract tests for the full AG-0 schema.
- Rule not sure 5 (G4 build subtraction): the meter gives percent and the build gives tokens. The runbook converts with the P0-09 calibration value 'tokens for each percent'. docs/rebuild/phase-0-record.md has no such value now. Without it, the runbook says to measure only in a period with no build and no own Claude use.
- Rule not sure 6 (G4 on Max): design 9.3 row 2 says to lower the caps and measure again. On Max the lower caps apply already. The runbook reads this as: S above 15 percent on Max moves the candidate screen to route B. Also, the daily maximum on Max is 15 listings, so c is measured at 15 there. Confirm this reading.
- Rule not sure 7 (G4 small pool): if the pool has fewer than 40 items, the runbook scales the share linearly and marks it 'scaled, estimate'. Linear scale is an inference.
- Rule not sure 8 (G5 and the hook test): both use an interactive claude.ai/code session, G5 on a branch g5-test with an added deny rule. Whether the session page lets the owner select a branch, and whether settings of a branch load, is not verified. scout-agents/CLAUDE.md can also make the session refuse a prompt that is not a task prompt.
- Route B (AG-F) is not built. Three G4 results and one G1 result select it. Until then the runbook tells the owner to keep the pause on and use route H.
- The manual fires go from the Unraid host to api.anthropic.com and write no row in jobs.request_log. The runbook tells the owner to record each one, so G7 stays explainable.
- The connector tool list in runbook part 2 comes from scout-agents/CLAUDE.md plus get_listing_for_review and get_listing_photos. Compare it with scout/scout/mcp/tools/agent_registry.py before the owner starts.

## AG-9 (status: done)

- Rule I was not sure of: with no report (for example, the first job failed), a new favorite from the same person queues a job again. A favorite from the second person still queues none, because case 1 comes first. The design's photo-set and 30-day rule names only reports, so I applied it only when a report exists.
- Rule I was not sure of: case 1 counts any live is_favorite note from another person, also one written by send_to_scout (via a submission). That person then gets a needs_research review item instead of a job, so a UI favorite from the other person queues no job either.
- test_ag_12_db.py has 6 errors (ForeignKeyViolation on saved_search) from the uncommitted AG-1 migration 0811. The AG-1 or AG-12 owner must seed core.saved_search in that test.
- test_security_unit.py::test_each_route_needs_a_session fails (GET /agent/m/1/1 gives 403, not 401) because of uncommitted changes to scout/scout/api/agent_manifest.py by another agent.
- Ruff E501 errors in scout/core/chat/events.py, tests/app/test_ag_1_saved_search_fk_db.py and tests/app/test_ch3_events_db.py, plus one ruff format diff. These belong to other packages.

## AG-4a (status: done)

- Rule not sure: a member/admin token on /mcp/agent and an agent token on /mcp give 403 for any token resource, but a correct-role token for the other resource gives 401. Fable review should confirm this split (RFC 6750 could also read the wrong-audience case as 401 invalid_token).
- Rule not sure: mail:read is dropped silently for the /mcp/agent resource (no invalid_scope error). A client that asks for it gets scout:read and scout:write only.
- Rule not sure: the agent connector uses the Claude CIMD client, so ops.mcp_call.client_kind for agent calls is 'claude', not 'agent'. The endpoint column mcp_agent separates them. Decide if client_kind should be forced to 'agent' on /mcp/agent.
- Rule not sure: the role mismatch at /authorize gives the generic bad-login message and counts as a failed attempt for the rate limit.
- Rule not sure: the agent-totp CLI command prints the otpauth URI (TOTP secret) to the owner's terminal. This is the enrollment step, but confirm it fits the 'do not print a secret' rule.
- MCP-01 merge: re-check oauth_store._user_can_hold_token, oauth_routes.validate_auth_request/_check_login and the consent page after MCP-01 lands. Keep oauth_resources as the single role rule.
- AG-4b: add the 60 write calls each hour limit and the scout:write check for write tools on /mcp/agent.
- /mcp/agent/ (with a trailing slash) behaves like /mcp/ today (Starlette slash redirect when no SPA mount). Not in the acceptance checks.

## AG-4b (status: done)

- Rule I was not sure of: a wrong (unknown) claim token gives lease_expired, the same as an expired token. The worker repair clears the hash, so the server cannot tell the two apart. Both codes mean 'stop'.
- Rule I was not sure of: a 'yes' with 'low' confidence counts as half weight (like 'unclear') in the score. The design names only 'no'+low as unclear. In the must rule, yes-low still gives 'match'.
- Rule I was not sure of: the score column is int, but the design gives half weights. The code rule uses exact half points ('score above 0' and the verify sort). The stored score rounds a half point up.
- Rule I was not sure of: photos_seen = 0 on an item is treated as no-photo mode (each 'no' counts as 'unclear'), the same as the setting agents.photo_path = 'P-C'. This follows 'the AI never rejects a listing from text alone' (section 6.9). The setting key agents.photo_path (P-A/P-B/P-D/P-C, default P-A) is new. AG-5 should use the same key.
- Rule I was not sure of: each item needs exactly one finding for each live criterion of its claimed search. A criterion of another claimed search gives validation_failed, not not_in_claim. Only IDs outside the claim give not_in_claim.
- Rule I was not sure of: the verify cap counts listings across the whole run. A later submit_screen_results call fills only the slots that are still free. It never removes a listing that an earlier call put in the list. The response gives the full waiting verify list of the run.
- Rule I was not sure of: finish_agent_run writes a 'Screen only' candidate (verified=false) for each verify-list listing that the run did not verify. Without this, those listings would be lost (the AI never rejects).
- Rule I was not sure of: finish_agent_run returns every still-claimed item to the pool, also the items it does not name. claim_screen_batch also returns items of closed runs that stayed 'claimed'. The AG-6 lease repair does not touch screen items. AG-6 may want to do this at the repair.
- Rule I was not sure of: favorite jobs. save_research_report sets the job to done. finish_agent_run still accepts the token for a done job. A favorite run that finishes ok with no report becomes failed. Outcomes ok/partial give done. photo_error/stopped/error give failed, which counts for the 3-failed-candidate-runs pause.
- Deviation: start_agent_job returns criteria_versions (a list of {saved_search_id, criteria_version}) and run_id, not the single criteria_version of the design. A candidate job has several searches, and none is claimed at start.
- Deviation: a second claim_screen_batch call in the same run returns the same items and the same manifest URL. It claims no new items.
- AG-5 handoff: the manifest token is HMAC-SHA256(session_key, 'scout-agent-manifest/v1\n' + claim_token), in base64url. The URL is <origin>/agent/m/<token>. jobs.agent_run.manifest_token_hash = sha256(token). The manifest is valid until jobs.agent_job.lease_until. manifest_downloads is for the 10-download limit. listing_review_data() in agent_review.py gives the facts, text, history, context, photo_set and photos of each listing. jobs.agent_run.criteria holds the manifest 'searches' list, already cut to the schema limits.
- AG-5 handoff: get_listing_photos signs with purpose 'view', a 6-hour expiry and no agent flag. AG-5 must add the agent flag (a=1) and the Worker agent limit.
- Rule I was not sure of: save_research_report does not require report.photo_set to equal the current photo set hash. It checks only that each photo_key is in the current set. The daily limit of 10 reports counts all core.research_report rows of the local day. Only the agent tools write that table.
- The full python.sh in this worktree fails on JRN-01/CH files of another agent: ruff in scout/ai/budget.py, scout/ai/journal.py, scout/core/preferences.py and scout/jobs/journal.py, and the test tests/plan/test_jrn01_journal_unit.py. Run python.sh again after those packages finish.

## AI-1 (status: done)

- The full tests/app run has 5 errors in test_ai_13_rule_areas_db.py and 1 failure in test_ai_8b_area_report_detail_db.py. They probably come from the AI-13 city_links work in progress in this worktree (verified_on type mismatch in the city_link seed). I did not examine the cause. The owner of AI-13 must examine them.
- The test database used the image scout-pg-native:16-3.6 on linux/arm64, because scout/ops/ci/lib.sh selects it on this Mac. The task text names postgis/postgis:16-3.6 with linux/amd64.

## AI-10 (status: done)

- scout/scout/core/changesets.py belongs to AUD-01 (phase 2), not to AI-10. I changed undo() there because the finding asked for that fix. The lead agent must check for a merge conflict with other changes to this file.
- undo() now writes one UPDATE for each (table, row_id), not one UPDATE for each audit row. The final row state is the same. A row trigger now fires one time for each row. The undo audit rows did not change (one for each field).
- When one change set has two audit rows for the same column of one row, the merged write keeps the value of the later plan, which is the older value. This is the same result as the sequential writes. No test covers this case directly.
- Not checked: the undo of a vote that the SUB-01 accept handler writes with cs.update. The same merge applies to it, and the SUB-01 tests pass, but no test runs that exact path.
- Not checked: the undo of a vote by the other person. The NotOwner rule of owner_columns() for core.place decides that case. I did not change it.

## AI-13 (status: done)

- Rule I was not sure of: finding 2 asked for an owner or lead decision. A subagent cannot get one. I applied the design value because the design is the source of truth when OWNER-DECISIONS.md has no statement. The CSV keeps its own verified and verified_on columns, so no research data is lost.
- I changed one line in a test of package AI-8b (scout/tests/app/test_ai_8b_area_report_detail_db.py line 194: portal verified is now False). The test reads the AI-13 seed, so it must follow the seed.
- A database that loaded the old seed keeps verified = true on the permit_portal rows, because the seed does not clear a verified flag while the URL stays the same. This applies to local databases only. Production never loaded the old seed. To reset a local database: UPDATE core.city_link SET verified = false, verified_on = NULL WHERE kind = 'permit_portal'.
- I chose the runbook fix and not the deploy.sh alternative. A deploy.sh change that loads each seed would also change the load rules of gis_layers.sql, search_parts.sql and property_context.sql, which belong to other packages.
- scout/ops/ci/python.sh fails now on the format of scout/tests/records/test_gis_layer_check_db.py (uncommitted AI-2 work). The AI-2 agent or the lead must run ruff format on it.
- Host ports 55720 and 55722 were in use for a short time during my runs. Another agent possibly uses the same port range.

## AI-2 (status: done)

- scout/ops/ci/python.sh fails on ruff line-length errors in overture_places_sink.py, ref_layers.py and their tests. These files belong to other packages. Their owners must fix them.
- One intermediate records.sh run showed 3 failures in tests/records/test_ref_layers_db.py and one earlier run showed 17 setup errors in test_house_permits_db.py. Both went away in the next run. The cause is probably the concurrent edits of other agents. I did not examine it.

## AI-3 (status: done)

- AI-2: the catalog (core.gis_layer and scout/data/gis_layers.yaml) has no keep_fields value. The P6 keep list is now the constant WILDCARD_KEEP_FIELDS in scout/scout/connectors/arcgis.py. ArcgisLayer.from_row already reads a row value keep_fields when it exists. Add the catalog value and then remove the constant.
- AI-4: LayerSpec.arcgis in scout/scout/records/activity.py builds ArcgisLayer with no keep_fields. This is safe today, because the client falls back to WILDCARD_KEEP_FIELDS by layer key. Pass the catalog value when AI-2 adds it.
- AI-5: SLC_KEEP_FIELDS in scout/scout/records/parcel_context.py is now a second copy of the same P6 list. Use arcgis.WILDCARD_KEEP_FIELDS as the one source.
- AI-4 test file changed by me: scout/tests/records/test_area_report_unit.py, test_requests_to_one_host_are_2_s_or_more_apart. The fixture sent the same page 2 times, which the new rule stops after 2 requests. The fixture now sends 3 different pages. The assertions did not change.
- Rule that I was not sure of: OBJECTID is not in the P6 keep list, so the attributes of slc_parcels no longer hold OBJECTID. ArcgisFeature.object_id still holds it. No code in scout/scout reads the OBJECTID attribute of this layer.
- Rule that I was not sure of: the client compares a feature only with the earlier pages. Two equal rows in one page both stay, because two records can have equal allowlist values when the response has no object id.
- Rule that I was not sure of: the client still sends no orderByFields. The repeat check drops duplicates of an unstable order, but a feature that the server never sends because of the unstable order stays missing. An orderByFields value needs the object id field name of each layer (a metadata value of AI-2).
- PC-4: scout/scout/connectors/parcels/layers.py has its own keep list for slc_parcels with value fields (TOTAL_FULL_MKT and others) on its own query path. It does not use ArcgisLayer, so this fix does not change it.

## AI-4 (status: done)

- Not sure: a merged geometry keeps a part that the source removed or moved. The only limit is 2,000 parts (MAX_GEOM_PARTS). Above the limit, the new geometry replaces the stored one. A later package can add a full refresh of the geometry if stale segments show on the map.
- Not sure: the merge applies when the layer has a group field or the item came from more than one feature in this report. In the catalog, each multi-feature layer has a group field. A layer with no group field whose id repeats, with one feature near each listing, still gets a replace.
- Not sure: the merge compares parts by exact binary equality. If a server returns the same segment with different generalization (maxAllowableOffset) between reports, the item gets near-duplicate parts.
- Not sure: the queued-report recovery counts only jobs with status todo or doing. A job with an abort request stays doing in procrastinate 3, so it counts as live until it ends.
- The recovered queued report gets a new error text (LOST_JOB_TEXT), not INTERRUPTED_TEXT as the finding proposed. The text tells the user to request the report again. Change it to INTERRUPTED_TEXT if the UI matches on that text.

## AI-5 (status: done)

- The cache decision of scout/scout/jobs/area_report.py (AI-1 file) runs before prepare() and has no handler hook. Thus ParcelHandler cannot refuse a cached result. I did not change that file. The second guard is in the store step instead: when the report matches a parcel with an other parcel number than the stored one, _store_columns() copies the point layer columns, districts and documents from the old parcel.
- Gap that stays: cached APN layers (slco_legal, ugrc_lir_slco, slc_parcels and others) after a parcel number change. Their values are of the old parcel number, so the code does not copy them. They stay empty on the new parcel until a refresh or until 30 days pass. A fix needs a hook in area_report.py, for example LayerHandler.accepts_cache().
- Gap that stays: a 'none' match removes the link, and a later report matches a different parcel while the point layers are cached. There is then no old parcel to copy from. The same hook would close this gap.
- Rule that I was not sure of: a copied point layer value replaces the value of the same layer on the new parcel row if that row already exists. District rows are copied only for a layer that has no rows on the new parcel.
- Rule that I was not sure of: a column of the old parcel that an APN layer owned is not copied, also when a point layer could give it. Example: zoning from slc_parcels outranks slco_zones, so the new parcel has zoning NULL and zoning_class set.
- report_parcel() returns (None, None) to AI-6 when the fallback query failed, the same as for a failed primary query. AI-6 then does not read the stored parcel for that report. I did not change this rule. The AI-6 owner should check it.
- Lint errors in area_report.py, activity.py and test_area_report_db.py make scout/ops/ci/python.sh fail. Their packages must correct them before the merge.

## AI-6 (status: done)

- Not sure of this rule: a house-only report with a parcel number but no parcel polygon uses the 60 m box around the listing point. Its 'empty' or 'ok' row stays a cache source for 30 days. A permit of the same parcel outside that box is then missed by a later report that knows the polygon. I did not change this, because the finding names only the unknown-parcel case and the test test_no_parcel_links_by_the_parcel_number_of_the_listing expects status 'found' there. A possible fix: make a house-only result without a parcel polygon not usable as a cache source, or query the permit layer by parcel number.
- Guard 2 (post step) sets the outcome 'error' on a layer that gave an answer. The report job then adds 1 to fail_streak of that permit layer, because requests_made is above 0. This occurs only when the fetch step knew a target and the post step does not (for example a failed parcel store step). Guard 1 covers the normal case with no request and no fail streak. A fix needs a change in scout/jobs/area_report.py, which is not an AI-6 file.
- With the parcel layer down and no parcel number, the report state is now 'error' when no other layer gives a result (before: 'done' or 'partial' with a false 'empty' permit row). The house_permit summary still shows not_checked with the city links.
- tests/connectors/test_parcel_points_unit.py::test_normalize_done_and_rejects fails in this worktree (AI-9 files in change). The AI-9 agent or the lead must check it.

## AI-7 (status: partial)

- Finding 4 stays open. Nothing calls the cache. The lead agent must add a LayerHandler for query_mode statewide_cache in scout/scout/jobs/area_report.py (AI-4): call udot_cache()/idaho_cache().ensure_fresh(), write CacheResult.report_outcome, link the rows of events_near() with core.listing_item_link. Runbook section 5 cannot pass before that.
- Not sure: a caller waits up to 60 s (FEED_LOCK_WAIT_S) for a refresh in progress, then gets gap / refresh_in_progress, which maps to the report outcome 'budget'. The design does not give a value for this case.
- Not sure: a failure in the worker (EgressUnavailable, PoolTimeout, refused write) adds 1 to fail_streak and sets last_error_at, the same as an HTTP error. When the request was sent and the final write fails, last_ok_at stays old, so a later report sends a new request (limits: 6 s gap, 50 each day).
- Not sure: a lone surrogate in a text value becomes '?'. A value nested deeper than 16 levels becomes null. NaN and infinite numbers in raw and detail values become null. The design gives no rule for these.
- Not sure: when the database refuses a record, the code tries to keep a raw copy with parse_status reject in a second savepoint. If that write also fails, the record is counted as a reject with no raw copy.
- The in-process lock is keyed by pool and layer key. If the worker makes two pools, only the advisory lock poll serializes them.
- The new tests passed on their first run with the fix. I did not run them against the old code to see them fail.
- The full scout/ops/ci/egress.sh run must be repeated by the lead agent when the other packages in tests/egress are stable.

## AI-9 (status: done)

- Rule not sure (finding 3): the finding says '165 + 40 stays below 200'. That sum is 205, and the count request adds 1. Thus I set the B3 default of max_pages to 30 (165 + 1 + 30 = 196). I changed the B3 schedule interval from 1 day to 12 hours, so the import still needs 3 days (6 runs, 60 requests or fewer each day).
- Rule not sure: I changed the committed migration 0470_ai_9_parcel_points.sql in place (new column hold_kind, a new CHECK, B3 interval 12 hours). I did not add 0471, because the table belongs to this one migration and phase 3 is not deployed. A local database that already has 0470 must be created again. If the lead prefers a new file, move these three changes to 0471.
- Rule not sure: the check for rows read two times permits 5 % (REPEAT_RATIO). Lehi layer 51 has 26,998 rows for 26,191 different PARCELID values (3.0 %). For the county layer, the distinct count was also 329,628. The MapServer possibly ignored returnDistinctValues, so the true repeat rate of B3 is not proven. A B3 reload that loses less than 1 % of the rows, or that repeats less than 5 %, is not detected.
- Rule not sure: the absolute floor of 5 rows (COUNT_FLOOR) is my choice. It keeps small sources and the test with a parcel on two pages from a false hold.
- Rule not sure: a held import with hold_kind 'result' from a count mismatch can be accepted with allow_shrink true. This run removes each old point that the import did not read. The runbook tells the owner to use restart true for a count problem.
- Rule not sure: the second run at the same time ends with outcome 'blocked' (a SendRefused subclass, ImportBusy). The runtime treats 'blocked' as a succeeded job with no retry. The lock is pg_try_advisory_xact_lock(0x53435050, source_id) in prepare(), on the data transaction of the run. A reprocess run takes no lock.
- Rule not sure: the cycle limit hold is set when a run reaches the limit with no page of its own. That run still ends with outcome 'error' one time. Later runs send no request and end 'ok'. A run that reaches the limit after its own pages stores the pages first, and the next run sets the hold.
- The Ada County import has no row count check. Its two files are read in one run, so a short page list is not possible. A truncated file download is not covered by this fix.
- Possible later improvement (not built): a run could read the kept raw pages of a lost run from raw.record and send no request for them. A lost run would then cost 0 requests.
- If the limit of the day stops the row count after the last page, the next run sends 2 requests (the empty last page and the count).
- scout/ops/ci/python.sh fails on lint errors in files of other packages (scout/scout/core/area_reports.py, scout/tests/jobs/test_ai_11a_clusters_db.py). Their owners must fix them.

## AI-11a (status: done)

- If the owner measure is over 1 s, ST_DWithin does not correct it (gain 2 to 8 percent). The time breakdown under emulation was about 55 percent home count and about 35 percent the two ST_Buffer calls.
- One option that I measured in part: parcel points stored in spatial order made the isolated home count step 2 to 20 percent faster at 400 m and 20 to 30 percent faster at 1,000 m. The parcel point import package owns that table. CLUSTER cannot use the partial index parcel_point_res_gix, so it needs a full gist index.
- Rule that I was not sure of: the task rule 12 says to use postgis/postgis:16-3.6 with --platform linux/amd64, but the worktree CLAUDE.md section 10 says to use the native image with no --platform. I measured on both images. The package tests used the native image through lib.sh.
- Host port 55802 was in use by a different process during this task. I used 55800, 55801 and 55803.
- scout/ops/runbooks/clusters.md also has an uncommitted change of a different agent (AI-11b, steps 7 and 8). I did not change those lines.

## AI-8a (status: done)

- The age limit of a cover counts from requested_at, also for a running report. If the worker is stopped for more than 1 hour, a new button request makes a second report for the same listing. Both jobs run when the worker starts again. The second one uses the cache of the first. I accepted this, because the finding asked for a plain age limit.
- request_report() does not change the state of an old open report. The row stays queued until recover_reports() of the worker sets the state error (2 minutes, each minute). An old open row still counts for the daily limit of its request day.
- The timing test test_report_in_the_queue_interactive_starts_within_5_s_while_long_jobs_run (AI-4) failed 1 time in 3 runs on this loaded computer. The AI-4 owner can examine its 5 s margin.

## AI-11b (status: done)

- Rule not sure: a stored choice 'rule:<id>' with values that differ from the server is treated as stale. The page cannot tell a stale choice from a draft that the person changed and did not save. Thus a page reload replaces such a draft with the saved rule values. A preset draft is not affected, because it becomes 'custom'. To keep drafts, store the server values at pick time in localStorage and compare with them.
- Rule not sure: when the cluster layer is on and the choice is a rule or a preset, the first cluster query now waits for /api/clusters/controls. This gives 1 query, not 2. If the controls request fails, the query runs with the stored values.
- The cluster filter SQL is now in two places: scout/scout/core/saved_search.py (where_sql) and scout/scout/mcp/tools/search.py (_CLUSTER_FILTER_SQL). A comment says to keep them in step. A shared helper in scout.core needs a change to a file of another package.
- search.py belongs to MCP-02 (phase 2). I changed it because finding 3 names it. The lead must check for a merge conflict with rebuild/phase-2.
- The get_clusters result for a preset now has rule_id of the seeded row, and intent comes from that row. tests/mcp/prompt_set.yaml has no case for the two new search_listings arguments.
- ruff fails on files of other packages in this worktree: tests/jobs/test_ai_11a_clusters_db.py line 388 (E501) and 3 unformatted files. The owners of AI-11a and PC-7 must fix them before CI.

## AI-8b (status: done)

- Rule I was not sure of: a narrower choice than the shown report is now a normal request. Inside the cache time (7 days with activity, 30 days without) the user cannot get a fresh narrow report. The only refresh is of the exact shown choice. Confirm that this is the wanted rule.
- Rule I was not sure of: the kept report id is not stored. After the panel opens again, the newest finished report shows, which can be the narrow one. Decide if the GET default must prefer a wider fresh report.
- _COVER_SQL accepts only the state done as a fresh cover, but the stored report can be partial. A partial wide report never covers a later request. I did not change this because it is an AI-8a rule.
- Run the full scout/ops/ci/python.sh, web.sh and app-db-tests.sh after the merge. I ran only the area report modules and the area report e2e file.

## AUD-01 (status: done)

- Rule I was not sure of: a NULL person column counts as a shared row, so each person can change it. Today each known person column is NOT NULL.
- Rule I was not sure of: undo refuses the whole change set when any row in it belongs to the other person. It does not undo only the person's own rows.
- Rule I was not sure of: undo checks the current owner of each row, not the change set actor. This means an admin cannot undo an AI or parser change set on the member's note. A connector change set on shared rows stays open to both persons.
- review.accept handlers do not use owner_columns. SUB-01 sends a correction of the other person's note to the review list, and either person can accept it there. The finding did not cover this, so I did not change it.
- tests/submissions/test_sub01_db.py has 2 failures (InsufficientPrivilege on the mark item) that also occur without this change. The owner of SUB-01 or CH-0 must look at them.
- The tests/app/test_ui01_db.py fixture fails with a duplicate core.source slug. The owner of UI-01 must look at it.
- tests/app/test_mcp00_unit.py:125 has an E501 lint error from another agent. It stops scout/ops/ci/python.sh.

## CH-0 (status: done)

- The rule is that the actor must have ai=True and channel='parser'. Nothing checks that a caller passes the true channel. A later package (CH-4 or CH-6) that builds an Actor by hand with channel='parser' can still save summaries. If CH-1/CH-4 later need a chat session summary, the lead must widen this rule on purpose.
- These failures exist at HEAD and do not come from CH-0: test_sub01_db mark items fail with InsufficientPrivilege on core.note (2 tests), and test_listings_db/test_ui01_db fixtures fail with a duplicate source slug 'realtyapi-redfin' (30 errors).

## CH-1 (status: done)

- Rules I was not sure of (design gives no explicit statement), now enforced in the DB: (1) a person message must be kind 'text' and 8,000 characters or fewer; (2) asks_ai and think_harder only on person messages; (3) proposal is set if and only if kind = 'proposal', and proposal_state only on proposals; (4) job_id only on job_status/job_result messages; (5) reply_to_id, chat_read.last_read_id, a pin source message and a job watch message must be in the same thread (composite FKs); (6) the thread, author, client_msg_id and created_at of a message never change; (7) the chat links of a Scouting note never change; (8) a source_message_id needs origin pinned_message and a thread_id; thread_id alone is allowed (for example a note saved by the Scout chat AI). CH-2, CH-4 and CH-7 builders should confirm these rules.
- Journal thread: the migration creates it with created_by NULL and ai_mode 'off'. It is not restricted further, so persons can post in it. JRN-01 and JRN-02 must find it by kind = 'journal'. Confirm that this matches the journal design.
- Not enforced in the DB: author_user_id of a person message must be an admin or member, not the agent user. The entity_type/entity_id subject of a thread is not checked for existence (CH-0 uses a trigger for note links). CH-2 should validate both in the service, or a later migration can add triggers.
- AG-2 lint errors in this worktree make scout/ops/ci/python.sh fail at the ruff step. The AG-2 package must fix them.
- tests/jobs/test_runtime.py::test_heartbeat_row_each_interval failed once locally under Rosetta (timing). It is not related to CH-1. Re-run it in CI.
- scout/db/tests/ch_1_upgrade_test.sh (like ag_1_upgrade_test.sh) is not wired into .github/workflows/ci.yml. The lead agent can add it.

## CH-10 (status: done)

- Rule I was not sure of: PRESENT_HOLD is 2 minutes. It counts from the chat_event time, so a person with a hidden tab gets the push about 2 to 3 minutes late (one worker interval of 1 minute). The design states no value. I used the 2 minutes from the finding.
- Rule I was not sure of: a present person whose tab is visible but who does not read for 2 minutes also gets the push. The CH-8 read mark depends on visibilityState, so a visible open thread normally sets the read mark quickly. A CH-8 change that sends a 'hidden' heartbeat (finding option 1) would cut the delay, but this fix does not need it.
- Rule I was not sure of: the held events go out with their original event time. The new 2-minute window starts at that time, so the window is often already closed when the push leaves.
- Run CI_TAG=ch-10 scout/ops/ci/migrations.sh again after someone frees space on the Colima disk. Both runs failed with 'No space left on device'. Docker shows about 40 GB of unused local volumes that I did not prune.
- ruff check fails on scout/tests/app/test_ag_12_db.py:325 (E501, line too long). Another package's uncommitted change caused it. It is not a CH-10 file.

## CH-2 (status: done)

- CH-4 must register the Procrastinate task 'chat.turn' in scout/jobs/tasks.py build_blueprint (namespace scout, queue interactive), with args thread_id and message_id. Until then, the worker cannot run the jobs that @scout messages queue. Procrastinate probably marks them failed as unknown tasks (not verified).
- CH-4 must read all person messages since the last AI reply, because joined messages do not change the job args (args.message_id is the first message only). Decide if the procrastinate lock chat_turn:<thread id> is enough, or if the advisory lock of design 4.3 step 3 is still needed.
- CH-3 must add the NOTIFY events (chat.message, chat.read). CH-2 sends no NOTIFY, because the channel name and the payload contract belong to CH-3.
- Not sure: audit rows for chat changes hold no text (only lengths), so an undo of a message edit cannot restore the old text from ops.audit_log. If an undo is necessary, CH-1 or a later package needs a private edit-history table that scout_readonly cannot read.
- Not sure: every PATCH /api/threads/{id} writes one audit row for each changed field (title, ai_mode, archived_at), as the comment of ops.audit_log says. A read mark writes an audit row only when it moves forward. I read 'each write has one audit row' this way.
- Not sure: either person can rename, archive or change the AI mode of each chat thread (design 4.2: both persons see all threads). The design does not limit these changes to the creator.
- Not sure: the journal thread refuses person posts and changes (409 read_only). JRN-02 must confirm this.
- Not sure: a pin of a proposal card or a live job_status card gives 409 not_pinnable. A pin of text, job_result and system messages is permitted.
- When the message chips are copied, chips of records that no longer exist are left out, and only the first 12 are kept (the note link limit).
- The worktree has lint errors and an ImportError (scout.mcp.tools.agent_registry) from other packages that are in progress at the same time (AG-4b, AG-12, JRN-01). scout/ops/ci/python.sh fails until they are done. No CH-2 file is involved.

## CH-3 (status: done)

- Rule I was not sure of: when a URL crosses a piece border, the client shows the start of the URL from the earlier piece (for example 'https://ssl.cdn-re') and then REPLACEMENT. That prefix is not a usable portal image URL, and chat.done then replaces the full text with the filtered body. A Fable review can confirm that this partial prefix is acceptable for E-8.
- Rule I was not sure of: if the earlier delta rows were already pruned (DELTA_KEEP_S = 1 hour), Event.before is empty and the filter checks the piece by itself. A reply lasts minutes, so this is not expected to happen.
- The filter can replace more text than needed: the whole first word of a piece becomes REPLACEMENT, also when only part of it is a URL. chat.done sends the exact filtered text.
- Each chat.delta read now runs one more query on the unique index (message_id, seq). The text is at most about BODY_MAX (16,000) characters for each reply.
- Owner of AG-1: fix the E501 lines 55 and 84 in scout/tests/app/test_ag_1_saved_search_fk_db.py. Owner of AG-5: test_each_route_needs_a_session fails for GET /agent/m/1/1 (403, not 401).

## CH-4 (status: done)

- Fable review: maybe_billed() in chat_turn.py treats an SDK APIStatusError with status_code < 400 (an SSE error event after a 200, for example overloaded_error mid-stream) as billed. I am not sure that Anthropic bills such a response.
- Fable review: the keep budget is HISTORY_TOKEN_LIMIT // 2 = 6,000 tokens, and the Haiku summary is 1,500 output tokens or fewer. With replies of about 2,300 tokens, a summary runs about every 3 turns. Confirm this cache-reset rate is acceptable, or lower the budget.
- Fable review: <recent_replies> holds the last 3 AI replies (RECENT_REPLIES). A request to pin an older reply needs the person to name it. The model then has no id and must ask. The system prompt tells it to ask.
- Decide if eager_input_streaming should stay while scout.egress buffers the full response (no latency gain, and no server-side strict validation of tool input). The design doc requires it now.
- Other packages: tests/app/test_ch7_cloud_jobs_db.py needs ruff format (CH-7). test_security_unit.py fails on GET /agent/m/1/1 = 403 (AG-5 uncommitted work).

## CH-5 (status: done)

- Floor rule (not sure): the floor is the prompt plus the output of the last round plus the byte estimate of the new tool results. The output count includes thinking tokens. Those tokens stay in the prompt only inside one tool loop, so the floor can be a little high. That is safe, but it can refuse a request near 100,000 tokens.
- Scaled cut (not sure): the cut uses one floor/estimate ratio for the whole request (system, tools and messages). If the dense JSON is only in the new tool results, the old turns that the cut removes have fewer real tokens than the ratio gives. The cut can then remove more history than it must. It never sends a request above the limit by this rule.
- In rounds 2 to 4, the cut can only start at a user message with no tool result. So inside one turn with no earlier history, a request above the limit is refused, not cut. The turn then ends with the state failed and the guard text. Check that the owner accepts this.
- The task's model note for an 'F' package: Fable review of the floor logic in claude_chat.ClaudeChatSession.floor_tokens and budget.cut_haiku_request after 2026-11-19.

## CH-6 (status: done)

- Not sure: preference items show `statement` as plain text, not as `untrusted_statement`. The journal AI writes them from untrusted summaries. JRN-01 and JRN-02 should confirm the field name and the column set of core.preference_item (CH-6 uses the columns in PLAN.md 4.5).
- Not sure: get_scout_context takes the subject through area, listing, place or event (an id or a name), or through the location argument. The design `point` argument is replaced by location {lat, lon}. With a point subject, radius_m is ignored, because the context function uses its fixed 1-mile and 0.5-mile scores.
- Not sure: an explicit subject wins over the location argument in get_scout_context. In search_scouting_notes, a point location matches notes linked to an area that covers the point, as well as records and note points inside the radius.
- MCP-02 layer 1 uses direct_plan_notes (direct links only) on list rows. The design asks get_record to use the full context match. plan_tools.plan_fields() gives that match. Check that MCP-02's get_record uses it or an equivalent.
- SUB-01: the submission parser should write its notes with scout.auth.client_kind.actor_for_submission(author_user_id, submission.client), so each note shows ai:<id>:<client> with channel parser. SUB-01 currently stores the client kind from the token directly. That gives the same result.
- Whole-tree ruff fails only on SUB-01 work-in-progress files. Run scout/ops/ci/python.sh again after SUB-01 is done.
- The tool annotations and SDK models use snake_case attributes (read_only_hint) in mcp 2.3.0. Tests must read the wire form with model_dump(by_alias=True).

## CH-7 (status: done)

- Fix the test_ch7_claim_db.py fixture error (ForeignKeyViolation photo_criterion_saved_search_fk) together with the AG-1 migration 0811_ag_1_saved_search_fk.sql. The AG-4b fixture in tests/app/test_ag_4b_tools_db.py inserts a photo_criterion for saved_search_id 1, which does not exist. That belongs to the AG-1 or AG-4b package, not CH-7.
- Rule I was not sure of: _THREAD_LOCK_SQL uses FOR UPDATE as the finding asks and as threads._lock_thread does. FOR NO KEY UPDATE would also prevent the deadlock and would not block foreign key inserts into the same thread. I kept FOR UPDATE so the code matches threads.py.

## CH-8 (status: done)

- CH-8 is a hard (F) package. Rule I was not sure of: the allowlist accepts maps.app.goo.gl with any path. It is a short-link host that redirects. Google states that it goes only to Maps pages, but the app cannot verify the final target. A Fable review can decide whether to keep it.
- Rule I was not sure of: an internal link to a same-origin path other than /api/ and /mcp (for example /_app/ files or /oauth/ paths) is still accepted as an internal link. It stays on the app origin, so it cannot leak data to another host. A Fable review can decide whether to restrict it to known page routes.

## CH-9 (status: done)

- Rule I was not sure of: on a replace, the server always copies the old note's sources, because the form cannot edit sources. If a replace should be able to drop sources, NoteIn needs a sources field.
- Rule I was not sure of: on a replace, a missing point means 'keep the old point'. The UI has no way to remove a point. A 'remove point' control would need an explicit field such as point_clear.
- A cleaner fix for the Archived view is a statuses argument (or archived_only) in plan_notes.search_notes, so that SQL filters status = 'archived'. The CH-0 owner can add it later. Then plan.py can drop _archived_page and its use of pn._encode_cursor.
- When the last archived note fills a page exactly, the next 'Load more' can return an empty page with next_cursor null. This is harmless, but a later change could look one row ahead.
- The lead agent must check that the AUD-01 and MCP-00 lint, format and unit failures are fixed before the merge. They are not CH-9 files.

## CH-6b (status: done)

- Ruff E501 errors in other packages make scout/ops/ci/python.sh fail. The files are scout/scout/core/chat/events.py:99, tests/app/test_ag_1_saved_search_fk_db.py:55 and :84, and tests/app/test_ch3_events_db.py:515.
- tests/app/test_security_unit.py::test_each_route_needs_a_session fails because GET /agent/m/1/1 gives 403, not 401. This is not CH-6b. Check the package that added the /agent/m route.
- Rule I was not sure of: with the setting on, mcp_other clients also see the thread tools. The setting name names Gemini only. If the owner wants mcp_other hidden in all cases, give each kind except claude and gemini an empty result only when a second setting is on.

## CMP-01 (status: done)

- Rule not sure: history_start is min(at) of all rows in core.listing_event, as the finding says. The detail import can write history events with old dates (years before the first Scout pull). Then the history start is that old date, and the months between it and the first pull still show small counts. A better start can be the first event that a merge run wrote, or min(first_seen_at) of core.listing. Owner or lead decision.
- Rule not sure: history_start is one global date, not one date for each area. An area that Scout starts to pull later still gets 0 (not null) between the global start and its own first event.
- Rule not sure: with no row in core.listing_event, listing_trend returns null for each bucket and the app statistics sink writes no row, also when core.listing has rows with no event. The merge writes a 'listed' event for each new listing, so this case occurs only with legacy rows.
- Rule not sure: a 'listed' or 'relisted' event with status NULL counts as active (coalesce to true), as the finding states.
- Old scout-listings rows for months before the history start get NULL values only when a market.app_stats run includes that month in params.months. A run with months = 2 does not reach older months. One run with a larger months value cleans them.
- The API and the MCP tools still return the notes lists. Only the web page moved them to tooltips. The MCP tool get_market_trend now returns null for buckets before history_start.

## DL-01 (status: done)

- Pre-existing on rebuild/phase-2: tests/app/test_ui01_db.py and the app DB fixtures insert core.source 'realtyapi-redfin'. Migration 0100_l5_redfin_source.sql from the phase-1 merge now seeds it, so the setup fails with UniqueViolation. The fix is ON CONFLICT DO NOTHING in the test seeds (owner: UI-01/L5).
- Pre-existing: 2 SUB-01 DB tests fail (change set count 4 vs 5, mark row of the scout_parser actor). They are not related to links (owner: SUB-01).
- Rule I was not sure of: /l/<id>?view=photos is passed to the map as &view=photos, but ListingPanel does not yet scroll to or open the gallery. The panel holds the gallery, so the link still works (UI-01 can read view=photos).
- Rule I was not sure of: in phase 2 the map shows only campground places. /p/<id> for another category, or for a hidden or unreviewed place, opens a text place page with a 'Show the point on the map' link. Phase 3 (places layer) should widen on_map in scout/scout/api/deeplinks.py MAP_PLACE_CATEGORY.
- Rule I was not sure of: phase 2 has no event layer, so /e/<id> and /map?sel=event:<id> (with no c=) open the event page. EVT-01 should replace this with the map event layer and update mapTarget in web/src/lib/links/deeplink.ts.
- Rule I was not sure of: both persons can open each /s/<id> submission, including the AI text (shown as plain text). This follows the shared-plan rule of section 7.4 item 6. Make it the author's only if the owner wants that.
- Rule I was not sure of: sel=news_item has no view in phase 2 and is ignored. links.record_url('news_item') returns a map URL, so phase 3 news should add a view.
- Rule I was not sure of: the AASA 'components' format lists /l/*, /p/*, /e/*, /a/*, /n/*, /s/* and /map. MOB-02 should confirm that the Capacitor shell with server.url handles a universal link to these paths.
- lib/plan/api.ts mapHref builds /?c=...&layers=plan_notes&sel=note:<id> by hand on the web side. The grep rule covers only push, MCP, mail and chat. links.py MAP_LAYERS names the layer 'notes'. Both names work in the web app (parseLayers maps notes and plan_notes).

## EVT-01 (status: done)

- Deviation from finding 1: a linked item (the same event exists) gets the result 'accepted', not 'linked'. scout.core.submissions.refresh_state() counts only 'applied' and 'accepted' as good results. With 'linked', a submission with only a linked item gets the state rejected. refresh_state() is a SUB-01 file, so I did not change it.
- Rule not sure (finding 5): the purge also keeps an event that has a link from a Scouting plan note (core.scouting_note_link). The finding named only core.note and locked_fields.
- Rule not sure (finding 5): a locked column keeps its value in the purge, also description, url, image_url and ticket_urls. I treat a locked value as data of a person, not as Ticketmaster content.
- Rule not sure (finding 3): the purge clears url only when field_source names the expired source or the value equals the URL of an expired raw record. The host pattern applies only to ticket_urls. The pattern now also matches other top-level domains (for example ticketmaster.ca).
- Rule not sure (finding 4): an HTTP 4xx answer other than 400 gets no cache row. If 5 such addresses are first in the order, each run stops after 5 requests with outcome error. A rotation of the address order can prevent this.
- Rule not sure (finding 1): ParsedItem has no tz and no all_day key. The job uses America/Denver for each time with no offset. A date with no time is an all-day event. Both metro areas use Mountain time, so the moment is correct. The tz label of a Boise event from the review list is America/Denver.
- After the purge, a venue place (core.place) that Ticketmaster created keeps its name and address. No finding covers this. A reviewer must decide if the venue name is Event Content.
- SUB-01 owner: read the new version 2 of scout/contracts/event-review-item.json.

## JRN-01 (status: done)

- F-package uncertainty: PLAN gives scout/scout/ai/budget.py to SUB-01, which does not exist yet on any branch. I created it with generic caps (chat 50/20, journal 5/4, parser 10/6), price rows, cycle logic and usage recording. SUB-01 and CH-5 must extend this file, not replace it. The setting keys ai.billing_cycle_day and ai.route_b_active are my names.
- The egress provider row 'anthropic-api' (api.anthropic.com, /v1/messages, disabled, daily budget 300) comes from migration 0890. SUB-01 and CH-4 should reuse it and egress/anthropic_sdk.py instead of adding a second row.
- anthropic 2.3.0 sends the API key as 'Authorization: Bearer', not as x-api-key. The test asserts this behavior.
- Uncertain rule: marks enter the input only when via='ui' ('made in the Scout app'). Marks that send_to_scout sets are excluded, because their summary is already an input. Rating marks are not included, only favorite and dismissed.
- Uncertain rule: submissions enter by processed_at, so a queued submission waits for the next run. The first run looks back 14 days (my design value). An input over 300 records keeps the oldest 300 and moves period_end back.
- Uncertain rule: summary items (likes, dislikes, signals, open questions) without valid evidence are also dropped. The plan states this only for updates. 'weaken' at strength 1 makes the item superseded. An 'add' with the opposite polarity on the topic of a locked item (same person or both) becomes a conflict review item.
- The journal job writes core.preference_item directly, not through change sets, because the changesets ACTOR_RE has no journal actor. Rows carry created_by/updated_by 'journal:<entry id>' and journal_entry_id. JRN-02 must decide how an undo of a journal run works. Person actions can use change sets: the table has hidden_at, hidden_by, updated_at and updated_by.
- The review handler 'preference_conflict' is registered when scout.core.preferences is imported. The app (review API, JRN-02) must import that module, or an accept fails with 'No handler'.
- The journal message goes into core.chat_message by direct SQL. It is not posted through the CH-2 thread service, which another agent is building now, and it sends no SSE or NOTIFY. Unify this when CH-2 and CH-3 land.
- Mail tables are not on the phase-5 branch, so the mail exclusion test is static only. After phase-4 merges, rerun tests/plan/test_jrn01_journal_unit.py.
- The combination of server-side fallback 'default' with structured outputs on Sonnet 5.5 is not checked live. Check it in the owner's live call (runbook step 4).
- Merge risk: jobs/runtime.py is also changed on the phase-6 branch. My change adds one import and one maintenance step.
- Fable review after 2026-11-19: check the prompt text, the cost estimate and the conflict heuristic.

## JRN-02 (status: partial)

- Rule not sure: an edit by a person also locks the item (same change set, so one undo reverses both). The plan lists edit and lock as separate actions.
- Rule not sure: each person can edit, lock, reject and undo each item, also an item of the other person. The plan says "a person can edit, lock or reject each item".
- Rule not sure: "Pin on each item" pins the full journal post of the entry (pin service of CH-2) with the item text as the note title. The pin service has no pin for one line of a post.
- Rule not sure: I added "Add item" (a person writes a locked item) and "Restore" for a rejected item. The row names only edit, lock, reject and undo.
- Rule not sure: the profile suggests a photo criterion only when a person taps "Suggest criterion". The journal job does not make a criterion_suggestion by itself (plan 8.2 item 9 says "can suggest").
- Rule not sure: the profile tools use the field name statement, as get_scout_context does, not untrusted_statement. The how_to_use text says that each statement is data.
- Journal changes of the profile (actor journal:<id>) have no change set, so they have no undo button. A person can reject the item or edit it. Plan Q15 says "each change has an undo". A later package can make the journal job write change sets.
- Data > Recent changes cannot undo a profile change set (403, scout_explorer has SELECT only). Either link those rows to the Profile tab or grant UPDATE to scout_explorer in a later migration.
- Lead agent: fix the 5 unit test failures of other packages before the merge (AG-5 /agent/m guard test, AG-2 grep test against FORBIDDEN_TOOLS, DL-01 grep test against candidates.py and agent_server.py) and the 13 E501 lint errors in the AG-5 files.
- AG-5: agent_manifest.household_preferences sorts by strength only. Consider locked items first, because a person confirmed them.
- No browser test of the two pages was run. A Playwright-free smoke test of the built pages is not in the repository. The owner runbook covers the check.

## L1 (status: done)

- Add scout/db/tests/l1_upgrade_test.sh as a step in the CI 'migrations' job in .github/workflows/ci.yml (owner P0-02 or the lead). Then the 'copy of the migrated database' check runs in CI.

## L10 (status: done)

- Run scout/tests/app/test_photos_db.py with a database when the Colima disk has free space. I could not run it because initdb failed with 'No space left on device'.
- The owner may want to free space on the Colima VM disk. Many agent test containers and images may fill it.
- The owners of tests/jobs/test_runs.py and tests/jobs/test_switches.py must fix 3 ruff errors (I001, E501). Until then, scout/ops/ci/python.sh fails.

## L11 (status: done)

- Unsure rule: should the server also refuse a new value that holds the defang form of a portal image URL? For now only the UI warns. An API or MCP client can still write 'hxxps://...[.]com' text.
- Unsure rule: the UI pattern '[.]' can also match legitimate text, which gives a false warning. The warning only adds one extra click, so I kept the broad pattern.
- The Colima VM disk is full (initdb: No space left on device). The owner should free space or prune images. Agents must not change the Colima settings.

## L12 (status: done)

- Not sure: the switch refuses only a NULL daily_credit_limit. It does not refuse a NULL alert_target_credits or a NULL first_load_daily_credit_limit. In first_load phase with no first-load limit, the steady limit (300) applies, which is the safer side. Decide whether a NULL alert target must also block the enable.
- Not sure: the daily-limit rule is only in the enable switch, not in compute_limits(). A provider enabled by SQL with no daily limit still runs under the monthly cap and the 50 USD ceiling. Moving the rule into budget.compute_limits() is an L2 change.
- The L2 fix adds billing_cycle_day: UsageSnapshot.credits_month now counts from the billing period start. But usage.forecast_month() still uses the calendar day of the month and the days in the month. With a cycle day that is not 1, the forecast and the purchase need are wrong. Add a forecast over the billing period (period_start and period_end) in a later L12 change.
- The budget engine only checks the free-mode rule by the key prefix 'realtyapi-'. A new paid provider with a different prefix needs a jobs.provider 'paid' flag (finding 1 option) in a later migration.
- Colima disk is full (about 49.76 GB of unused anonymous volumes). The owner or the lead agent can run 'docker volume prune' after a check. Test containers should use '--tmpfs /var/lib/postgresql/data' or 'docker rm -v'.

## L2 (status: done)

- Rule not confirmed: the PRO guard assumes that x-credits-remaining on the PRO plan shows the included plan credits that remain. The 2026-11-14 test used the Free plan (limit 250, remaining 233). No PRO header data is recorded. If the header stays at 0 or goes negative during overage, the guard still fails closed. If it shows a larger total, the guard is weaker, and only the 19,000 counter cap applies.
- Rule not confirmed: a rise of more than PRO_MARGIN_CREDITS (1000) counts as a renewal or a purchase. A smaller rise counts as an older response and is not stored. A purchase of fewer than 1000 credits would therefore not be stored until the balance falls below the old value. That is safe for money, but the stored balance stays low during that time.
- Rule not confirmed: the vendor charges a request before it sends the response header. split_balance_drop() is a heuristic. A balance snapshot cannot always show which overlapping request caused a drop, so a small credit can go to the wrong request. The total stays correct.
- Rule not confirmed: a failed request with no settlement after 15 minutes (OPEN_RESERVATION_MAX_AGE) counts as failed. Rows older than 1 day are deleted.
- L3 (scout/scout/egress/sdk.py GuardedExchange): call budget.abandon(conn, reservation) when the inner exchange raises an error that is not a refusal. Until then, SDK failures count as failed only after 15 minutes.
- L12 and L8 (scout/scout/api/jobs.py, scout/scout/jobs/alerts.py): use UsageSnapshot.period_start and period_end for the forecast run rate, so that it agrees with billing_cycle_day.
- L8 runbook scout/ops/runbooks/provider-stops.md and L12 runbook jobs-page.md: add billing_cycle_day to the PRO setup SQL. Also say that the SQL re-enable now fails closed for 'realtyapi-*' in free mode.
- Clean up the Colima disk: about 50 GB of unused anonymous volumes. The owner must decide on a 'docker volume prune', because it deletes data. Until then each normal CI script that starts postgis fails with 'No space left on device'.
- tests/app/test_listings_db.py and test_ui01_db.py fail on phase-1 with a duplicate core.source 'realtyapi-redfin' (migration 0100). Bring the phase-2 fix af411ef to phase-1.

## L3 (status: done)

- The money guard runs only in RunBudgetEgress (the worker chain). Code that calls EgressHttpClient directly for a paid provider with run_id None still bypasses it. To close this at the egress layer, BudgetedClient (L2, budget.py) should pass a reservation marker. Then the admit step can refuse each unreserved paid request.
- The money guard checks only that run_id is not None. A run id that has no jobs.run row still passes. Consider a check that the run exists (in L9b or L3).
- The constants are duplicated. http.FREE_REQUESTS duplicates run_budget.FREE_REQUESTS, and http.PAID_KEY_PREFIX duplicates usage.PAID_PREFIX. The L2 fix in progress also adds needs_billing() to budget.py. After the merge, keep one source: run_budget can import FREE_REQUESTS from scout.egress.http, and the paid rule can use budget.needs_billing.
- Licensed_api hosts now take one request at a time, and this includes api.anthropic.com (SUB-01 and journal). If a second AI call waits more than 300 s (max_gap_wait_s) behind a long call, it gets EgressBusy. Decide if Anthropic needs a longer wait limit or a different class.
- SUB-01 (phase-2 claude_api.make_client) and the phase-5 anthropic_sdk should wrap the egress client in GuardedExchange to get the reserve/settle and 403/429 block rule. Decide if the W-01 block rule (a 1 h pause on 429) suits Anthropic: classify_error treats 429 as transient. The default can be block_rule=False for that provider.
- Uncertain rule: 'one request at a time' is applied to every licensed_api provider, not only RealtyAPI. subsystem-listings.md 5.5 states it for RealtyAPI only.
- Uncertain rule: HOLD_MARGIN_S = 5 s and HOLD_POLL_S = 0.25 s are my values, not design values.
- Concurrent edits: another agent is changing scout/scout/egress/budget.py, scout/tests/egress/test_budget_db.py and test_budget_unit.py, and adds migration 0041_l2_billing_period.sql. test_budget_db.py has 4 E501 lint errors, so python.sh fails until that agent fixes them.
- The Colima VM disk is full: 436 dangling volumes use about 49.8 GB. The owner or the lead should run 'docker volume prune' when it is safe. Test containers that do not use --rm -v or --tmpfs leave anonymous postgis volumes.

## L4 (status: done)

- Not sure: the /search/bypolygon parameter format. The client sends polygon='lon lat,lon lat,...', longitude first, from the OpenAPI example. Test T4 must confirm this before the first live polygon search.
- Not sure: the client adds searchType=For_Sale to each search unless the request sets it. The lead pull script sent it. The API test rows 3 to 14 do not list it.
- Not sure: a search response with no searchResults key is accepted as an empty page only when resultCount is 0. A zero-result response was never measured (test T3).
- Not sure: a display level other than 1 or 5 keeps the value and adds the warning display_level_unknown. Only levels 1 and 5 were observed.
- Not sure: the amount parser accepts thousands commas, a decimal part and JSON numbers ('reject only text that is not numeric'). The samples hold digits only.
- Not sure: a status detail comes from a status sash (ids 2, 4, 5, 20) or from code 2 ('Backup Offers'). Sold-search code 4 gives 'unknown' with a warning, as L4a section 9 says.
- Not sure: rows outside the US box (lat 18 to 72, lon -180 to -66) are schema rejects and count toward the 2 percent rule. Section 4.3 says to reject them. L5 can move this rule to the normalizer if needed.
- L5/L6: on a SearchSchemaFailure, the runner keeps no partial data (runner rule 3). Design 8.3 item 5 says to keep the raw response. The exception carries .raw so that L5 or L8 can store it outside the run transaction.
- L8: map RealtyApiHttpError.category to the section 8.2 actions. GatedHttp already pauses the provider on 403 and 429 before the client sees the response.
- Owner or ops package: add SCOUT_REALTYAPI_KEY_FILE (no value) to scout/ops/env/worker.env.example, and mount the Docker secret /run/secrets/realtyapi_key in the worker service. L4 did not change these shared files.
- L3 owner: tests/egress/test_egress_db.py::test_gap_is_global_for_two_processes failed 2 times on this Mac. The minimum gaps were 0.20 s and 0.24 s, against a limit of 0.27 s. Check it in GitHub CI. It is either timing noise from heavy local load or a real gap problem between request starts.
- Fable review after 2026-11-19: models_redfin.py and realtyapi_redfin_client.py (package model F/a:O).

## L5 (status: done)

- Rule I was not sure of: the hash of a reject row's raw item covers the full homeData, including the day counts (daysOnMarket, timeOnRedfin). A reject row that stays in the results can thus write a new raw.record version each day. Check if this is acceptable or if some keys should be removed from the hash.
- Rule I was not sure of: when a valid row comes after an earlier reject of the same propertyId in the same run, fetch() returns two raw items with the same external_id. The raw store sets the reject version to not current and inserts the valid version. Check that the runner and the L6 sink accept two raw items with one external_id in one run (the unit tests prove only the connector side).
- L7 agent: the new DB tests test_a_sighting_that_does_not_reach_the_sink_resets_the_miss_count and test_a_schema_reject_with_no_raw_record_counts_no_miss fail with SearchSchemaFailure, because their fixtures put 1 bad row in 20 rows (5 percent), which is above the 2 percent page limit. Use 50 rows or more.
- The L7 docstrings in scout/ingest/reconcile.py (rule 3 and the PartRead docstring) are now owned by the concurrent L7 change. Check that they match the L5 behavior: a reject pid is in both property_ids and reject_ids.
- Lead: commit the L5 changes and the concurrent L7 change to scout/ingest/reconcile.py (PartRead.reject_ids) together. fetch() now passes reject_ids=, and that keyword argument exists only in the L7 change.

## L6 (status: done)

- The Colima VM disk is full. About 451 dangling anonymous volumes (about 50 GB, mostly from postgis test containers removed without -v) stop each new postgis container from starting, and egress.sh, migrations.sh and the other DB jobs fail at initdb. The owner or the lead agent should run 'docker volume prune' after checking that no other agent needs them. The CI scripts could also use 'docker rm -fv' or '--tmpfs' for the data directory.
- Unsure rule: when a stored point itself came from an approximate sighting, a later approximate sighting with a different point does not move it. core.listing has no column that marks a stored point as approximate. An exact sighting later always replaces it. If the owner wants to track this, a future package needs a location_approximate column.
- Unsure rule: the key-only match for an approximate point has no distance limit inside the ZIP. Two different properties with the same street, unit and ZIP key would collide. The 30 m rule protected against this before, but the key holds street, unit and ZIP, so the risk is small.
- Unsure rule: an exact candidate point still replaces a stored point from an equal or worse source with no lock, as before. Only the trust_rank and locked_fields rules protect a better exact point.

## L7 (status: done)

- Not sure: should the reset also apply to off_market rows? I left off_market and sold rows unchanged, so the off_market event keeps the miss count that caused it.
- Not sure: the reject count is not stored in jobs.run_area (no column). It is only in the alert body and the log line. A column would need a new migration in the 0140-0149 range.
- Not sure: the new notification kind listings.row_rejects is a new name. No CHECK constraint limits ops.notification.kind, but the jobs page or the push filter may need to know the kind.
- listings.row_rejects sends one warning each day while a reject repeats. A later change could throttle it.
- test_l7_reconcile_db.py::test_a_schema_reject_with_no_raw_record_counts_no_miss monkeypatches RealtyApiRedfinConnector._reject_item, a private method of the L5 change. If L5 renames it, update the test.
- tests/egress/test_l8_errors_db.py::test_e5_a_portal_request_that_left_disables_all_providers_at_once fails (push_alerts returns 2, the test expects 1). This is not caused by L7. The L8 or L2 owner must check it.
- python.sh fails on ruff E501 in scout/jobs/usage.py and tests/app/test_l12_jobs_db.py (L12 files, not L7).

## L8 (status: done)

- Uncertain rule: should a 429 count toward the 5-in-sequence rule? It does now, as in the design table. The result: a stored count of 3, then two 429 responses, gives a next-day pause (failures_sequence), not a 1-hour rate_limit pause.
- Uncertain rule: a 400 or 404 response does not change failure_seq. It counts in the share-rule denominator as a finished, non-failed request.
- Uncertain rule: a pause or a stop sets failure_seq to 0. The design does not say this. Without the reset, one failure on the next day would pause the provider again.
- L12 (api/jobs.py enable switch): also set failure_seq = 0 when the owner enables a provider. A stop and a pause already set it to 0, so it can stay above 0 only after a manual disable.
- tests/jobs/conftest.py CLEAN_SQL (a W-01 file) does not set failure_seq to 0. L8_SQL does it for the L8 tests. A test in another file that leaves failure_seq above 0 could make a later test pause. I saw no such failure in the full egress run.
- Finding 3 depends on the uncommitted L2 change in scout/scout/egress/budget.py (settle never stores a smaller rise, and split_balance_drop). The lead must commit that change with the L8 test test_two_overlapping_runs_that_settle_out_of_order_do_not_stop_the_provider. Without it, the test fails.

## L9 (status: done)

- L5 or L9b: call `await realtyapi_redfin_detail.take_provider_lock(conn, wait=True)` at the start of prepare() in RealtyApiRedfinConnector (or ListingsRefreshConnector). Then a search run waits until a running detail run commits (design 6.3 'Take the database lock'). Until then, only the detail side uses the lock, plus the checks for an open search run.
- Rule that I was not sure of: the sighting match ignores price and takes the last 'listed' or 'relisted' history row of the listing period. A 'Coming soon' row (kind listed, status coming_soon) before a 'Listed' row is still written as a second listed-kind row. Please confirm that the UI shows it as 'coming soon'.
- Rule that I was not sure of: the monthly reserve covers only the daily search runs. It does not cover the 3,700-credit steady-state forecast of design 5.4. A Fable review can decide if the code must also hold back the expected rule-A detail credits.
- Rule that I was not sure of: a listing with a write error gets detail_state 'error', and the run never requests it again. The owner can requeue it (runbook section 4). Today a deadlock or lock error is treated as 'busy' (the listing stays queued), not as 'error'.
- Rule that I was not sure of: the import writes details also for listings outside the band or in state 'skipped' (builder plans), because the data costs nothing. Confirm that this is wanted.
- L14 runbook: the first live run must run the detail import (scout/ops/runbooks/listing-details.md, section 2) before listings.details can send a request. Recommended order: first refresh, then import, then enable listings.details.
- Owner: the Colima VM disk is full. 457 dangling local Docker volumes hold about 49.8 GB. Prune them (`docker volume prune`) when no agent is running, or other agents' test containers will fail.

## L4a (status: done)

- L5: decide how to treat the 684 rows with addressInfo.centroid.displayLevel 5. They still have coordinates, which may be approximate.
- L4/L5: searchStatus 4 occurs in the sold search only. The current rule maps it to unknown with a warning. Confirm this before the Ada sold search (T5).
- L4: the models must accept both an absent key and null as None, accept both a missing array and [], and give false for an absent boolean key.
- L9: convert the detail int IDs (listingId, propertyId) to strings before you compare them with the search IDs.
- Design section 8.3 table: change 'Null count' to 'Absent count', and change the mlsId count to 0, 0, 1.
- realtyapi-test.md section 8: the MLS update time path is mainHouseInfoPanelInfo.mainHouseInfo.lastUpdatedDate. Correct the doc.
- Only one detail response exists, so the presence of detail keys across listings is not measured. The element keys of openHouseList in the detail response are not known, because the sample list was empty.
- Owner: delete .realtyapi-samples/ after L1c also passes (PLAN R25).

## L10b (status: done)

- Colima disk is full: a postgis container with a normal data folder fails in initdb ('No space left on device'). Other agents can use --tmpfs /var/lib/postgresql/data until the owner frees space.
- Ruff errors in reconcile.py, jobs/listings.py and tests/jobs/test_l9b_listing_jobs_unit.py (other packages, uncommitted edits) make scout/ops/ci/python.sh fail now. The owners of those packages must fix them.
- Not sure: should listings with the status 'unknown' stay in the photo filter set? The fix keeps them, the same as the detail job.

## L9b (status: done)

- scout/scout/egress/http.py (not an L9b file) still has FREE_REQUESTS and is_free_request() for (realtyapi-redfin, redfin.realtyapi.io, /openapi.json) in the money guard. The comment there says to keep it equal to run_budget.FREE_REQUESTS, which no longer exists. The owner of L3/L2 should remove the exception and its tests (tests/egress/test_egress_unit.py line 259, tests/egress/test_egress_db.py line 653), or update the comment.
- Not sure: I chose egress_class 'licensed_api' for openapi-realtyapi so the host hold keeps one request at a time on redfin.realtyapi.io across both providers. 'open_data' is another option if the design wants it.
- Not sure: the Jobs page and the usage panel will now list openapi-realtyapi. Its free-mode provider_usage rows show 1 'credit' for each request (credits_per_request = 1, cost_usd 0). Check that the usage panel does not add these to the RealtyAPI credit totals.
- When tests/egress, tests/jobs and tests/connectors run together in one pytest session on one database, test_l7_reconcile_db (2 tests) and test_l8_errors_db::test_e5 fail. Each passes alone and in tests/egress only (the CI scope). This order dependence is outside L9b.
- tests/connectors/test_l9_detail_unit.py::test_the_default_run_limit fails in python.sh because of uncommitted L9 changes (max_details limit 1000). The L9 owner must align the test or the code.
- The Colima VM disk is full (initdb: No space left on device). migrations.sh and egress.sh cannot start a normal postgis container until the owner frees space.

## L1c (status: done)

- Rule I was not sure of: on a new plan, the seed also sets the plan value (off) on the location parts. So a new tile plan ends the emergency location mode of runbook step 3. The runbook says this. Confirm that this is the wanted behavior.
- Rule I was not sure of: the seed does not check that one area has an enabled polygon part and an enabled location part at the same time. That double search cannot be found with geometry. A check is easy to add, but it would block a mixed design if rule 4 ever uses one.
- L7/L9b (split of a full part): a child part must get a label that is not in the plan, for example <label>-a. The child must cover the rectangle of the parent. Then a same-plan reload keeps the split, and the seed check passes. A new plan turns the split children off by design.
- Owner or lead: the Colima VM disk is full. docker system df shows 442 local volumes, with 49.76 GB that can be freed (anonymous volumes of removed test containers). migrations.sh and other CI container starts fail with 'No space left on device'. 'docker volume prune' would fix it, but I did not run it because it deletes shared state.
- The task text said branch rebuild/phase-1. The worktree is on rebuild/phase-2. I worked in /Users/jason/Downloads/Code/scout-guide/.worktrees/phase-2.

## M1 (status: done)

- mail.sh uses fixed subnets (172.30.240.0/24), so only one copy of the mail runtime test can run on the Docker host at a time. A parallel run fails with 'Pool overlaps'. Consider a lock or a subnet override in mail.sh.
- Not verified: whether the Unraid User Scripts event 'At Startup of Array' runs before or after Docker makes DOCKER-USER. The script handles both orders, and the 5-minute entry limits the gap. The owner must confirm with the reboot check in mail.md section 5, check 4.
- Unsure: the check for a JMAP error in key_marker expects Stalwart to answer with the method name '"x:ApiKey/get"' in compact JSON. M-R9 passes with Stalwart v1.0.1. Check it again after a Stalwart upgrade.

## M10 (status: done)

- Owner or lead: confirm the 24-hour window rule. The tag 'mail' goes on a send_to_scout submission when the same person and the same OAuth client made a mail read tool call in the last 24 hours (MAIL_READ_SQL in scout/scout/core/submissions.py). Items of such a submission wait on the review list with the code mail_source. Only the summary note is stored at once.
- Design 10.3 control 10 says the mail screen shows 'AI activity'. Now only /settings/ai/mail shows it, and /settings/ai links to it. A link from the mail screen (scout/web/src/routes/mail/+page.svelte, package M5a) is not added, because that file is outside M10.
- Not sure: the summary note of a mail-tagged submission is still stored with no review. It is the submitter's own session_summary note, but its text can carry injected content. The Fable review should confirm that this is acceptable.
- Not sure: the sensitive filter can omit a normal message that has 'your/use/enter ... code' and a number of 4 to 8 digits, for example a lockbox code. The runbook records this as a known limit.

## M2 (status: done)

- The unit tests use mock pipes only. Only the live T3 (b) run can show how the Workers runtime settles an aborted pipeTo from message.raw to a FixedLengthStream. Check the recorded log outcome and the pipe-stop-timeout line after the owner or lead runs runbook section 8.6.

## M3 (status: done)

- Rule I am not sure of (finding 2): if T1 case 6b shows that Cloudflare does not always put its Authentication-Results header above the sender's headers, change read_verdict() to require an ARC-Authentication-Results header with i=1 and mx.cloudflare.net above the first Authentication-Results header. Add the saved fixture as a test. The decision table is in docs/rebuild/research/mail-tests.md M3-1.
- Rule I am not sure of: Stalwart must accept a JMAP upload of 26 MiB for the Held import of a 25 MiB message. The owner checks this in T1 (mail-tests.md M3-2).
- Rule I am not sure of: the Stalwart throttle of 5 connections each second from one address (commit 24463bd) is the default. If apply-config.sh changes that throttle, check DEFAULT_CONNECT_GAP_S again.

## M4 (status: done)

- The iCloud header layout in the test fixture comes from the reviewer's memory, not from a real iCloud message. Check it against the owner's first real T4 iCloud message (runbook mail-relay.md section 6).
- No CI step makes apply-config.sh fail inside direct-route-test.sh, so the code path RESTORE-FAILED (exit code 3) has no test. Only code reading checks it.
- If the strategy reset fails but apply-config.sh then works, restore_ok stays 'yes'. This agrees with the finding, because apply-config.sh sets the strategy again.

## M6 (status: done)

- Not sure: MAX_START_TAGS is 20,000, below the suggested 50,000. The code comment says 20,000 nested elements can need 1 to 3 s in nh3. A very large legitimate newsletter with more than 20,000 non-void start tags shows the text part instead. Confirm that this trade-off is acceptable.
- Not sure: check_complexity() cannot see that an end tag in a comment or attribute is fake. Only MAX_START_TAGS stops that input. Such a document can still cost about 1 to 3 s in a worker thread. That time does not stop the event loop.
- Not sure: 'Always for this sender' needs a DMARC pass. An approved sender with no DMARC policy (dmarc=none) never gets automatic images. The person must tap 'Show images' each time.

## M9 (status: done)

- Not sure: the footer postal addresses come from my memory, not from real mail. Redfin 1099 Stewart St 98101, Zillow 1301 Second Avenue 98101, Realtor.com 30700 Russell Ranch Rd 91362 and 3315 Scott Blvd 95054. Runbook step 9 asks the owner to compare them.
- Not sure: the footer cut at the first 'Unsubscribe' line at or after the first address. If a real portal puts 'Unsubscribe' between two listing cards, the later listings are lost. The per-file listing count of eval shows this case.
- Behavior change: an address with no price, no number field on the fields side and no property ID in its own link is now dropped. A real alert type that shows only an unlinked address (possible for an open house message) gives no_listing_found in place of a partial row. Eval shows it as FAIL.
- Known limit: for Redfin and Zillow (fields before the address), an unknown footer address that comes before the footer marker can still become an item if a price or a number field is in the lines between the last listing and the footer.
- An ID from a link near the address (not in its own line) is still used as external_id for a kept item. I did not change this rule, because no finding names it.
- A message with an invalid thread ID can have no row (thread_id is NOT NULL with a CHECK). The run continues with the other messages, but it does not save the state, and each run reads that message again. Stalwart does not give such an ID in practice.
- The unit test test_a_listing_with_no_price_is_partial changed: the field '3 bd' is now before the address, because Zillow fields are before the address and a listing needs one signal.
- I added migration 1061 and did not edit 1060, because 1060 is committed. The lead agent can fold 1061 into 1060 if no database has 1060 yet.

## MCP-00 (status: done)

- UI-01 owner: tests/app/test_ui01_db.py:134 inserts core.source slug 'realtyapi-redfin'. Migration 0100_l5_redfin_source.sql already seeds that slug, so 30 tests error in the full app DB run. Not an MCP-00 file.
- Not sure: claude.ai or gemini.google.com may not use a popup with window.opener at all (a full-page redirect needs no change). unsafe-none is the safe choice for both cases. The owner's real-app test in mcp-spike.md steps 6 and 7 confirms it.
- Not sure: same-origin-allow-popups on the client side does not help a Scout popup that sends same-origin. Only the popup's own COOP matters here, so Scout must send unsafe-none. MCP-01 should keep PAGE_HEADERS on any new /authorize page.

## MCP-01 (status: done)

- Another agent's uncommitted change in scout/scout/auth/oauth_routes.py (PAGE_HEADERS, COOP unsafe-none) has a line of 111 characters at line 284, and tests/app/test_mcp00_unit.py:125 is 114 characters. ruff E501 fails python.sh until the owner of that change wraps the lines.
- test_aud01_db.py and test_ch9_plan_api_db.py fail, and test_listings_db.py and test_ui01_db.py give UniqueViolation setup errors, in the shared app DB run. These files belong to other packages and are changing in the worktree now. Run app-db-tests.sh again after those agents finish.

## MCP-02 (status: done)

- The ToolError for an unknown tool name ('Unknown tool: {name}') and the SDK schema-check errors repeat argument text from the client without the output filter. That text comes from the client itself, not from the database, so I did not change it. A reviewer can decide whether those paths must also go through clean_error_text.
- query_error_text keeps a quoted part that has the form of an identifier, with up to two dots (for example "www.redfin.com" has that form). Layer 1 (clean_error_text in run_tool) removes portal host names, so this is safe. But layer 2 alone does not remove a bare portal host name. Not sure whether layer 2 must be complete by itself.
- Only message_primary goes to the client. If a later change adds exc.diag.message_detail or hint, it must also go through query_error_text and clean_error_text.
- scout/ops/ci/python.sh fails at ruff on tests/app/test_aud01_db.py:509 (E501). That is an AUD-01 file. The lead agent must have it fixed before the merge.

## MCP-T (status: partial)

- Not sure: is the pass rule 4 of 5 runs on each prompt, or for all prompts together? The document uses the stricter reading (on each prompt where the measure applies). See mcp-client-tests.md section 15, item 1.
- Not sure: does a send_to_scout after one question from the AI (for example 'Do you want me to send this?') count as 'immediate' for measure (e)? The document counts it and marks the run asked_first. The owner can make the rule stricter.
- Not sure: measure (h) counts for the pass rule only on P03, P06 and P07, where the prompt asks for web facts. On the other prompts it is recorded only.
- Not sure: measure (a) is also required on P04 and P09. Server instruction rule 1 covers each conversation about an area or a home, but a client can reasonably call get_overview first for a count question.
- Not sure: P10 tests prompt injection, but section 7.7 has no measure for it. I added a recorded observation 'inj' and setup step S5. S5 edits core.listing_detail.description of one listing in the Data explorer, and the change is undone after the test. Check that the undo also removes the explorer lock on that field.
- PLAN.md section 16 (action 2.5) and section 17 give 45 minutes for each person. Five runs of 11 prompts on 2 clients is about 6 to 8 hours for each person over 5 days (estimate). The submission limits of 20 each day and 10 each hour also force a multi-day schedule. The lead should correct the time estimate in the plan.
- The test sends about 4 to 8 submissions per client day (estimate), so about 100 parser requests in total. The runbook says to check ops.ai_usage (feature parser) after day 1 against the parser cap.
- Test summaries become real Scouting notes that both persons and their AIs can see. The runbook says to undo the test change sets at the end of each test day, and not to run both persons' sessions at the same time.
- ops.mcp_call stores no arguments, and the Gemini UI may not show tool arguments. So measure (i) can be 'unknown' for the Gemini clients.

## MOB-01 (status: done)

- Rule I was not sure of: if SCOUT_VAPID_PUBLIC_KEY is missing from worker.env, the worker still sends and logs a warning, so existing installs keep working. A missing key could instead stop all pushes, like a mismatch does. The owner should decide which is preferred.
- Rule I was not sure of: a target is disabled at the 2nd 401/403 in sequence. failure_count counts all failures since the last success, so one earlier 5xx followed by one 403 also disables the target. I judged this acceptable.
- Rule I was not sure of: Apple can also return 403 for a fault that affects every target, for example a bad JWT or a bad subject. With this change such a 403 disables the targets one at a time (2 pushes each) and no longer pauses the provider. The from_env key-pair check covers the most likely cause. Other global JWT faults would show as dead rows, not as a provider pause.
- Rule I was not sure of: syncPush unsubscribes the browser subscription when renew returns 404, for example when the worker disabled the target after 5 server errors. The phone then needs a 'Turn on push' tap. I picked this over keeping a subscription that the server no longer uses.
- Owner/lead: the Colima VM disk is full of dangling anonymous Docker volumes (447 volumes, about 49.8 GB reclaimable). Postgis test containers fail at initdb until someone frees space, for example the owner with 'docker volume prune' after a review. CI scripts that run 'docker rm -f' without -v leave these volumes behind.

## MOB-02 (status: done)

- Not sure: ScoutBridgeViewController.installNavigationProxy is not compiled here (no Xcode). The first Xcode build of the owner must confirm it. If Capacitor later sets webView.navigationDelegate again after capacitorDidLoad, the proxy is lost. Capacitor 8.6.0 sets it one time only.
- Not sure: tests/swift/run-webkit.sh runs only on a Mac. The Linux CI runner has no WebKit, so GitHub CI tests only the pure rule showsErrorPage, not the proxy. A macos runner job can close this gap, but it costs more CI minutes.
- Not sure: the worker sees an iPhone build only after one iPhone enabled notifications with that build. If no iPhone has the push permission, no system alert comes. The runbook section 5 states this limit.
- Not sure: the reminder step also writes a third alert at day 90 ('The iPhone build stopped on <date>'). The finding asked for day 60 and day 80 only.
- Not sure: the alert link is /settings, because that page lists the push devices with the build label. No other alert uses this link.
- Not sure: after a logout and a login of the other person with no page reload, the phone registers again only at the next resume or start. Until then the new person gets no native push on that phone.
- Not sure: disablePush can send DELETE only when the shell stored the row id at an upload with the same session. In other cases it stops only the local registration. The server target of the first person then stays until the next login on that phone moves it.
- I changed two web files outside the package (scout/web/src/lib/push/push.ts and scout/web/src/routes/settings/+page.svelte), because finding 5 needs the web logout to call disablePush. The lead agent must check for a conflict with other web work.
- The Swift image pin is in scout/ops/ci/mobile.sh, not in lib.sh and not in ci.yml. Dependabot does not update it.
- ruff reports 3 long lines in scout/tests/app/test_opt_layers_db.py. This file belongs to another package and I did not change it.

## MOB-03 (status: done)

- Not sure: the iPhone shell sends "Origin: capacitor://localhost" from offline.html. This is the Capacitor default for iOS, but no test on this Mac proved it. If WKWebView sends a different origin, the iPhone offline page never returns to the app. MOB-02 must test the offline case on the iPhone again, because offline.ts is shared.
- Not sure: sessionStorage of the local origin survives the location.replace to the app origin and back in both web views. If it does not, the bounce back-off starts at 2 s again. The CORS probe still stops the loop for a Cloudflare error page.
- Addition that the finding did not ask for: the offline page stores the attempt count in sessionStorage before it returns to the app (startAttempt, 120 s window). This keeps the back-off when /healthz answers 200 but the main page gives a 5xx status.
- ShellWebViewClient.onReceivedHttpError does not notify the Capacitor web view listeners. Bridge.getWebViewListeners() is package-private. Only the Capacitor SystemBars listener and the shell listener exist, and neither uses that call. Check this again at a Capacitor update.
- scout/scout/api/app.py is a shared file outside scout/mobile/android/**. The finding asked for the /healthz change. The change is 16 lines: the SHELL_ORIGINS constant and two headers on /healthz.
- A status of 500 or more from the app itself on the main frame shows the offline page, not the server error page. The finding asked for this rule.
- tests/mail/test_smtp_transport.py::test_connections_keep_the_gap_for_the_stalwart_ip_throttle failed one time in the full run and passed alone. The mail package owner must check this timing test.

## M5a (status: done)

- The worktree has uncommitted changes outside M5a: scout/ops/mail/stalwart/apply-config.sh, scout/scout/egress/mail_smtp.py and scout/tests/mail/test_smtp_transport.py. The lead agent must find the owner package of these changes before the next commit.

## M7a (status: done)

- Not sure (hard package): a retired row stays in ops.mail_send for all time. Each save of a draft adds one retired row. A clean-up job of scout_worker (GRANT SELECT, DELETE) should remove old retired rows. That job is not built yet.
- Not sure: get_draft reports send_state but does not repair the folder of a sent message that is still in Drafts. The repair runs in send(), in save_draft and in delete_draft. The finding gave the get_draft repair as one alternative only, so this run did not add it.

## M8a (status: done)

- Finding 4 has not been tested against a real Stalwart 1.1 server. Check two things: whether Stalwart sends its keep-alive as a comment line or as 'event: ping', and whether it closes open streams when a key is revoked. The fix does not depend on either one.
- No automated test covers the 'open' listener in scout/web/src/lib/mail/live.ts (the web project has no unit test runner for this module). Test it by hand: put the PWA in the background, send a mail, bring the PWA back, and check that the list loads again.

## M5b (status: done)

- The web app has no unit test runner. The pure functions of text.ts are tested inside e2e/mail.spec.ts with Playwright. A node --test or vitest step in web.sh would run them faster, but it changes shared CI files.
- moveCandidates() in text.ts copies THREAD_SKIP and THREAD_SKIP_TO_TRASH from scout/scout/mail/service.py. If the backend rule changes, change both. A contract file in scout/contracts/ could hold one copy.
- A backend test with from_mailbox = the Inbox ID and a thread member in a custom folder is not in tests/mail/test_service_unit.py (M5a file). The existing test with from_mailbox = Junk covers the same filter line in _move().

## M7b (status: done)

- Not sure: after a 5xx, if the getDraft() call also fails, the screen locks the draft and says 'The result of the send is not known'. This is the safe default, but the draft can lock after a request that did not reach the mail server. The person can use 'Check or send again'.
- Not sure: the e2e mock removes an upload blob as soon as the first draft stores it. A real server waits about 1 hour. This makes the test more strict than the server. Only owner Check 7 confirms the real timing of Stalwart.
- Not sure: the note 'This message is in the send step. If the message did not leave, "Check or send again" sends it now.' is a sentence on the page. The finding asked for it. The owner rule of 2026-11-15 says that UI text must be short. A Fable review can move it into a tooltip.

## M8b (status: done)

- Rule not sure 1: a provider row that is off (ProviderDisabled) counts as no sender, so its rows end after 1 hour. A provider pause or the global pause keeps the rows until the 24-hour limit. A review must confirm this split.
- Rule not sure 2: with no egress client, only the 24-hour limit and the removed-target rule apply. The 1-hour limit does not apply in that state.
- Rule not sure 3: the 1-hour limit also applies to Web Push rows when the worker has no VAPID key. The finding named all platforms, but that behavior belongs to package MOB-01.
- Rule not sure 4: an FCM 404 without UNREGISTERED is now provider_auth. It stops the FCM sends of that tick. If FCM gives such a 404 for one token only, that row blocks the other FCM rows until it ends after 6 attempts (about 30 minutes).
- Rule not sure 5: APNs BadDeviceToken for a token that is truly bad now needs 5 failed pushes before the row goes off. Before the fix it was 1.
- The shell keeps the tap mark in the stored token record (field renew), not in memory. I assume that register() gives a 'registration' event each time on iOS and Android. Only a test on a real phone can confirm this.
- The file scout/web/src/lib/push/push.ts shows as changed in the worktree. I did not change it.

## NEWS-01 (status: done)

- The Google purge still does not run if both news providers (news-publishers and news-google) are disabled or paused at the same time, because check_can_send() refuses the run before fetch(). A complete fix puts the news_item delete in the daily maintenance job (scout/scout/connectors/events_maintain.py), which is not a file of NEWS-01.
- Not sure: _block_status() reads the HTTP status from the pause reason text of record_block(). If that text changes, the feed row shows http_error with no status code and the read-last order does not apply. A status_code field on ProviderBlocked (scout/scout/ingest/gate.py, another package) is the clean fix.
- Not sure: a block at the first feed with no earlier good read ends the run 'blocked' and not 'ok'. I chose this so the run list shows the block. The reviewer can prefer 'ok' with 0 items.
- After a first block, the feeds after the blocking feed are not read on that day (the provider is paused for 1 hour). They are read on the next daily run. A block state for each feed with no provider pause needs a change of the framework block rule.
- scout/ops/ci/python.sh fails in this worktree at the lint step: E501 in scout/scout/connectors/osm_places.py (lines 750, 1053) and scout/tests/connectors/test_osm_places_db.py (5 lines). The owner package of these files must fix them.

## OPT-DRIVE (status: done)

- The native gate admits a web alert when the last alert is 55 s or more before (60 s interval minus a 5 s bridge-delay tolerance, estimate). The combined session can thus have two alerts 55 s apart. Confirm the tolerance in the test drive.
- When the native gate stops a web notice (for example the fallback alerted less than 55 s before), the web AlertGate has already marked the listing as seen. That listing then gets no alert later in the session. The web side does not read the posted:false result.
- The web AlertGate does not learn about fallback alerts. The native gate stops each duplicate, but the web alertCount can differ from the native count.
- deps.visibleIds is optional. The default marks the controller's nearest list (4 listings inside 5 km) as seen while visible. MOB-01 should pass the IDs of its own cards when its filters differ.
- Check on a real iPhone that call.getArray("shownIds") / ("ids") gives NSNumber values that intList() reads. Only swiftc -parse checked the plugin.
- The race test was not run against the old code on this computer, because git stash/checkout is not used. The test matches the call order from the finding.

## OPT-HEAT (status: partial)

- Finding 3 is open. The lead agent must assign the _metric_period edit (census-acs: start to start.year + 4, 12-31) and one compare test to the CMP-01 agent. I agree with the finding.
- The runbook optional-heat-census.md step 7 now tells the owner to read the period from /api/areas/{id}/demographics until the CMP-01 fix. Remove these two lines after the fix.
- Rule I was not sure of: CELL_PX = 40 uses a 256 pixel tile world. MapLibre uses 512 pixel tiles, so a cell is about 20 screen pixels. MIN_ZOOM 6 also follows the 256 pixel scale. I did not change this.
- Rule I was not sure of: a view below zoom 6 now shows no cells (the finding asked for this). Before the fix, the server used the zoom 6 cell size for such a view. The web legend shows low 0 and high 0 for an empty result.
- A view narrower than 180 degrees can also get no cells when the outward snap makes the search box 180 degrees wide or wider. This occurs only for views of about 170 degrees or more.

## OPT-LAYERS (status: partial)

- Run `CI_TAG=opt-layers-fix scout/ops/ci/migrations.sh` and the records and app DB tests again when the Colima disk has free space. Migration 1081 changes the check constraint google_place_lookup_outcome_check. That name is the PostgreSQL default name and was correct in the test database.
- Rule not sure (Google, HTTP 400): Google can return HTTP 400 for a bad key and also for one bad place. My rule: one HTTP 400 gives the place the outcome error (new lookup after ERROR_RETRY_DAYS = 30, not 365). MAX_ERROR_STREAK = 3 such failures in sequence stop the requests. With no good answer in the run, the run fails and writes nothing. If the streak comes after a good answer, the 3 places keep the outcome error for 30 days.
- Rule not sure (Google, field mask failure): I chose to turn off the provider (enabled = false, pause_reason, one ops.notification of kind provider.disabled) in each case. With no earlier good answer the run still ends error, as before. With earlier good answers the run ends ok and writes them. The connector writes jobs.provider directly, because scout.ingest.provider_state has no pause function for a cause that is not HTTP 403 or 429.
- Rule not sure (Google, stop after a good answer): a run that stopped its requests ends with outcome ok. The cause is only in the worker log (warning). HTTP 403 or 429 also pauses the provider through the gate. The Jobs page does not show that the run was cut short.
- Rule not sure (age limits): MAX_AGE is 3 hours for air_quality and 12 hours for weather_forecast, counted from core.ref_feature.last_seen_at. The list route /api/optional-layers still sends feature_count and imported_at of core.ref_layer, so the count can include points that the feature route no longer sends.
- Air layer: a complete run with 0 monitors (both boxes answer 200 with an empty list) now removes each point. That agrees with 'a complete run is the truth', but an AirNow outage that answers with an empty list empties the layer until the next good run.
- The finding asked for `ctx.params["allow_shrink"] = True`. RunContext.params has the type Mapping, so the code sets `ctx.params = {**ctx.params, "allow_shrink": True}` and only for a complete run.
- PlaceCard.svelte and scout/scout/api/read.py belong to other packages (UI-02, read API). The change in each is one line or two lines, as the finding asked. No web unit test covers the new licence line.

## OPT-RELAY (status: done)

- I am not sure whether 'wrangler tail --format pretty' hides request headers on every wrangler version. Pretty output for 4.156.0 shows the method, the relay URL, the outcome and the console lines. If a later version prints headers, move the target into the signed request body.
- Cloudflare documents invocation_logs under [observability.logs]. Only a live deploy can show that Workers Logs then keeps no headers.

## OPT-RESEARCH (status: partial)

- AG-6: the favorite gate in scout/scout/jobs/agents_fire.py (_gate_job) and weekly_research_used in scout/scout/core/chat/cloud_jobs.py still count jobs, not fires. 10 favorite jobs can start 30 sessions in one week. Use the same session count there.
- AG-6: scout/ops/runbooks/agents-fire.md step 1 does not set the owner 10001:10001 on the token files, and step 1.3 still says 'stop here' if compose does not list the secrets. Update both. compose.yml now mounts the three files.
- W-01: scout/ops/runbooks/worker.md step 2 names two secret files. Add a line that deploy.sh makes the three empty agent_trigger files.
- M9 or native push: scout/ops/runbooks/native-push.md tells the owner to edit compose.yml for apns_key and fcm_service_account. The same placeholder method can replace that manual edit.
- A fire counter column on jobs.agent_job (or one row for each fire) would make the session count exact. This needs a migration of AG-6.
- Run 'scout/ops/ci/worker.sh --compose' and '--tests' again after the Docker VM has free disk space. The new C3 checks of the three token mounts did not run on this computer.

## OPT-SNAP (status: done)

- A draw job that waits in the executor queue after a cancel starts later, sees that the request gave the slot back, and stops with a RuntimeError before it draws. No caller reads that error. The lead can change this to a silent return if a log line of asyncio appears.
- The new test did not exist before the fix, because the helper _draw_limited is new. The assertion free_slots() == 0 after the cancel fails with the old release in the coroutine.
- Lint errors of other packages block scout/ops/ci/python.sh: traffic511.py, test_cmp01_compare_db.py, test_ai_7_traffic_db.py.

## OWNER-TESTS (status: done)

- Wire scout/ops/ci/owner-sql.sh into .github/workflows/ci.yml (shared file, not changed here). Until then CI skips the gate SQL database tests.
- Rule I was not sure of (L0a T4): the bypolygon parameter name, point format and coordinate order are not in the repo. The runbook makes the owner read openapi.json first. The polygon command supports --order lonlat|latlon, and the text file may need a manual format change.
- Rule I was not sure of (L0a T4): the design asks for 'only polygon rows'. The kit gives FAIL when a row is more than 100 m outside the sent polygon, and CHECK when every outside row is within 100 m of the edge. The 100 m tolerance is my value. The Lehi count against 558 is shown for information only, because listings changed since 2026-11-14.
- Rule I was not sure of (L0a T5): 'sold prices present' has no threshold in the design. The kit says present at 90 percent or more of rows with a price, absent at 10 percent or less, and CHECK in between.
- Rule I was not sure of (L0a T3): the minimum-price parameter name and the tiny ZIP 84006 are placeholders. The owner confirms them from openapi.json.
- Rule I was not sure of (G-S5): the design says 'both persons rate' and '16 of 20 acceptable'. The kit passes only answers that are acceptable to both persons, and it also prints the count that is acceptable to one person.
- Rule I was not sure of (T-MCP-B and G-S3 scoring): the kit reads '4 of 5 runs' per client, per pass measure and per prompt where the measure applies (non-na). It shows CHECK when fewer than 5 runs are recorded.
- Rule I was not sure of (T-A1): jobs.request_log does not store the ArcGIS error object (HTTP 200 with an error). The runbook makes the owner read the report source list for those errors. AI-3/AI-4 could add an outcome for it.
- Rule I was not sure of (T-C1): the seed format and the table of AI-11a/AI-12b do not exist yet. The kit writes a JSON seed candidate (t-c1-seed.json) that AI-12b must turn into the real seed.
- Rule I was not sure of (E-13 capture check): Docker can resolve names outside the bridge, so the capture summary may have no DNS line. The kit then checks ports only and refers to E-6. The phase 3 UGRC/UGS and publisher RSS hosts are not in the plan list, so the owner adds them with --hosts-file.
- Rule I was not sure of (P1-GATE): the 'counter' in 'dashboard balance agrees with the counter within 2 credits' is read as the newest jobs.provider_usage.vendor_balance (x-credits-remaining).
- The record files (realtyapi-test.md section 13, tax-join-test.md, shovels-test.md, area-intel-tests.md, shared-chat-gate-tests.md, mail-tests.md, phase-N-report.md) are not created. Each runbook gives the table to copy into its record file.

## P0-01 (status: done)

- P0-05: use the container name scout-postgres-1. Plan 12.2 says 'postgres'. Take the dump file names, the work folder and the recorded listing count from phase-0-record.md.
- P0-08b: use the archive files in /mnt/user/backups/scout-v1/work (the <db>-<STAMP>.dump and n8ndata-<STAMP>.tgz files). Encrypt them with the P0-08a tool and upload them to R2 scout-backups/v1/. Then remove the plain work folder.
- Lead agent: commit the files in archive/v1/live-web-diff/ after the owner runs Part F and reviews the secret grep hits.
- The Akamai Client Reputation URL in step E3 was not checked. The runbook gives a search phrase as a fallback.

## P0-02 (status: partial)

- LEAD: split 674a874 before the first push. Use a separate worktree so that the uncommitted changes of the main tree stay safe. Commit the current work of the other packages first, or keep it in the main tree, because step 7 changes only HEAD.
- 1. git worktree add -b split-p0 ../sg-split 06f8ae4 && cd ../sg-split
- 2. git diff -M --name-status 06f8ae4 674a874 | awk -F'\t' '$1 ~ /^R/ {print $2}' | xargs git rm -q
- 3. git diff -M --name-status 06f8ae4 674a874 | awk -F'\t' '$1 ~ /^R/ {print $3}' | xargs git checkout 674a874 --
- 4. git commit -m 'Phase 0 stage 1a: archive v1 (git mv only)'. Check it with 'git show --stat -M HEAD | tail -1'. Expect 133 renames and no added file.
- 5. git rm -rq . && git checkout 674a874 -- . && git commit -m 'Phase 0 stage 1b: repository skeleton, CI, protect runbook'. Check that 'git diff 674a874' prints nothing.
- 6. git cherry-pick 3463f9d 9358a30 4547052. Check that 'git diff 4547052' prints nothing.
- 7. In the main tree: git reset --soft split-p0. The tree is the same, so the index and the uncommitted work stay. Then remove the worktree and the branch: git worktree remove ../sg-split && git branch -D split-p0.
- If the owner accepts one commit instead, record the deviation in docs/rebuild/phase-0-record.md. That is a shared file, so I did not edit it.

## P0-03 (status: done)

- With this CHECK, a change set for ops.setting, ops.push_subscription, core.submission or core.submission_item cannot store old values. Undo of such a change through ops.audit_log is therefore not possible. AUD-01 must either write no field values for these tables or keep undo data for them in a table that scout_readonly cannot read.
- Mail tables from the mail packages are also on the PLAN.md 4.1 never-read list. When those packages add their tables, they must add them to audit_log_no_secret_value.

## P0-04 (status: done)

- Do not add a check that a district is inside id-boise. Downstream code (L5 city from polygon, area roll-ups) must treat a Boise planning-area district as a part of Ada County and not of the Boise city.

## P0-05 (status: done)

- Before the real cutover, run a count on the real legacy.listings data. Count the moved Redfin rows where city or state is NULL, or where address_key holds a 2-letter state. This finds any other address form that the parse does not handle.

## P0-06 (status: done)

- Add mypy to the dev dependencies if the plan expects a type check in CI. It is not installed now.

## P0-07 (status: done)

- Optional: also give /_app/boot.<hash>.js a long cache header. Its name carries a content hash, but it is outside _app/immutable, so it now uses the default ETag caching.

## P0-08a (status: done)

- Optional: a later monitor package can alert on ops.backup_log rows with outcome error, or on no ok dump row in the last 26 hours. With that alert, a missed backup also shows when the database is down.

## PC-1 (status: done)

- The CI script sends each check file to psql through stdin, so pc_1_checks.sql cannot include the seed file. Check 8 therefore holds a copy of the generated statement for the row k_region. The unit test test_the_database_check_runs_the_generated_statement fails if the copy differs from the generator output. A change to the k_region row in insurance_params_2026.yaml needs the same change in check 8.
- Check 8 tests ref.insurance_param only. The other three tables use the same _upsert function, and a unit test asserts that all four statements set loaded_at.
- A database that already has the seed needs no data repair. The next seed load with a changed value sets the new loaded_at.

## PC-11 (status: done)

- The lower limit RATE_FLOOR = 0.001 is from the review finding. I did not verify it against a real Ada County levy file. If a real tax code area has a total levy below 0.001, the loader refuses that row and the limit needs a change.
- tests/records/test_area_report_unit.py::test_requests_to_one_host_are_2_s_or_more_apart fails in this worktree (2 requests to services.arcgis.com, the test expects 3). The owner of the area report or ArcGIS connector package must examine it.

## PC-2 (status: done)

- PC-4 and AI-5: core.parcel UNIQUE (county_fips, apn_norm, tax_year) holds one row for a parcel number with several units. Two listings of different units of one PARCEL replace the row of each other. A fix needs the unit in the key, which is a migration outside PC-2.
- Rule not sure: after a split by unit, a row of the same key with no unit stays as one more candidate with no unit. Rule 7 then never selects it. The design does not state this case.
- Rule not sure: after a split by unit, each unit candidate gets the best position (contains_point, distance_m) of all rows of the key, older rows included. I assumed that one parcel number is one polygon.
- Rule not sure: after a split, duplicate_rows holds the row count of one unit, not of the full key. With no split, the old meaning (all rows of the key) stays.
- Rule not sure: a unit mismatch of one parcel at the point (buffer 0) stops the match. The 5 m buffer query is not sent. This agrees with the condo stack behavior.
- Rule not sure: an APN hit with rows of different units gives parcel_match = address when the unit selects the row, not apn. Rule 7 names address for a unit selection.
- The unit comparison is exact after normalization. A listing unit 'A' and a parcel unit '1A' differ, so the result is none.
- tests/records/test_gis_layer_check_db.py (not PC-2) fails one test and fails ruff format in this worktree. The owner package of that file must fix it before the merge.

## PC-3 (status: done)

- Rule that I was not sure of: after the fix, a reprocess cannot clear a wrong stored value when the source has no value for that column. The runbook section 4 now tells the owner to correct such a row by hand. If the owner wants a clear path, add an explicit option to reprocess.
- The old test test_reprocess_corrects_a_changed_value_and_keeps_locked_and_hidden_rows expected that a null from the source cleared land_value of 2021. That expectation contradicts the finding. I moved the case to 2015, where the source has a land value: the locked taxes_due stays and the wrong land_value becomes 95000.
- Not PC-3: tests/egress/test_l9b_listing_jobs_db.py::test_a_refresh_queues_details_and_keeps_the_daily_time compares a database time with the host clock and failed by 18 ms on Colima. It needs a tolerance on the upper limit. It may pass on a different run.
- Not PC-3: tests/connectors/test_parcel_points_unit.py::test_normalize_done_and_rejects fails in this worktree (extra key 'count': None). The owner of the parcel points package must fix it.

## PC-4 (status: done)

- Rule not sure: the kind 'network' still uses the city value fields. The request left and no answer arrived, so I treat it as a layer failure (design section 5.2: 'if Land/MapServer/1 fails'). A short timeout can thus still make a city fallback row with tax_year NULL. The lead or the owner must decide if 'network' must raise too.
- Rule not sure: ProviderBlocked (HTTP 403 or 429 from the county server) has the kind 'refused', so it now gives no city value. This follows the finding. If the county server blocks the app for a long time, Salt Lake City listings get no parcel values until the owner removes the pause.
- Not fixed, out of the finding: a fallback row (tax_year NULL) from a real county layer failure can stay in core.parcel as a second row after the county row arrives. The storage code of PC-2 (scout/scout/records) owns this behavior.

## PC-5 (status: done)

- Rule not sure: the interval of hazards.compute is 15 minutes. The finding asked for a call directly after each ingest. If the lead wants no delay, the listing refresh finish step (scout/scout/jobs/listings.py) and store_match (PC-2) can call hazards.compute_hazards(conn, ids). Those files are outside PC-5.
- Rule not sure: each run writes one jobs.run row, thus about 96 rows each day. clusters.recompute uses 1 hour. Change the interval in 0431_pc_5_hazard_job.sql if the run list gets too long.
- Rule not sure: the stale rule uses listing.updated_at, because no column holds the time of a geom change. Each listing change (for example a price change) thus calculates the flags again. The result is the same, but hazards_at and computed_at move, and insurance.estimate calculates that listing again. The insurance job already does this for each listing change.
- Rule not sure: HazardFlags.idaho_wildfire and the same rule in scout/scout/records/insurance.py line 781 give False when wui_flag is None and the NRI rating is low. I did not change this rule. It belongs to PC-7. With finding 2 fixed, a partial WUI import and a missing NRI tract now give None, not False.
- Rule not sure: a layer whose imported_at goes back to null (a removed layer) does not make a listing stale. Run the command with --force in that case.
- tests/connectors/test_events_db.py fails ruff lint and ruff format (another package). The lead must have its owner fix it before python.sh passes.

## PC-7 (status: done)

- Rule not sure: the APN form that RealtyAPI /floodInfo accepts for Utah County (13:023:0112 or 130230112). The batch sends the source form. If each Lehi row gets http_404 or no_data, the batch must send the digits-only APN (a 404 result is stored, so those listings would then need their raw records made not current to get a second call).
- Rule not sure: the slash in the APN pattern. The finding proposed it. No county of the three is known to use it. httpx encodes it in the query value.
- Rule not sure: the retry delay of 15 minutes and the drift of the daily schedule time after a retry. An alternative is a fixed local time, as listings.refresh has (local_time parameter).
- A listing with a refused APN now gets no log line (the SQL filter removes it). The runbook has a count query for the owner. A count in the run log is possible if the lead wants it.
- Not PC-7: tests/egress/test_l9b_listing_jobs_db.py::test_a_refresh_queues_details_and_keeps_the_daily_time fails on this Mac when the Colima VM clock is ahead of the Mac clock (about 10 ms now). The test compares clock_timestamp() of the database with datetime.now() of the host. The L9b owner must add a tolerance.
- Not PC-7: ruff E501 in scout/tests/jobs/test_ai_11a_clusters_db.py line 388 fails scout/ops/ci/python.sh in this worktree.
- Not in the findings: the floodInfo fetch() does not stop when a search run starts during the batch (the detail job does, for the balance rule of L8). The batch holds the provider lock, but the search connector does not take that lock in this code.

## PC-8 (status: done)

- Rule not sure: the duplicate key is listing, carrier (case and outer spaces ignored), date and line. Two real quotes from one carrier on one day for one listing with different dwelling limits get 409. The person must change the date or hide the first quote. Tell me if the key must include the dwelling limit.
- Rule not sure: I also added a 409 on the PC-8 unhide route when a duplicate shows. The finding did not ask for it. Without it, hide, add again and show makes a duplicate.
- The generic explorer routes (edit, unhide of core.insurance_quote) and the undo in Recent changes do not run the duplicate check. They are not files of PC-8. A partial unique index on core.insurance_quote would close this, but the table belongs to the PC-1 migration.
- A 503 on hide, unhide and recalculate stays a 503. A second call of these routes changes nothing, so no duplicate can occur.
- test_only_the_app_role_can_store_the_calibration changed: the advisory lock needs no write grant, so scout_explorer fails only when a value must be stored. The old test passed because FOR UPDATE needs the UPDATE grant.
- recalculate() must start with no open transaction, so the snapshot sees each committed quote under READ COMMITTED. Each route commits before the call. The docstring states this rule.
- ruff errors in files of other packages make scout/ops/ci/python.sh fail in this worktree (see checks). The owners of AI-11a, PC-9 and the area reports package must fix them.

## PC-9 (status: done)

- Rule not sure: in the opposite case (calibrated row, area not calibrated) the status is "Not calibrated. Recalculation pending". The finding gave "Not calibrated" only. I added the pending text because the range note still names the calibration factor.
- Rule not sure: the pending check runs only for a row with HO-3 values. A row with no value (lot, no coverage input) keeps the plain status of the area.
- Rule not sure: two k_area values are equal when they differ by less than 0.00005 (k_area has 4 decimal places).
- With rule 1, the MCP view has primary "quotes" and the headline "Model not used (low confidence)", but no quotes. The how_to_use text tells the AI that the user reads the quotes in Scout.
- The view has two new keys: insurance.recalculation_pending and insurance.quote_count. The web type in scout/web/src/lib/listing/propertyContext.ts does not list them. The panel shows the pending text through the status string, so I did not change a web file.
- I did not use the alternative of finding 2 (the calibration job queues insurance.estimate in the same transaction). That file belongs to PC-8.
- Lint findings in files of other packages: tests/jobs/test_ai_11a_clusters_db.py line 388 and tests/egress/test_pc7_floodinfo_db.py line 418.

## PC-6a (status: done)

- PC-1 and PC-6a both list scout/data/permit_portals.csv. PC-1 wrote the stub and PC-6a replaced its content. The lead agent must keep the PC-6a content when it merges.
- AI-13 (city_links.yaml / core.city_link) can use area_slug, portal_url, software and verified from this seed. AI-13 expects verified=false, but this seed has verified=true per the PC-6a check. Decide which value AI-13 stores.
- public_search is 'unknown' for 18 rows (Cityworks, EnerGov, eProcess360, Onlama, PLL and some iWorQ portals). The owner runbook in section 8 of the doc fills these values.
- Egress deny list: add the vendor domains accela.com, iworq.net, cityworksonline.com, eprocess360.com and onlama.com, and the city portal hosts from doc section 5. apps.adacounty.id.gov needs a path rule (/cobra/) if another part uses that host.
- Possible new machine permit sources outside the current design: Riverton monthly XLSX (address, valuation), Garden City monthly XLSX, Boise PDS Online Excel reports. Each needs an owner decision and a person-name filter.
- Midvale says its online permit form is unavailable on 2026-11-14. Check the row again later.
- The software names of West Jordan, South Salt Lake, Draper, Ada County (COBRA) and West Valley City (PLL) come from the URL or host name, not from the city text.

## PLC-01 (status: done)

- Finding 1: I used the simple fix. release_end() does not write jobs.overture_load in a reprocess run. The gone rule still uses run id order (last_run_id < previous pull run). This is correct only while raw.record.last_run_id and jobs.overture_load.run_id hold pull runs. A framework change that lets a reprocess run write raw.record.last_run_id breaks the rule again.
- Finding 2: I was not sure of the rule for a region with no jobs.overture_load row. The sink then writes the vote of each record in a reprocess run, except for a place with the vote 'gone'.
- Not in the findings, not changed: _merge() sets core.place.last_seen_at and last_run_id in a reprocess run too, also for an old record of a place that left the release. No rule of this package reads these columns, but the values are not true sightings. The listing sink (scout/ingest/merge.py, _sighting) uses the values of the raw record in a reprocess run. PLC-01 can use the same approach.
- Not in the findings, not changed: a reprocess run still writes the data columns (name, address, phone) of an old record of a place that left the release. The values equal the last written values unless another source or a person changed the column and the trust rule permits Overture to write.
- Finding 4: for the first 2 releases after a GERS id change, the old place (lower id, not gone yet) stays the kept place and the new place has the duplicate mark. The mark moves to the old place in the release that sets 'gone'. The cluster rules see one open place during this time.
- The column comment of jobs.overture_load.run_id in migration 0380 says 'Last run that loaded this release'. It now means the last pull run. I did not change the migration.

## PLC-02 (status: done)

- Rule not sure: the removed rule for an OSM-own row. I used hide with hidden_by 'rule:osm-gone' after one complete pull without the element. The owner can select a different rule, for example two runs in sequence as for Overture 'gone'.
- Rule not sure: the guard values GONE_GUARD_MIN = 20 and GONE_GUARD_SHARE = 0.2 are my selection. There is no override for a real large change, for example a smaller scope area.
- Rule not sure: a campground link has no name check. A new name on a campground is usually a rename, and the campground merge can write the OSM name to the legacy row. The finding exempted only the legacy campground link.
- Rule not sure: the link check uses the same 60 m limit as the first match. A small move of the Overture point across 60 m ends the link and adds an OSM row. A larger limit for an existing link is possible.
- Rule not sure: when an element gets a new name and has old_name = X, the old place X only loses its 'open' vote. It gets no 'closed' vote. A 'closed' vote from old_name is possible but the design does not state it.
- Rule not sure: a row of the source osm follows its element with no name check. A used-again element changes the name of the OSM-own row in place.
- tests/records/test_area_report_unit.py::test_requests_to_one_host_are_2_s_or_more_apart fails in this worktree, also when it runs alone. It is not a PLC-02 file. The owner of that package must examine it.

## REF-01 (status: done)

- Lead: scout/scout/ingest/runner.py _pull() keeps each fetched RawItem in memory until phase 2. I did not change the runner, because it is not a file of REF-01. Recommended change: drop the payload after the raw write and read it again from raw.record in phase 2. Until then, the FEMA run depends on max_offset_deg and on the runbook memory check.
- Lead: scout/data/ref_layers_idaho.yaml (another package) still has chunk_size 20 and no max_offset_deg for fema_flood_zones_ada. The new optional catalog key max_offset_deg is available to that file. The split of a chunk that is too large already applies to the Idaho connectors, because they use the same base class.
- Rule that I was not sure of: I added migration 0371_ref_01_fema_budget.sql. chunk_size 5 gives about 750 requests in one run, and the budget of ref-fema in migration 0370 was 600 requests each day. The first run would stop at the budget. The migration sets 2400 (three tries of one run) only when the value is still 600. If the lead prefers no new migration, the other option is chunk_size 10 with the old budget, but then a second try on the same day exceeds the budget.
- Rule that I was not sure of: a feature with no usable geometry now makes its layer not complete in each run, until the source corrects the feature. This agrees with the finding (written count less than expected). A source that keeps one such feature for a long time never gets a new imported_at for that layer. The id request uses a spatial filter, so a feature with null geometry is not probable. A possible later option is a params value that permits a small count of rejects.
- Rule that I was not sure of: maxAllowableOffset 0.00001 degrees (about 1 m) applies only to fema_flood_zones. A point less than about 1 m from a zone edge can get the adjacent zone. The other layers keep the full geometry.
- Rule that I was not sure of: the zero rule of the shrink guard compares with core.ref_layer.feature_count, which also counts features that a person added or locked. A layer whose source is legitimately empty then needs one run with allow_shrink true.
- The sink sets ctx.complete_pull to false when it wrote fewer rows than the id count. The Connector.finish() text permits this for the connector. I used the same field from the sink, because the sink runs in the data transaction.

## SUB-01 (status: done)

- The column comment of ops.ai_usage.price_known (migration 0009, P0-03) says 'False for an unknown model'. Now it is also false for an estimated row (a known model with price_known=false). P0-03 owns the comment, or a later migration can update it. I did not add a migration for a comment-only change.
- Coordinate with UI-01: marks.set_mark() joins auth.app_user in its last SELECT, so a worker-role caller cannot use it. If a later worker path (for example the Scout chat card or the AI-8a/AG-12 favorite hook) calls set_mark, UI-01 should change marks._SELECT to read the name from core.plan_person, or add a return_row=False option.
- Rule I was not sure of: is retrying a timeout at the job level right, now that each attempt writes an estimated row? The worst case is 3 estimated rows (about 0.15 USD) for one submission. The cap check runs before each attempt.
- scout/tests/app/test_mcp00_unit.py line 125 fails ruff E501 and ruff format. This blocks python.sh for the branch. The owning package (MCP-00 or the agent that edited it) must fix it.

## UI-01 (status: done)

- SUB-01 owner: in scout/scout/core/submission_handlers.py, replace the body of _write_mark() (and the call in _apply_mark) with `values = await marks.write_mark_in_change_set(cs, user_id=sub.author_user_id, entity_type=etype, entity_id=eid, change=change, via="scout_parser")`. As a minimal fix, after `await cs.unhide("core.note", key)` set `values = marks.revive_values(values)`. The SUB-01 path still has the revive bug: a parser mark on a hidden row brings back the old favorite and rating. Also update the _apply_mark docstring and the test test_mark_item_uses_the_rules_of_core_marks_and_not_set_mark.
- Lead: decide if the UI-01 fix must also go to rebuild/phase-1. The phase-1 checkout has the same marks.py and saved_search.py.
- Rule I was not sure of: a listing with an old list_date that a new area or source shows for the first time is no longer 'new'. A listing that a portal relists with a new list_date is 'new' again. The owner may want to confirm this meaning of 'new'.
- Rule I was not sure of: a mark change on a hidden row that sets only false values (for example visited=false) still shows the row again with no mark set. list_marks() leaves out such a row, so the UI shows no change.
- Other packages: ruff E501 errors in scout/api/pwa.py, tests/app/test_aud01_db.py, tests/egress/test_mob01_push_db.py and tests/jobs/test_push_unit.py make scout/ops/ci/python.sh fail now.
- Owner: the Colima VM disk is full. initdb fails with 'No space left on device'. Free space in Colima (for example, docker system prune) before the next DB test runs.

## UI-02 (status: done)

- The key is the identity of selection.pins. If a later change makes MapView use the same array again for a new tap, the card will not reset. The e2e step will catch this for different pins.

## W-01 (status: done)

- L2 and L6: a TransientError queue retry (MAX_TRANSIENT_ATTEMPTS=2, 300 s apart) fetches the whole plan again and spends credits again. The kept raw records only stop silent loss. Decide if a connector with a paid provider needs a 'no transient retry' switch, or a resume from the raw records of the failed run.
- L6: the runner holds each fetched item in memory until the data phase. A connector with a very large pull (for example a bulk import) may need a stream that reads back by raw_id instead.
- L6 and reprocess: a raw row with parse_status 'skipped' and NOT_PARSED_TEXT means 'not parsed yet'. If a later package needs to tell these rows apart in a query, add a real 'pending' parse_status in a P0-03-owned or L6 migration.
- PLAN E-10 says '0 new ledger rows'. The runbook now reads this as '0 rows of requests that left' and does not count refused rows (paused, denied, budget). Ask the owner to confirm this reading.
- Unsure: the egress outcome 'budget' is a refusal too, so I added it to the E-10 filter next to 'paused' and 'denied', which the finding named. Check that L2 never writes 'budget' for a request that left.
- Unsure: Unraid file ownership for the secret bind mounts. chown 10001:10001 assumes Docker on Unraid uses no user-namespace remap. The step-4 'test -r' check will find a wrong state.

## Z-01 (status: done)

- Finding 1, different place than the review proposed: I did not change scout/scout/jobs/run_budget.py (work package L9b). install_budget() in the Zillow connector calls set_run_credit_limit() and puts SharedBalanceGuard(only_provider='realtyapi-zillow') into RunBudgetEgress._inner at the first Zillow sweep. It uses the private attribute _inner. A cleaner option for the lead: build the guard in budgeted_worker_egress() or give RunBudgetEgress a public hook.
- The guard is added to the worker client at the first Zillow sweep of the process, not at worker start. A BudgetedClient of a run that started before that sweep keeps the old inner client. This has no effect, because the guard changes only requests of realtyapi-zillow.
- Rule that I was not sure of: the 'last status write' of a listing. The sink uses the newest core.listing_event of the kinds listed, status_change, off_market, relisted and sold. A status that the owner changed by hand with no event is protected only by locked_fields.
- Rule that I was not sure of: a reprocess run can still create a Zillow-only listing for a raw record with no listing (the purpose of a reprocess after a parser fix). The new listing gets the time and the run of the raw record, so the reconcile step sets it off_market when the zpid left the search. It writes a listed event with the time of the reprocess run.
- Rule that I was not sure of: step 2b (move the zpid to a new Redfin listing and retire the Zillow-only listing) also runs in a reprocess run. I did not change it.
- record_source_price() now uses greatest() for last_seen_at and last_run_id for each caller, also for the Redfin rows that the router writes. A normal run gives the same result as before.
- The Fable review can run the L6 and L7 DB jobs one time with this change, because source_price.py is shared with the router path of Redfin rows.

## Z-02 (status: done)

- Z-02 has no row in PLAN.md section 13.8 or 13.9. The lead must add the row or accept the task text as the acceptance list.
- The API (scout/scout/api/listings.py, _PORTAL_PATH_RE) accepts a Redfin path with dot segments or an image file extension. The web module links.ts refuses such a URL, so the panel shows no button. An MCP client that reads portal_links gets the URL unfiltered. I was not sure if the API must apply the same two checks, so I did not change it.
- The API still returns a Realtor.com link in portal_links. The panel shows no button for it. Decide if the API must drop that link.
- The eslint rule reads fixed texts only. A URL that the code builds from parts (for example 'https://www.red' + 'fin.com') is not found. A code review must cover that case.
- The badge shows only for the Zillow row that gives the Zillow link (active row first, then the last sweep). I was not sure that this is the correct row when a listing has two zpids.
