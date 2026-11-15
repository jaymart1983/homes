"""Scout AI on the Claude API (PLAN.md section 8.1).

Parts:
- budget.py: price rows, the cost of each attempt, the ops.ai_usage rows and the caps of each billing cycle.
- parser.py: the request and the output check of the submission parser (work package SUB-01).
- prompts/: the frozen system texts.

This package opens no connection. The Claude API client comes from scout.egress.claude_api.
"""
