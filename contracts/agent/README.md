# Agent contract (AG-0)

This folder is the contract between Scout and the cloud agents in the `scout-agents` repository.
The design is `docs/rebuild/design/subsystem-ai-agents.md`, sections 4.3, 4.4, 6.5, 7.2 and 12.

| File | Content |
|---|---|
| `manifest.schema.json` | The run manifest at `/agent/m/<token>`. It includes the optional `household_preferences`. |
| `screen_results.schema.json` | The arguments of `submit_screen_results`. `$defs/response` is the tool result. |
| `verified_findings.schema.json` | The arguments of `submit_verified_findings`. `$defs/response` is the tool result. |
| `report.schema.json` | The arguments of `save_research_report`. `$defs/response` is the tool result. `$defs/stored_report` is the stored report. |
| `area/area_report.schema.json` | Optional area research task (OPT-RESEARCH). The arguments of `save_area_research_report`. `$defs/response` is the tool result. `$defs/stored_report` is the stored report. `$defs/request` is the result of `get_area_research_request`. |
| `area/examples/` | One valid example for each part of the area schema. `scout/tests/core/test_opt_research_unit.py` uses them. |
| `error_codes.json` | The nine error codes, the action of the agent for each code, and the error object. |
| `examples/` | One valid example for each schema. The tests in `scout/tests/contracts/` use them. |
| `SHA256SUMS` | The SHA-256 hash of each file in this folder. |

## Rules

1. Use JSON Schema draft 2020-12. Validate with a format checker.
2. The schemas are a first check only. The server applies each rule again (claim, photo keys, context keys, word counts, portal hosts).
3. `household_preferences` is context for the verify step only. It is never a hard filter.
4. After a change to a file in this folder, do these steps:
   1. Run `python scout/ops/ci/check_agent_contract.py write`.
   2. Copy the folder to `contracts/` in the `scout-agents` repository.
   3. Run `python scout/ops/ci/check_agent_contract.py compare scout/contracts/agent <scout-agents>/contracts`.
5. A change that breaks a reader increases `contract_version` and the `v1` part of each `$id`.
