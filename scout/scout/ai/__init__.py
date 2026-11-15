"""Scout AI features that run on the Claude API in the worker (PLAN.md section 8 and 8.1).

Parts:
- budget.py: price rows, the cost of each attempt, the ops.ai_usage rows and the caps of each billing cycle.
- client.py: the API key file and the call function on the egress client.
- journal_budget.py: the cost functions and the caps that the Scouting journal uses (JRN-01).
- journal.py: the inputs, the request, the output schema and the validation of the Scouting journal.
- parser.py: the request and the output check of the submission parser (work package SUB-01).
- prompts/: the frozen system texts.
"""
