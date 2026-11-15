"""Connector framework (proposal-data-first.md section 3.6, work package W-01).

A connector is one Python class with three parts: plan, fetch and normalize.
The framework does each other step for each connector in the same way:

1. Run: create a jobs.run row. Stop if the global pause is on, or the provider is disabled or paused.
2. Store raw: write each item to raw.record with the hash rules of proposal section 3.4.
3. Resolve and merge: give each candidate to the sink of its entity type (work packages L6 and later).
4. Finish: write the counts to jobs.run and send a NOTIFY.

Step 2 commits the raw records of each fetched page in a short transaction of its own.
Steps 3 and 4 are one transaction. A run that stops before the end keeps the raw records and no canonical row.
Only scout.egress opens an outbound connection. A connector sends requests only through ctx.http.
"""
