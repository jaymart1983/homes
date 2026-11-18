"""Rules of the agent tools on /mcp/agent (work package AG-4b). This module has no database code.

Sources: subsystem-ai-agents.md sections 4.4, 6.4, 6.5, 7.2 and 7.5, PLAN.md section 13.7 row AG-4b,
the agent contract in scout/contracts/agent/ (work package AG-0).

The module holds:
1. The error codes and the error object of the contract (error_codes.json).
2. The claim token and the manifest token.
3. The code rule of section 6.4: the result of a screen or a verify from the verdicts. The model gives
   verdicts only. The server gives the result. The AI never rejects a listing.
4. The score of section 6.5 and the verify cap.
5. The input models of submit_screen_results, submit_verified_findings and save_research_report.
   The server applies each rule again, because the contract schemas are a first check only.
6. The source URL rules of a research report: https only, no portal host, the research allowlist.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from scout.egress.deny import is_denied_host

# ---------------------------------------------------------------- design values

# Lease of a claim (section 3.2 step 10 and section 3.3 step 5).
# OPT-RESEARCH adds the task area: an area research run has no photo step.
# AiR cloud research adds the task air. Each progress write of the session renews its lease
# (scout.air.cloud.LEASE_STEP), up to scout.air.cloud.LEASE_MAX after the claim.
LEASE = {
    "favorite": timedelta(hours=2),
    "candidates": timedelta(hours=3),
    "area": timedelta(minutes=90),
    "air": timedelta(hours=2),
}
# The job kind of each task text.
TASK_KIND = {
    "favorite": "favorite_research",
    "candidates": "candidate_screen",
    "area": "area_research",
    "air": "air_research",
}
# A job of these kinds is done only with a report. The report tool sets "done".
# For air_research, finish_air_research is the report tool.
REPORT_KINDS = frozenset({"favorite_research", "area_research", "air_research"})
# Expiry of a photo URL from get_listing_photos (section 4.2).
PHOTO_URL_TTL = timedelta(hours=6)
# General limits of the agent user (section 4.4).
WRITE_CALLS_PER_HOUR = 60
REPORTS_PER_DAY = 10
# Result size rule (section 4.1): each result stays under 40,000 characters.
MAX_RESULT_CHARS = 40_000
MAX_LISTING_TEXT_CHARS = 6_000
MAX_HISTORY_EVENTS = 30
MAX_PHOTO_SEQS = 60
MAX_CLAIM_ITEMS = 40
MAX_SCREEN_RESULTS = 40
MAX_VERIFY_RESULTS = 10
MAX_VERIFY_PHOTO_KEYS = 10
MAX_NOTE_CHARS = 500
# Finding and report text limits (sections 6.5 and 7.2).
MAX_REASON_WORDS = 25
MAX_ITEM_WORDS = 40
REPORT_HARD_WORDS = 1_800
MAX_REPORT_SOURCES = 60
MAX_REPORT_ITEMS = 200
MAX_SUMMARY_ITEMS = 5
# The fixed label of each report (section 7.2, header).
REPORT_LABEL = "AI research. Check each item before you act."

# Outcomes that the agent can send to finish_agent_run. lease_expired is set by the worker only.
FINISH_OUTCOMES = ("ok", "partial", "photo_error", "stopped", "error")
# Outcomes that end the job as done. Each other outcome ends the job as failed.
DONE_OUTCOMES = frozenset({"ok", "partial"})

# Research allowlist of section 7.3 (starting list). The setting agents.research_domains replaces it.
DEFAULT_RESEARCH_DOMAINS: tuple[str, ...] = (
    "slc.gov",
    "saltlakecounty.gov",
    "lehi-ut.gov",
    "cityofboise.org",
    "adacounty.id.gov",
    "commerce.utah.gov",
    "ksl.com",
    "sltrib.com",
    "deseret.com",
    "idahostatesman.com",
    "boisedev.com",
)

# ---------------------------------------------------------------- errors

ERROR_CODES: tuple[str, ...] = (
    "paused",
    "lease_active",
    "lease_expired",
    "not_claimable",
    "not_in_claim",
    "wrong_kind",
    "validation_failed",
    "rate_limited",
    "limit_reached",
)
MAX_ERROR_MESSAGE = 300
MAX_ERROR_DETAILS = 50
MAX_DETAIL_CHARS = 200


class AgentError(Exception):
    """A refusal of an agent tool. The tool gives it as the error object of the contract."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Iterable[str] = (),
        retry_after_s: int | None = None,
    ) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"The error code {code!r} is not in the agent contract.")
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = [str(d) for d in details]
        self.retry_after_s = retry_after_s

    def as_object(self) -> dict[str, Any]:
        """Return the error object of error_codes.json."""
        return error_object(self.code, self.message, details=self.details, retry_after_s=self.retry_after_s)


def error_object(
    code: str, message: str, *, details: Sequence[str] = (), retry_after_s: int | None = None
) -> dict[str, Any]:
    """Return {"error": {...}} in the form of error_codes.json. Long values are cut to the limits."""
    err: dict[str, Any] = {"code": code, "message": (message or code)[:MAX_ERROR_MESSAGE]}
    if retry_after_s is not None:
        err["retry_after_s"] = max(1, min(3600, int(retry_after_s)))
    if details:
        err["details"] = [str(d)[:MAX_DETAIL_CHARS] for d in list(details)[:MAX_ERROR_DETAILS]]
    return {"error": err}


# ---------------------------------------------------------------- tokens

CLAIM_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
MANIFEST_PREFIX = b"scout-agent-manifest/v1\n"


def new_claim_token() -> str:
    """Return a new claim token: 32 random bytes in base64url form (43 characters)."""
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> bytes:
    """Return the SHA-256 hash of a token. Scout stores only this hash."""
    return hashlib.sha256(token.encode("utf-8")).digest()


def manifest_token(key: bytes, claim_token: str) -> str:
    """Return the manifest token of a claim (section 4.3 step 2).

    The token is an HMAC of the claim token with the app key. Each tool with the claim token can thus
    give the same manifest URL again. Scout stores only the hash of the manifest token.
    """
    digest = hmac.new(key, MANIFEST_PREFIX + claim_token.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def manifest_url(origin: str, token: str) -> str:
    """Return the manifest URL of section 4.3 step 1."""
    return f"{origin.rstrip('/')}/agent/m/{token}"


# ---------------------------------------------------------------- code rule (section 6.4)

Importance = Literal["must", "nice"]
VerdictWord = Literal["yes", "no", "unclear", "not_shown"]
Confidence = Literal["high", "medium", "low"]
RESULTS: tuple[str, ...] = ("match", "not_shown", "weak", "low_score")


@dataclass(frozen=True)
class RuleCriterion:
    """One criterion of a search as the code rule needs it."""

    id: int
    importance: str
    weight: int


@dataclass(frozen=True)
class Verdict:
    """The verdict and the confidence of one finding."""

    criterion_id: int
    verdict: str
    confidence: str


@dataclass(frozen=True)
class RuleOutcome:
    """Result of the code rule for one listing and one search.

    score_half is the score in half points. The exact value decides "score above 0".
    to_verify is True when the result sends the listing to the verify list (rules 3 and 4).
    """

    result: str
    score_half: int
    to_verify: bool

    @property
    def score(self) -> int:
        """Return the stored integer score. A half point rounds up."""
        return (self.score_half + 1) // 2


def effective_verdict(verdict: str, confidence: str, *, no_photos: bool = False) -> str:
    """Return the verdict that the code rule uses.

    - A "no" with "low" confidence counts as "unclear" (section 6.4).
    - Without photos (path P-C, section 6.9), each "no" counts as "unclear".
    """
    if verdict == "no" and (confidence == "low" or no_photos):
        return "unclear"
    return verdict


def score_half_points(
    criteria: Sequence[RuleCriterion], verdicts: Mapping[int, Verdict], *, no_photos: bool = False
) -> int:
    """Return the score in half points (section 6.5).

    The score is the weight of each "yes" with "high" or "medium" confidence, plus half the weight of
    each "unclear". A "yes" with "low" confidence counts as "unclear".
    """
    total = 0
    for c in criteria:
        v = verdicts[c.id]
        word = effective_verdict(v.verdict, v.confidence, no_photos=no_photos)
        if word == "yes" and v.confidence in ("high", "medium"):
            total += 2 * c.weight
        elif word in ("yes", "unclear"):
            total += c.weight
    return total


def code_rule(
    criteria: Sequence[RuleCriterion], verdicts: Mapping[int, Verdict], *, no_photos: bool = False
) -> RuleOutcome:
    """Apply rules 1 to 5 of section 6.4 in order. The first rule that matches gives the result.

    Each criterion of the search needs exactly one verdict. A missing verdict raises ValueError.
    """
    if not criteria:
        raise ValueError("The search has no criterion.")
    missing = [c.id for c in criteria if c.id not in verdicts]
    if missing:
        raise ValueError(f"No verdict for the criteria {missing}.")
    half = score_half_points(criteria, verdicts, no_photos=no_photos)
    musts = [c for c in criteria if c.importance == "must"]
    if musts:
        words = [
            effective_verdict(verdicts[c.id].verdict, verdicts[c.id].confidence, no_photos=no_photos)
            for c in musts
        ]
        # Rule 1: a must criterion has "no" with high or medium confidence.
        if "no" in words:
            return RuleOutcome("weak", half, False)
        # Rule 2: a must criterion has "not_shown".
        if "not_shown" in words:
            return RuleOutcome("not_shown", half, False)
        # Rule 3: each must criterion is "yes" or "unclear".
        return RuleOutcome("match", half, True)
    # Rule 4 and rule 5: a search with no must criterion.
    if half > 0:
        return RuleOutcome("match", half, True)
    return RuleOutcome("low_score", half, False)


def has_must(criteria: Sequence[RuleCriterion]) -> bool:
    """Return True when the search has one or more must criteria."""
    return any(c.importance == "must" for c in criteria)


@dataclass(frozen=True)
class VerifyEntry:
    """One listing with a "match" result before the verify cap."""

    listing_id: int
    score_half: int
    list_date: date | None = None


def select_verify(entries: Sequence[VerifyEntry], *, cap: int, used: int = 0) -> tuple[list[int], list[int]]:
    """Apply rule 6 of section 6.4. Return (kept listing ids, listing ids above the cap).

    The sort is the screen score, then the list date (newer first), then the listing id.
    used is the count of listings that the run put in the verify list before this call.
    """
    order = sorted(
        entries,
        key=lambda e: (
            -e.score_half,
            0 if e.list_date is not None else 1,
            -(e.list_date.toordinal() if e.list_date is not None else 0),
            e.listing_id,
        ),
    )
    room = max(0, cap - used)
    kept = [e.listing_id for e in order[:room]]
    over = [e.listing_id for e in order[room:]]
    return kept, over


# ---------------------------------------------------------------- text and URL rules


def word_count(text: str | None) -> int:
    """Return the count of words. A word is a run of characters without white space."""
    return len(text.split()) if text else 0


_QUOTED_RE = re.compile(r"[\"“][^\"“”]+[\"”]")


def has_quote(text: str) -> bool:
    """Return True when the text holds quoted words (a text finding quotes its words in the reason)."""
    return bool(_QUOTED_RE.search(text))


def source_host(url: str) -> str:
    """Return the lower-case host of a report source URL. Raise ValueError when the URL is not permitted.

    Rules: https only, a host name, no user name, no white space, 2,000 characters or fewer,
    and no listing portal or portal image host (the same deny list as the egress module).
    """
    if not isinstance(url, str) or not url or len(url) > 2000 or any(ch.isspace() for ch in url):
        raise ValueError("The URL is empty, too long or has white space.")
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as exc:
        raise ValueError("The URL is not valid.") from exc
    if parts.scheme != "https":
        raise ValueError("The URL must use https.")
    host = (parts.hostname or "").rstrip(".").lower()
    if not host or "@" in parts.netloc:
        raise ValueError("The URL must have a host and no user name.")
    if is_denied_host(host):
        raise ValueError("The URL is on a listing portal or a portal image host.")
    return host


def domain_allowed(host: str, domains: Iterable[str]) -> bool:
    """Return True when the host is an allowlisted domain or a subdomain of one."""
    name = host.rstrip(".").lower()
    for d in domains:
        d = d.strip().strip(".").lower()
        if d and (name == d or name.endswith("." + d)):
            return True
    return False


def research_domains(value: object) -> tuple[str, ...]:
    """Return the allowlist from the setting value. A missing or bad value gives the starting list."""
    if isinstance(value, Mapping):
        value = value.get("domains")
    if isinstance(value, list) and value and all(isinstance(d, str) and 0 < len(d) <= 253 for d in value):
        return tuple(d.strip().lower() for d in value)
    return DEFAULT_RESEARCH_DOMAINS


# ---------------------------------------------------------------- input models

PHOTO_KEY_PATTERN = r"^[A-Za-z0-9-]{1,40}_[0-9]{1,4}_[0-9]{1,4}$"
MODEL_PATTERN = r"^(claude-(haiku|sonnet|opus)-[0-9]+(-[0-9]+)*|haiku|sonnet|opus)$"
CONTEXT_KEY_PATTERN = r"^[a-z][a-z0-9_]{0,39}(\.[a-z0-9_]{1,40}){0,3}$"
PHOTO_SET_PATTERN = r"^[A-Za-z0-9:_-]{8,128}$"
ITEM_KEY_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,39}$"

Id = Annotated[int, Field(ge=1, strict=True)]
PhotoKey = Annotated[str, Field(pattern=PHOTO_KEY_PATTERN)]
ContextKey = Annotated[str, Field(pattern=CONTEXT_KEY_PATTERN)]


def _check_words(text: str, limit: int) -> str:
    if text != text.strip() or not text:
        raise ValueError("The text must not be empty or start or end with a space.")
    if word_count(text) > limit:
        raise ValueError(f"The text has more than {limit} words.")
    return text


class Box(BaseModel):
    """Approximate box as fractions of the photo width and height."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    x: Annotated[float, Field(ge=0, le=1)]
    y: Annotated[float, Field(ge=0, le=1)]
    w: Annotated[float, Field(gt=0, le=1)]
    h: Annotated[float, Field(gt=0, le=1)]


class Evidence(BaseModel):
    """One evidence photo of a finding."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    photo_key: PhotoKey
    seq: Annotated[int, Field(ge=0, le=999, strict=True)]
    region: Annotated[str, Field(min_length=1, max_length=60)] | Box | None = None


class Finding(BaseModel):
    """One finding (section 6.5). The server sets the criteria version and the photo set from the claim."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    criterion_id: Id
    stage: Literal["screen", "verify"]
    model: Annotated[str, Field(pattern=MODEL_PATTERN)]
    verdict: VerdictWord
    confidence: Confidence
    evidence: Annotated[list[Evidence], Field(max_length=3)]
    reason: Annotated[str, Field(max_length=300)]
    source: Literal["photo", "text", "both", "code"]

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        return _check_words(value, MAX_REASON_WORDS)

    @model_validator(mode="after")
    def _yes_no_evidence(self) -> Finding:
        if self.verdict in ("yes", "no") and not self.evidence:
            if not (self.source == "text" and has_quote(self.reason)):
                raise ValueError(
                    "A yes or no verdict needs one photo or more, "
                    "or source text with quoted words in the reason."
                )
        return self


class ScreenResult(BaseModel):
    """One result of submit_screen_results."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_id: Id
    listing_id: Id
    photos_seen: Annotated[int, Field(ge=0, le=200, strict=True)]
    findings: Annotated[list[Finding], Field(min_length=1, max_length=8)]

    @model_validator(mode="after")
    def _stage(self) -> ScreenResult:
        if any(f.stage != "screen" for f in self.findings):
            raise ValueError("Each finding of submit_screen_results must have the stage screen.")
        return self


class ScreenInput(BaseModel):
    """The results list of submit_screen_results."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    results: Annotated[list[ScreenResult], Field(min_length=1, max_length=MAX_SCREEN_RESULTS)]


class VerifyResult(BaseModel):
    """One result of submit_verified_findings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    listing_id: Id
    findings: Annotated[list[Finding], Field(min_length=1, max_length=8)]
    staging_or_edit_signs: Annotated[str, Field(max_length=300)] | None = None

    @field_validator("staging_or_edit_signs")
    @classmethod
    def _signs(cls, value: str | None) -> str | None:
        return None if value is None else _check_words(value, MAX_REASON_WORDS)

    @model_validator(mode="after")
    def _stage(self) -> VerifyResult:
        if any(f.stage != "verify" for f in self.findings):
            raise ValueError("Each finding of submit_verified_findings must have the stage verify.")
        return self


class VerifyInput(BaseModel):
    """The results list of submit_verified_findings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    results: Annotated[list[VerifyResult], Field(min_length=1, max_length=MAX_VERIFY_RESULTS)]


Section = Literal[
    "summary",
    "photos",
    "listing_text",
    "street",
    "news",
    "hoa",
    "schools",
    "noise",
    "questions",
    "gaps",
    "sources",
]
ItemType = Literal["photo", "text", "web", "interpretation", "question", "gap"]


class ReportItem(BaseModel):
    """One report item as the agent sends it (section 7.2). The agent never sets unverified_source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: Annotated[str, Field(pattern=ITEM_KEY_PATTERN)]
    section: Section
    type: ItemType
    text: Annotated[str, Field(max_length=400)]
    photo_keys: Annotated[list[PhotoKey], Field(min_length=1, max_length=3)] | None = None
    refs: Annotated[list[ContextKey], Field(min_length=1, max_length=10)] | None = None
    url: Annotated[str, Field(max_length=2000)] | None = None
    accessed: date | None = None

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        return _check_words(value, MAX_ITEM_WORDS)

    @field_validator("accessed", mode="before")
    @classmethod
    def _accessed(cls, value: object) -> object:
        if value is not None and not (
            isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value)
        ):
            raise ValueError("accessed must be a date in the form YYYY-MM-DD.")
        return value

    @model_validator(mode="after")
    def _rules(self) -> ReportItem:
        for name in ("photo_keys", "refs"):
            values = getattr(self, name)
            if values is not None and len(set(values)) != len(values):
                raise ValueError(f"{name} has a value two times.")
        if self.type == "photo" and not self.photo_keys:
            raise ValueError("A photo item needs photo_keys.")
        if self.type == "web":
            if self.url is None or self.accessed is None:
                raise ValueError("A web item needs url and accessed.")
        elif self.url is not None or self.accessed is not None:
            raise ValueError("Only a web item can have url or accessed.")
        if self.type == "interpretation" and not self.refs:
            raise ValueError("An interpretation item needs one refs key or more.")
        if self.section == "sources" and self.type != "web":
            raise ValueError("An item of the section sources must have the type web.")
        if self.section == "gaps" and self.type != "gap":
            raise ValueError("An item of the section gaps must have the type gap.")
        return self


class ReportInput(BaseModel):
    """The report of save_research_report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: Annotated[str, Field(pattern=MODEL_PATTERN)]
    photo_set: Annotated[str, Field(pattern=PHOTO_SET_PATTERN)]
    items: Annotated[list[ReportItem], Field(min_length=1, max_length=MAX_REPORT_ITEMS)]

    @model_validator(mode="after")
    def _rules(self) -> ReportInput:
        keys = [i.key for i in self.items]
        if len(set(keys)) != len(keys):
            raise ValueError("Each item key must be unique in the report.")
        summary = sum(1 for i in self.items if i.section == "summary")
        if not 1 <= summary <= MAX_SUMMARY_ITEMS:
            raise ValueError(f"The report needs 1 to {MAX_SUMMARY_ITEMS} summary items.")
        if sum(1 for i in self.items if i.type == "web") > MAX_REPORT_SOURCES:
            raise ValueError(f"The report can have {MAX_REPORT_SOURCES} web items or fewer.")
        if sum(word_count(i.text) for i in self.items) > REPORT_HARD_WORDS:
            raise ValueError(f"The report body has more than {REPORT_HARD_WORDS} words.")
        return self


def validation_details(exc: ValidationError, prefix: str = "") -> list[str]:
    """Return the failed fields of a validation error as 'path: message' texts, with no input values."""
    out: list[str] = []
    for err in exc.errors(include_url=False, include_input=False):
        path = ".".join(str(p) for p in err.get("loc", ()))
        if prefix:
            path = f"{prefix}.{path}" if path else prefix
        out.append(f"{path or '(root)'}: {err.get('msg', 'not valid')}")
    return out


def parse_model(model: type[BaseModel], value: Any, prefix: str = "") -> Any:
    """Validate a value against an input model. Raise AgentError validation_failed with the field paths."""
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        raise AgentError(
            "validation_failed",
            "The arguments do not agree with the agent contract. Correct the named fields.",
            details=validation_details(exc, prefix),
        ) from None


@dataclass
class ReportCheck:
    """Server checks of a report that need the stored listing data (section 7.5 rule 4)."""

    photo_keys: frozenset[str]
    context_keys: frozenset[str]
    domains: tuple[str, ...]
    errors: list[str] = field(default_factory=list)


def check_report(report: ReportInput, check: ReportCheck) -> list[dict[str, Any]]:
    """Check the report against the listing. Return the stored items with unverified_source.

    Raise AgentError validation_failed when a photo key, a refs key or a URL is not valid.
    """
    errors: list[str] = []
    stored: list[dict[str, Any]] = []
    for n, item in enumerate(report.items):
        path = f"report.items.{n}"
        for key in item.photo_keys or ():
            if key not in check.photo_keys:
                errors.append(f"{path}.photo_keys: {key} is not in the photo set of the listing.")
        for ref in item.refs or ():
            if ref not in check.context_keys:
                errors.append(f"{path}.refs: {ref} is not a context key of the listing.")
        out: dict[str, Any] = {"key": item.key, "section": item.section, "type": item.type, "text": item.text}
        if item.photo_keys:
            out["photo_keys"] = list(item.photo_keys)
        if item.refs:
            out["refs"] = list(item.refs)
        if item.type == "web":
            assert item.url is not None and item.accessed is not None
            try:
                host = source_host(item.url)
            except ValueError as exc:
                errors.append(f"{path}.url: {exc}")
                continue
            out["url"] = item.url
            out["accessed"] = item.accessed.isoformat()
            out["unverified_source"] = not domain_allowed(host, check.domains)
        stored.append(out)
    if errors:
        raise AgentError(
            "validation_failed", "The report does not agree with the server rules.", details=errors
        )
    return stored


def source_count(items: Iterable[Mapping[str, Any]]) -> int:
    """Return the count of distinct source URLs of the stored items."""
    return len({i["url"] for i in items if i.get("type") == "web" and i.get("url")})


def report_words(items: Iterable[Mapping[str, Any]]) -> int:
    """Return the word count of the report body."""
    return sum(word_count(str(i.get("text", ""))) for i in items)
