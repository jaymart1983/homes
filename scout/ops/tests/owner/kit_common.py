"""Shared helpers for the owner test kits (work package OWNER-TESTS).

The kits evaluate files that the owner saved during a test. No kit script opens a network connection.
The runbooks in docs/rebuild/runbooks/tests/ give the commands that make the input files.
"""

from __future__ import annotations

import csv
import gzip
import json
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PASS = "PASS"  # noqa: S105 (a verdict word, not a password)
FAIL = "FAIL"
CHECK = "CHECK"
INFO = "INFO"
NOT_RUN = "NOT RUN"


class KitError(Exception):
    """An input file or an argument is not valid. The message tells the owner what to correct."""


@dataclass
class Result:
    """One evaluated item of a test: an ID, a verdict, a measured value and a decision text."""

    item: str
    verdict: str
    value: str = ""
    decision: str = ""


@dataclass
class Report:
    """All results of one kit run."""

    title: str
    results: list[Result] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add(self, item: str, verdict: str, value: Any = "", decision: str = "") -> Result:
        res = Result(item, verdict, str(value), decision)
        self.results.append(res)
        return res

    @property
    def verdict(self) -> str:
        """Return FAIL if one item fails, CHECK if one item needs a person, else PASS."""
        verdicts = {r.verdict for r in self.results}
        if FAIL in verdicts:
            return FAIL
        if CHECK in verdicts:
            return CHECK
        return PASS

    def markdown(self) -> str:
        """Return the report as a Markdown record table. The owner pastes it into the record file."""
        lines = [f"### {self.title}", "", "| Item | Verdict | Value | Decision |", "|---|---|---|---|"]
        for r in self.results:
            lines.append(f"| {cell(r.item)} | {r.verdict} | {cell(r.value)} | {cell(r.decision)} |")
        lines.append("")
        lines.append(f"Overall: {self.verdict}")
        for note in self.notes:
            lines.append(f"- {note}")
        return "\n".join(lines) + "\n"


def cell(text: str) -> str:
    """Return text that is safe in one Markdown table cell."""
    return str(text).replace("|", "/").replace("\n", " ").strip()


def emit(report: Report, out: Path | None) -> int:
    """Print the report. Write it to the file too, if a file is given. Return the exit code.

    Exit code 0 means PASS, 1 means FAIL, 3 means that a person must check an item.
    """
    text = report.markdown()
    print(text, end="")
    if out is not None:
        out.write_text(text, encoding="utf-8")
    return {PASS: 0, FAIL: 1, CHECK: 3}[report.verdict]


def read_csv(path: Path, required: Sequence[str]) -> list[dict[str, str]]:
    """Read a CSV file with a header row. Check that each required column exists."""
    if not path.is_file():
        raise KitError(f"The file {path} does not exist.")
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [c for c in required if c not in header]
        if missing:
            raise KitError(f"The file {path.name} has no column {', '.join(missing)}.")
        rows = []
        for raw in reader:
            rows.append({(k or "").strip(): (v or "").strip() for k, v in raw.items()})
    return rows


def read_json(path: Path) -> Any:
    """Read a JSON file. A file name that ends in .gz is read as gzip."""
    if not path.is_file():
        raise KitError(f"The file {path} does not exist.")
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise KitError(f"The file {path.name} is not valid JSON: {exc.msg}.") from exc


def dig(doc: Any, path: str) -> Any:
    """Return the value at a dotted path, or None. Each step must be a dict key."""
    cur = doc
    for key in path.split("."):
        if not isinstance(cur, Mapping):
            return None
        cur = cur.get(key)
    return cur


def parse_headers(text: str) -> dict[str, Any]:
    """Parse the output of curl -D. Return the status code and the headers of the last response block.

    curl writes one block for each response (for example a redirect and the final response).
    """
    blocks: list[list[str]] = []
    for line in text.splitlines():
        line = line.rstrip("\r")
        if line.startswith("HTTP/"):
            blocks.append([line])
        elif blocks and line:
            blocks[-1].append(line)
    if not blocks:
        raise KitError("The header file has no HTTP status line.")
    status_line, *rest = blocks[-1]
    parts = status_line.split()
    if len(parts) < 2 or not parts[1].isdigit():
        raise KitError(f"The status line {status_line!r} is not valid.")
    headers: dict[str, str] = {}
    for line in rest:
        if ":" in line:
            name, value = line.split(":", 1)
            headers[name.strip().lower()] = value.strip()
    return {"status": int(parts[1]), "headers": headers}


def as_bool(text: str, name: str) -> bool:
    """Read yes or no (also y, n, true, false, 1, 0)."""
    value = text.strip().lower()
    if value in {"yes", "y", "true", "1", "on"}:
        return True
    if value in {"no", "n", "false", "0", "off"}:
        return False
    raise KitError(f"The value {text!r} of {name} must be yes or no.")


def as_float(text: str, name: str) -> float:
    try:
        return float(text)
    except (TypeError, ValueError) as exc:
        raise KitError(f"The value {text!r} of {name} must be a number.") from exc


def as_int(text: str, name: str) -> int:
    try:
        return int(text)
    except (TypeError, ValueError) as exc:
        raise KitError(f"The value {text!r} of {name} must be a whole number.") from exc


def median(values: Iterable[float]) -> float | None:
    data = list(values)
    return statistics.median(data) if data else None


def pct(part: float, whole: float) -> str:
    """Return a percent text with one decimal, or "n/a" for a zero total."""
    return "n/a" if whole == 0 else f"{100.0 * part / whole:.1f} %"
