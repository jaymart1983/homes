export const meta = {
  name: 'scout-build-phase',
  description: 'Build the code packages of one Scout rebuild phase in its own worktree, with merges from earlier phases, an Opus review and a CI pass',
  phases: [
    { title: 'Build', detail: 'stages of work packages, with a merge of earlier phase branches before each stage' },
    { title: 'Review', detail: 'one Opus reviewer and one fixer for each package' },
    { title: 'Verify', detail: 'full local test run, push, CI result' },
  ],
}

const A = args
// main: the path of the main checkout. Pass it in args on another computer.
const MAIN = args.main || '/Users/jason/Downloads/Code/scout-guide'
const WT = A.wt
const PLAN = WT + '/docs/rebuild/PLAN.md'
const M = { model: 'opus' }
// Owner, 2026-11-15: Fable builds the packages that did not run yet, and Fable reviews and fixes.
const FROM = (A.fableFrom === undefined) ? 9999 : A.fableFrom
const F = (A.fableFrom === undefined) ? M : { model: 'fable' }
// Fable limit reached 2026-11-15. Stages from opusFrom on, and the review and fix agents, use Opus.
const OPUS_FROM = (A.opusFrom === undefined) ? 9999 : A.opusFrom
// opusTo: Opus only for the stages from opusFrom to opusTo. Later stages, reviews and fixes use Fable again.
const OPUS_TO = (A.opusTo === undefined) ? 9999 : A.opusTo
const OPUS_ALL = A.opusFrom !== undefined && A.opusTo === undefined
const R = OPUS_ALL ? M : F
// fixOpus: only the fix agents use Opus. The cached Fable reviews stay valid.
const RF = (A.fixOpus || OPUS_ALL) ? M : F
const OPUS_NOTE = `
UPDATE 2026-11-15: Phase 1 (rebuild/phase-1) and Phase 2 (rebuild/phase-2, MCP server and OAuth) are complete and merged into rebuild/phase-2. The note above that says "Phase 1 is in progress" is old. Build hard packages with tests first. The production address is https://app.scoutguide.net.
An earlier attempt at this task stopped early because of a model limit. It can have left partial work in the worktree, committed or not committed. Read git log and git status. Read that work and continue from it.`
const FABLE_NOTE = `
UPDATE 2026-11-15: Phase 1 (rebuild/phase-1) and Phase 2 (rebuild/phase-2, MCP server and OAuth) are complete and merged into rebuild/phase-2. The note above that says "Phase 1 is in progress" is old. You are Fable. Build hard packages with tests first. The production address is https://app.scoutguide.net.`

const allIds = A.stages.flatMap(s => s.ids)
const RANGES = {}
allIds.forEach((id, i) => {
  const lo = A.migBase + 10 * i
  RANGES[id] = `${String(lo).padStart(4, '0')} to ${String(lo + 9).padStart(4, '0')}`
})
const PORTS = {}
allIds.forEach((id, i) => { PORTS[id] = `${A.portBase + 5 * i} to ${A.portBase + 5 * i + 4}` })

const rules = id => `CONTEXT
You build one work package of the Scout Guide rebuild. Scout Guide is a personal app for one couple.
Work only in this git worktree: ${WT}. Its branch is ${A.branch}. Do not change files in ${MAIN} or in another worktree.
Phase 0 is done. Phase 1 (listing pipeline) is in progress on the branch rebuild/phase-1. Other phases are built at the same time in other worktrees.
The plan is ${PLAN}. Owner decisions are in ${WT}/docs/rebuild/OWNER-DECISIONS.md. They replace each different statement in the plan.
The project rules are in ${WT}/CLAUDE.md. Follow them.
Opus is the coding model for now. A Fable review comes after 2026-11-19. A package with "F" in the Model column is a hard package: write the tests first, and list each rule that you were not sure of in "followups".

RULES
1. Read PLAN.md section 13.1, the row of your package in section ${A.section}, and each file and section in its "Inputs".
2. Follow the acceptance checks of your row. Each check must pass, or you must state why it cannot run on this computer. Checks that need the owner, a live deploy, a phone or a real outside app are "not_run" with a runbook step for the owner.
3. Do not read these files: CREDENTIALS.local.txt, any .env file, realtyapi, claude-api_scout-guide-ai, github_pat_scout-guide. Do not print secret values.
4. Do not send a request to a listing portal or a portal image host (redfin.com, zillow.com, realtor.com, homes.com, trulia.com and their CDNs).
5. Do not send a live request to a paid API (RealtyAPI, Claude API, Ticketmaster and others). Tests use fixtures, mocked transports or a local mock server. A request to a free public government or open-data host to look at its format is permitted during research. App code never sends a request outside scout.egress.
6. Do not use SSH. Do not contact the Unraid server. Do not deploy to Cloudflare. Write runbooks for the owner instead.
7. Do not run git commit, git push, git checkout or git merge. The lead agent commits and merges.
8. Change only the files of your package. Before you change a shared file (scout/pyproject.toml, scout/uv.lock, scout/web/package.json, scout/web/package-lock.json, .github/workflows/ci.yml, scout/Dockerfile, scout/scout/api/app.py, scout/db/readonly-tables.txt, scout/web/src/routes/+layout.svelte), read it again immediately before the edit and make the smallest change. Other agents change files at the same time.
9. Migrations: use only the version numbers ${RANGES[id] || 'none'}. Name each file NNNN_<package>_<topic>.sql. Follow CLAUDE.md section 7.
10. Pin each new dependency to an exact version that is 7 days old or more on the day that you add it.
11. Write code comments, log messages and error messages in Simplified Technical English: short sentences, active voice, no semicolons.
12. Tools: Python through uv in scout/ (Python 3.12), Node 26.13 with npm 11, Docker (Colima). Use postgis/postgis:16-3.6 with "--platform linux/amd64" for test databases. Give each container a unique name with your package ID in lower case. Use only host ports ${PORTS[id] || String(A.portBase + 90) + ' to ' + String(A.portBase + 99)}. The CI scripts take CI_TAG and port variables, so set them. Remove your containers at the end. Do not stop other containers. Do not change the Colima settings.
13. Run the CI scripts of CLAUDE.md section 10 that apply to your files, from ${WT}. Do not wait for GitHub CI.
14. At the end, run your tests one more time and return the structured result.`

const RESULT_SCHEMA = {
  type: 'object',
  properties: {
    id: { type: 'string' },
    status: { type: 'string', enum: ['done', 'partial', 'blocked'] },
    files_changed: { type: 'array', items: { type: 'string' } },
    checks: { type: 'array', items: { type: 'object', properties: {
      check: { type: 'string' }, result: { type: 'string', enum: ['pass', 'fail', 'not_run'] }, evidence: { type: 'string' },
    }, required: ['check', 'result'] } },
    owner_actions: { type: 'array', items: { type: 'string' } },
    notes: { type: 'string' },
    followups: { type: 'array', items: { type: 'string' } },
  },
  required: ['id', 'status', 'files_changed', 'checks'],
}

const runPkg = (id, stage) => agent(`${rules(id)}${(stage >= OPUS_FROM && stage <= OPUS_TO) ? OPUS_NOTE : (stage >= FROM ? FABLE_NOTE : '')}

YOUR PACKAGE: ${id}
${(A.extra && A.extra[id]) || ''}

Find the row "${id}" in PLAN.md section ${A.section}.`, { label: id, phase: 'Build', schema: RESULT_SCHEMA, ...((stage >= OPUS_FROM && stage <= OPUS_TO) ? M : (stage >= FROM ? F : M)) })
  .then(r => r || { id, status: 'blocked', files_changed: [], checks: [], notes: 'The agent gave no result.' })

const GIT_SCHEMA = { type: 'object', properties: { ok: { type: 'boolean' }, sha: { type: 'string' }, notes: { type: 'string' } }, required: ['ok'] }
const SECRET_CHECK = 'Check that no secret file is staged or untracked outside .gitignore: CREDENTIALS.local.txt, .env files, realtyapi, claude-api_scout-guide-ai, github_pat_scout-guide, .realtyapi-samples/. If one would be added, stop and report it.'

const commit = (label, msg) => agent(`You commit work in the git worktree ${WT} on the branch ${A.branch}.
STEPS
1. Run all commands in ${WT}. Run git branch --show-current. Stop if the branch is not ${A.branch}.
2. Run git status. ${SECRET_CHECK}
3. Run git add -A.
4. If nothing is staged, return ok true with no SHA.
5. Commit with this message, followed by an empty line and the line "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>":
${msg}
6. Do not push.
7. Return the commit SHA.`, { label, phase: 'Build', schema: GIT_SCHEMA, model: 'opus', effort: 'low' })

const sync = (label, branches) => agent(`You merge the newest committed work of other phase branches into the worktree ${WT} (branch ${A.branch}).
STEPS
1. Run all commands in ${WT}. Run git branch --show-current. Stop if the branch is not ${A.branch}.
2. Run git status. If the tree has uncommitted changes, commit them first with the message "${A.branch}: work in progress before a merge" and the line "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>".
3. For each branch in this list, run git merge --no-edit <branch>: ${branches.join(', ')}. The branches are local. Do not fetch.
4. If a merge has conflicts, resolve each one so that the work of both sides stays. For scout/uv.lock, take one side, then run "uv lock" in scout/. For scout/web/package-lock.json, take one side, then run "npm install --before=2026-10-31" in scout/web/. For a migration version conflict, report it and keep both files.
5. After the merge, run "uv run --quiet pytest -q -x" in scout/ and "npm run check" in scout/web/ if the web files changed. Report failures, but do not fix code of other packages.
6. Commit the merge if git did not commit it. Use the line "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>".
7. Do not push. ${SECRET_CHECK}
8. Return the new HEAD SHA and a short note of the conflicts.`, { label, phase: 'Build', schema: GIT_SCHEMA, model: 'opus', effort: 'medium' })

const results = {}
const syncs = []
for (let i = 0; i < A.stages.length; i++) {
  const s = A.stages[i]
  if (s.sync && s.sync.length) syncs.push(await sync(`merge before stage ${i + 1}`, s.sync))
  log(`${A.branch} stage ${i + 1}: ${s.ids.join(', ')}`)
  const rs = await parallel(s.ids.map(id => () => runPkg(id, i)))
  rs.forEach((r, j) => { results[s.ids[j]] = r })
  await commit(`commit stage ${i + 1}`, `Phase ${A.phase} stage ${i + 1}: ${s.ids.join(', ')}`)
}

phase('Review')
const REVIEW_SCHEMA = {
  type: 'object',
  properties: { findings: { type: 'array', items: { type: 'object', properties: {
    severity: { type: 'string', enum: ['critical', 'high', 'medium', 'low'] }, file: { type: 'string' }, line: { type: 'integer' },
    problem: { type: 'string' }, fix: { type: 'string' },
  }, required: ['severity', 'problem', 'fix'] } }, verdict: { type: 'string' } },
  required: ['findings', 'verdict'],
}
const CODE = allIds.filter(id => !(A.docOnly || []).includes(id))
const reviewed = await pipeline(CODE,
  id => agent(`${rules(id)}${(OPUS_ALL || (A.reviewOpus || []).includes(id)) ? OPUS_NOTE : (FROM < 9999 ? FABLE_NOTE : '')}

TASK
Review the code of work package ${id}. Do not change files.
Package result (JSON): ${JSON.stringify(results[id] || {})}
STEPS
1. Read the row of ${id} in PLAN.md section ${A.section} and its inputs.
2. Read each file that the package changed.
3. Find correctness bugs, security problems, failed or missing acceptance checks, data-loss risks, cost-guard gaps on paid APIs, and any outbound request that does not go through scout.egress or that the plan does not permit.
4. Run the tests of the package if possible.
5. Report only real problems with a specific fix. Use severity critical or high only for a problem that breaks an acceptance check, loses data, spends money without a guard, or creates a security hole.`, { label: 'review:' + id, phase: 'Review', schema: REVIEW_SCHEMA, ...((A.reviewOpus || []).includes(id) ? M : R) }),
  (rv, id) => {
    const must = (rv && rv.findings || []).filter(f => f.severity !== 'low')
    if (!must.length) return { id, review: rv, fix: null }
    return agent(`${rules(id)}${(A.fixOpus || OPUS_ALL) ? OPUS_NOTE : (FROM < 9999 ? FABLE_NOTE : '')}

TASK
Fix the review findings of work package ${id}. Change only the files of this package.
FINDINGS (JSON): ${JSON.stringify(must)}
STEPS
1. Fix each finding. If you do not agree with a finding, do not change the code for it, and give the reason.
2. Run the tests of the package.
3. Return the structured result with id ${id}.`, { label: 'fix:' + id, phase: 'Review', schema: RESULT_SCHEMA, ...RF })
      .then(fx => ({ id, review: rv, fix: fx }))
  })
await commit('commit review', `Phase ${A.phase}: fixes from the ${FROM < 9999 ? 'Fable' : 'Opus'} review`)

phase('Verify')
const VERIFY_SCHEMA = {
  type: 'object',
  properties: {
    local_tests: { type: 'string' }, pushed: { type: 'boolean' }, ci_run_url: { type: 'string' },
    ci_conclusion: { type: 'string' }, failing_jobs: { type: 'array', items: { type: 'string' } },
    fixes_made: { type: 'array', items: { type: 'string' } }, notes: { type: 'string' },
  },
  required: ['local_tests', 'pushed', 'ci_conclusion'],
}
const verify = await agent(`${rules('VERIFY')}

EXCEPTION TO RULE 7 FOR THIS TASK: you can commit, and you can push the branch ${A.branch}. Do not push another branch. Do not open a pull request.

TASK
Run the full test suite in ${WT}, push the branch and get CI green.
STEPS
1. Run all local CI scripts of CLAUDE.md section 10 from ${WT}, including all migrations on a temporary PostGIS cluster.
2. Fix each failure that has a clear cause. Commit each fix with a short message and the line "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>".
3. Before the push, check that no secret file is tracked: git ls-files | grep -E "CREDENTIALS|\\.env$|realtyapi$|claude-api|github_pat|realtyapi-samples" must give no output.
4. Push with: git push -u origin ${A.branch}
5. Watch the CI run with gh run list --branch ${A.branch} and gh run watch. Fix failures and push again. Stop after 4 CI rounds.
6. Return the result.`, { label: 'verify and CI', phase: 'Verify', schema: VERIFY_SCHEMA, ...M })

return {
  branch: A.branch,
  results,
  syncs,
  review: reviewed.filter(Boolean).map(x => ({ id: x.id, verdict: x.review && x.review.verdict, findings: (x.review && x.review.findings || []).length, fixed: !!x.fix, fix_status: x.fix && x.fix.status })),
  verify,
}
