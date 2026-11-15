"""Owner test kit CH-11: gate tests G-S1 to G-S5, and the client score of T-MCP-B (PLAN.md 7.7).

The script sends no request.

Commands:
  gs1    G-S1. Check the Console values that the owner read.
  gs2    G-S2. Read the ops.ai_usage export of week 1. Give the median first-token time and the projection.
  score  G-S3, T-MCP-B and the M-GATE mail prompt. Score the run sheet for each client.
  gs5    G-S5. Count the acceptable Haiku answers from the rating sheet.

Runbook: docs/rebuild/runbooks/tests/ch11-chat-gates.md
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from kit_common import CHECK, FAIL, INFO, PASS, KitError, Report, as_bool, as_float, emit, median, read_csv

FIRST_TOKEN_LIMIT_MS = 12000
CHAT_CAP_USD = 50.0
CHAT_CAP_ROUTE_B_USD = 20.0  # PLAN.md section 8.1 and CH-5. It replaces the 30 USD of the chat design.
CHAT_FEATURES = {"chat", "chat_summary"}
GS5_QUESTIONS = 20
GS5_MIN_OK = 16
RUNS_PER_PROMPT = 5
RUNS_MIN_PASS = 4


def gs1(
    request_ok: bool, purchased_usd: float, payment_method: bool, auto_reload: bool, credit_usd: float
) -> Report:
    rep = Report("CH-11 G-S1: API credit")
    rep.add(
        "One Sonnet request with the Scout key",
        PASS if request_ok else FAIL,
        "ok" if request_ok else "failed",
    )
    rep.add("Purchased credit balance", PASS if purchased_usd == 0 else FAIL, f"{purchased_usd} USD")
    rep.add(
        "Payment method on the Console",
        PASS if not payment_method else FAIL,
        "yes" if payment_method else "none",
    )
    rep.add("Auto-reload", PASS if not auto_reload else FAIL, "on" if auto_reload else "off")
    rep.add("Monthly plan credit shown", PASS if credit_usd > 0 else FAIL, f"{credit_usd} USD")
    if rep.verdict == FAIL:
        rep.notes.append(
            "Fail rule: no AI chat. Ask the owner about the Haiku fallback (chat design owner action 9). "
            "Without approval, the chat runs with AI off."
        )
    return rep


def _when(text: str) -> datetime:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise KitError(f"The time {text!r} is not ISO 8601.") from exc


def gs2(usage_csv: Path, cycle_start: date, cycle_days: int, as_of: date, route_b: bool) -> Report:
    rows = read_csv(usage_csv, ["created_at", "feature", "cost_usd", "first_token_ms"])
    rep = Report("CH-11 G-S2: chat speed and cost, week 1")
    chat = [r for r in rows if r["feature"] in CHAT_FEATURES]
    times = [
        as_float(r["first_token_ms"], "first_token_ms")
        for r in chat
        if r["feature"] == "chat" and r["first_token_ms"]
    ]
    med = median(times)
    if med is None:
        rep.add("Median first_token_ms", CHECK, "no chat row", "Use the chat for one week first.")
    else:
        rep.add(
            "Median first_token_ms",
            PASS if med <= FIRST_TOKEN_LIMIT_MS else FAIL,
            f"{med:.0f} ms of {len(times)} turns",
            "" if med <= FIRST_TOKEN_LIMIT_MS else "Slow: check the tool rounds and the history size.",
        )
    in_cycle = [r for r in chat if _when(r["created_at"]).date() >= cycle_start]
    spent = sum(as_float(r["cost_usd"], "cost_usd") for r in in_cycle)
    elapsed = max(1, (as_of - cycle_start).days + 1)
    projection = spent / elapsed * cycle_days
    cap = CHAT_CAP_ROUTE_B_USD if route_b else CHAT_CAP_USD
    rep.add(
        "Cycle projection",
        PASS if projection < cap else FAIL,
        f"{spent:.2f} USD in {elapsed} days -> {projection:.2f} USD of {cap:.0f} USD",
        ""
        if projection < cap
        else "Too costly: lower the history limit from 12,000 to 8,000 tokens. "
        "Then start budget mode at 60 percent.",
    )
    return rep


def score(sheet_csv: Path, pass_measures: list[str], title: str) -> Report:
    """Score a run sheet. Columns: client, prompt, run, and one column for each measure (y, n or na).

    A client passes when each pass measure is "y" in 4 of 5 runs or more, for each prompt where the
    measure applies. A measure applies to a prompt when one of its runs is not "na".
    """
    rows = read_csv(sheet_csv, ["client", "prompt", "run", *pass_measures])
    rep = Report(title)
    measures = [c for c in rows[0] if c not in {"client", "prompt", "run", "notes"}] if rows else []
    groups: dict[tuple[str, str, str], list[str]] = defaultdict(list)
    for r in rows:
        for m in measures:
            value = r.get(m, "").lower() or "na"
            if value not in {"y", "n", "na"}:
                raise KitError(f"The value {value!r} in column {m} must be y, n or na.")
            groups[(r["client"], m, r["prompt"])].append(value)
    for client in sorted({r["client"] for r in rows}):
        failed: list[str] = []
        incomplete: list[str] = []
        for m in pass_measures:
            for (c, mm, prompt), values in sorted(groups.items()):
                if c != client or mm != m or all(v == "na" for v in values):
                    continue
                applied = [v for v in values if v != "na"]
                if len(applied) < RUNS_PER_PROMPT:
                    incomplete.append(f"{m}/{prompt}")
                elif applied.count("y") < RUNS_MIN_PASS:
                    failed.append(f"{m}/{prompt} {applied.count('y')} of {len(applied)}")
        if failed:
            rep.add(client, FAIL, ", ".join(failed), "Apply the fail rule of PLAN.md 7.7.")
        elif incomplete:
            rep.add(client, CHECK, f"fewer than 5 runs: {', '.join(incomplete)}")
        else:
            rep.add(client, PASS, f"measures {', '.join(pass_measures)}")
        for m in measures:
            if m in pass_measures:
                continue
            vals = [
                v for (c, mm, _), vs in groups.items() if c == client and mm == m for v in vs if v != "na"
            ]
            if vals:
                rep.add(f"{client} {m}", INFO, f"{vals.count('y')} of {len(vals)}")
    return rep


def gs5(ratings_csv: Path) -> Report:
    rows = read_csv(ratings_csv, ["question", "rater", "acceptable"])
    rep = Report("CH-11 G-S5: Haiku quality")
    by_q: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        by_q[r["question"]].append(as_bool(r["acceptable"], "acceptable"))
    raters = {r["rater"] for r in rows}
    both = sum(1 for v in by_q.values() if v and all(v) and len(v) >= 2)
    one = sum(1 for v in by_q.values() if any(v))
    if len(by_q) != GS5_QUESTIONS or len(raters) < 2:
        rep.add(
            "Sheet", CHECK, f"{len(by_q)} questions, {len(raters)} raters", "Both persons rate 20 answers."
        )
    verdict = PASS if both >= GS5_MIN_OK else FAIL
    rep.add(
        "Acceptable to both persons",
        verdict,
        f"{both} of {len(by_q)}",
        "Haiku stays the budget mode and the fallback."
        if verdict == PASS
        else "Budget mode stops the AI at 80 percent instead. The fallback is 'AI off'.",
    )
    rep.add("Acceptable to one person or more", INFO, f"{one} of {len(by_q)}")
    return rep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    g1 = sub.add_parser("gs1")
    g1.add_argument("--request-ok", required=True)
    g1.add_argument("--purchased-usd", type=float, required=True)
    g1.add_argument("--payment-method", required=True)
    g1.add_argument("--auto-reload", required=True)
    g1.add_argument("--credit-usd", type=float, required=True)
    g1.add_argument("--out", type=Path)
    g2 = sub.add_parser("gs2")
    g2.add_argument("usage_csv", type=Path)
    g2.add_argument("--cycle-start", type=date.fromisoformat, required=True)
    g2.add_argument("--cycle-days", type=int, default=30)
    g2.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    g2.add_argument("--route-b", default="no")
    g2.add_argument("--out", type=Path)
    sc = sub.add_parser("score")
    sc.add_argument("sheet_csv", type=Path)
    sc.add_argument("--pass-measures", default="a,b,d,e,h")
    sc.add_argument("--title", default="T-MCP-B client behavior")
    sc.add_argument("--out", type=Path)
    g5 = sub.add_parser("gs5")
    g5.add_argument("ratings_csv", type=Path)
    g5.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "gs1":
            rep = gs1(
                as_bool(args.request_ok, "request-ok"),
                args.purchased_usd,
                as_bool(args.payment_method, "payment-method"),
                as_bool(args.auto_reload, "auto-reload"),
                args.credit_usd,
            )
        elif args.command == "gs2":
            rep = gs2(
                args.usage_csv,
                args.cycle_start,
                args.cycle_days,
                args.as_of,
                as_bool(args.route_b, "route-b"),
            )
        elif args.command == "score":
            measures = [m.strip() for m in args.pass_measures.split(",") if m.strip()]
            rep = score(args.sheet_csv, measures, args.title)
        else:
            rep = gs5(args.ratings_csv)
        return emit(rep, args.out)
    except KitError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
