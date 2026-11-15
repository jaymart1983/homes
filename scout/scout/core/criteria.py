"""Photo criteria service (subsystem-ai-agents.md sections 5.1 and 5.3, PLAN.md section 13.7 row AG-2).

This module is the one write path for core.photo_criterion. The UI (scout/scout/api/criteria.py) and the
review handler "criterion_suggestion" call it. There is no MCP write tool for criteria. An outside AI sends
a criteria request through send_to_scout. The submission code then calls suggest(). A person accepts the
review item, and the handler applies it through this module.

Rules:
1. Each write goes through one change set (scout/scout/core/changesets.py). Each changed column gives one
   ops.audit_log row. An undo of the change set restores the earlier criterion values.
2. The criteria version of the search increases by 1 for each transaction that changes a screening column.
   The trigger core.photo_criterion_guard (migration 0850) does the increase for each writer.
3. A saved search has 8 or fewer live criteria. A live criterion is active and not hidden.
4. 3 or fewer saved searches have live criteria.
5. A removal sets active to false. No code deletes a criterion.
6. The key of a criterion does not change. It is the stable name of the criterion in its search.
7. The service checks each limit before the write. The trigger checks the same limits for each writer.

The limits of the text fields follow the agent contract (scout/contracts/agent/manifest.schema.json).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import psycopg
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from scout.core import review
from scout.core.changesets import ChangeSet

TABLE = "core.photo_criterion"
MAX_ACTIVE = 8
MAX_SCREENED_SEARCHES = 3
FIRST_VERSION = 1
SCREEN_FIELDS = (
    "key",
    "label",
    "definition",
    "importance",
    "weight",
    "where_visible",
    "not_evidence",
    "keywords",
    "photo_tags",
)
EDIT_FIELDS = (*SCREEN_FIELDS, "sort", "active")
_LIMIT_CONSTRAINTS = frozenset({"photo_criterion_active_limit", "photo_criterion_search_limit"})
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# The same key as the trigger of migration 0850. All criteria changes wait for this lock.
_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtextextended('core.photo_criterion', 0))"


class CriteriaError(Exception):
    """Base class of the criteria errors. The message is safe to show to a person."""


class CriteriaInputError(CriteriaError):
    """A value is not valid."""


class CriterionNotFound(CriteriaError):
    """The criterion does not exist in the saved search."""


class CriteriaLimit(CriteriaError):
    """The change breaks the limit of 8 live criteria or of 3 AI-screened searches."""


class VersionConflict(CriteriaError):
    """The criteria version changed after the person opened the editor."""


# Input models -----------------------------------------------------------------------------------

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Definition = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
NotEvidence = Annotated[str, StringConstraints(strip_whitespace=True, max_length=400)]
Keyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
PhotoTag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Key = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_]{0,59}$")]
Importance = Literal["must", "nice"]
WhereVisible = Literal["interior", "exterior", "view", "any"]


def _clean_text(value: Any) -> Any:
    if isinstance(value, str) and _CONTROL.search(value):
        raise ValueError("The text has a control character.")
    return value


def _clean_list(value: Any) -> Any:
    """Remove repeated items (case is ignored). Keep the first spelling and the order."""
    if not isinstance(value, list):
        return value
    seen: set[str] = set()
    out = []
    for item in value:
        if isinstance(item, str):
            _clean_text(item)
            norm = item.strip().casefold()
            if norm in seen:
                continue
            seen.add(norm)
        out.append(item)
    return out


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("label", "definition", "not_evidence", mode="before", check_fields=False)
    @classmethod
    def _text(cls, value: Any) -> Any:
        return _clean_text(value)

    @field_validator("not_evidence", mode="after", check_fields=False)
    @classmethod
    def _empty_is_none(cls, value: str | None) -> str | None:
        return value or None

    @field_validator("keywords", "photo_tags", mode="before", check_fields=False)
    @classmethod
    def _lists(cls, value: Any) -> Any:
        return _clean_list(value)


class CriterionNew(_Base):
    """A new photo criterion."""

    key: Key
    label: Label
    definition: Definition
    importance: Importance
    weight: int = Field(default=3, ge=1, le=5, strict=True)
    where_visible: WhereVisible
    not_evidence: NotEvidence | None = None
    keywords: list[Keyword] = Field(default_factory=list, max_length=20)
    photo_tags: list[PhotoTag] = Field(default_factory=list, max_length=20)
    sort: int = Field(default=100, ge=0, le=32767, strict=True)


class CriterionPatch(_Base):
    """A change of one criterion. Only the given fields change. The key never changes."""

    label: Label | None = None
    definition: Definition | None = None
    importance: Importance | None = None
    weight: int | None = Field(default=None, ge=1, le=5, strict=True)
    where_visible: WhereVisible | None = None
    not_evidence: NotEvidence | None = None
    keywords: list[Keyword] | None = Field(default=None, max_length=20)
    photo_tags: list[PhotoTag] | None = Field(default=None, max_length=20)
    sort: int | None = Field(default=None, ge=0, le=32767, strict=True)
    active: bool | None = Field(default=None, strict=True)

    def values(self) -> dict[str, Any]:
        """Return the given fields. A given null is a value only for not_evidence."""
        out: dict[str, Any] = {}
        for name in self.model_fields_set:
            value = getattr(self, name)
            if value is None and name != "not_evidence":
                raise CriteriaInputError(f"The field {name} cannot be empty.")
            out[name] = value
        return out


def _error_text(exc: ValidationError) -> str:
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first.get("loc", ())) or "value"
    return f"The field {where} is not valid: {first.get('msg', 'bad value')}."


def parse_new(data: Mapping[str, Any] | CriterionNew) -> CriterionNew:
    """Return a checked new criterion. Raise CriteriaInputError for a bad value."""
    if isinstance(data, CriterionNew):
        return data
    if not isinstance(data, Mapping):
        raise CriteriaInputError("The criterion must be a JSON object.")
    try:
        return CriterionNew.model_validate(dict(data))
    except ValidationError as exc:
        raise CriteriaInputError(_error_text(exc)) from None


def parse_patch(data: Mapping[str, Any] | CriterionPatch) -> CriterionPatch:
    """Return a checked change. Raise CriteriaInputError for a bad value or an empty change."""
    if isinstance(data, CriterionPatch):
        patch = data
    elif not isinstance(data, Mapping):
        raise CriteriaInputError("The change must be a JSON object.")
    else:
        if "key" in data:
            raise CriteriaInputError("The key of a criterion cannot change. Add a new criterion.")
        try:
            patch = CriterionPatch.model_validate(dict(data))
        except ValidationError as exc:
            raise CriteriaInputError(_error_text(exc)) from None
    if not patch.model_fields_set:
        raise CriteriaInputError("The change has no field.")
    return patch


def check_search_id(search_id: Any) -> int:
    if not isinstance(search_id, int) or isinstance(search_id, bool) or not 0 < search_id < 2**63:
        raise CriteriaInputError("The saved search id must be a positive integer.")
    return search_id


# Read -------------------------------------------------------------------------------------------

_COLUMNS = (
    "id, saved_search_id, key, label, definition, importance, weight, where_visible, not_evidence,"
    " keywords, photo_tags, active, sort, hidden_at, created_at, created_by, updated_at, updated_by"
)


async def get_version(conn: AsyncConnection, search_id: int) -> int:
    """Return the criteria version of a saved search. A search with no row has version 1."""
    cur = await conn.execute(
        "SELECT version FROM core.criteria_version WHERE saved_search_id = %s", (search_id,)
    )
    row = await cur.fetchone()
    return int(row[0]) if row else FIRST_VERSION


async def list_criteria(conn: AsyncConnection, search_id: int, *, live_only: bool = False) -> list[dict]:
    """Return the criteria of a saved search in sort order. Each row has the flag live."""
    q = f"SELECT {_COLUMNS} FROM core.photo_criterion WHERE saved_search_id = %s"  # noqa: S608 - _COLUMNS is a constant. Values are bound.
    if live_only:
        q += " AND active AND hidden_at IS NULL"
    q += " ORDER BY sort, id"
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(q, (search_id,))  # type: ignore[arg-type]
        rows = await cur.fetchall()
    for r in rows:
        r["live"] = bool(r["active"]) and r["hidden_at"] is None
    return rows


async def get_criterion(conn: AsyncConnection, criterion_id: int) -> dict | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_COLUMNS} FROM core.photo_criterion WHERE id = %s",  # type: ignore[arg-type]  # noqa: S608 - _COLUMNS is a constant.
            (criterion_id,),
        )
        return await cur.fetchone()


async def list_searches(conn: AsyncConnection) -> list[dict]:
    """Return each saved search that has a criterion or a version row, with its counts and version."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.saved_search_id,
                   coalesce(v.version, %s) AS criteria_version,
                   count(c.id) FILTER (WHERE c.active AND c.hidden_at IS NULL) AS live_count,
                   count(c.id) AS total_count
              FROM (SELECT saved_search_id FROM core.photo_criterion
                    UNION SELECT saved_search_id FROM core.criteria_version) s
              LEFT JOIN core.criteria_version v ON v.saved_search_id = s.saved_search_id
              LEFT JOIN core.photo_criterion c ON c.saved_search_id = s.saved_search_id
             GROUP BY s.saved_search_id, v.version
             ORDER BY s.saved_search_id
            """,
            (FIRST_VERSION,),
        )
        rows = await cur.fetchall()
    names = await search_names(conn, [r["saved_search_id"] for r in rows])
    for r in rows:
        r["name"] = names.get(r["saved_search_id"])
        r["ai_screen"] = r["live_count"] > 0
    return rows


async def search_names(conn: AsyncConnection, ids: list[int]) -> dict[int, str]:
    """Return the names of saved searches. core.saved_search belongs to UI-01 and can be absent."""
    if not ids:
        return {}
    cur = await conn.execute("SELECT to_regclass('core.saved_search') IS NOT NULL")
    found = await cur.fetchone()
    if not found or not found[0]:
        return {}
    try:
        async with conn.transaction():
            cur = await conn.execute("SELECT id, name FROM core.saved_search WHERE id = ANY(%s)", (ids,))
            return {int(r[0]): str(r[1]) for r in await cur.fetchall() if r[1]}
    except psycopg.Error:
        # The table has another form, or the role cannot read it. The editor then shows the id only.
        return {}


async def snapshot(conn: AsyncConnection, search_id: int) -> dict[str, Any]:
    """Return the live criteria and the version of a search in the form of the agent contract.

    The agent tools (AG-4b) store this value in jobs.agent_run.criteria. The caller adds the name.
    Read the value in the transaction of the claim, so that the version matches the criteria.
    """
    rows = await list_criteria(conn, search_id, live_only=True)
    return {
        "saved_search_id": search_id,
        "criteria_version": await get_version(conn, search_id),
        "criteria": [
            {
                "id": r["id"],
                "key": r["key"],
                "label": r["label"],
                "definition": r["definition"],
                "importance": r["importance"],
                "weight": r["weight"],
                "where_visible": r["where_visible"],
                "not_evidence": r["not_evidence"],
                "keywords": list(r["keywords"]),
                "photo_tags": list(r["photo_tags"]),
            }
            for r in rows
        ],
    }


async def history(conn: AsyncConnection, search_id: int, *, limit: int = 30) -> list[dict[str, Any]]:
    """Return the newest change sets of the criteria of a search, each with its audit rows.

    The undo rows of a change set are included. A change set with no id (a direct database write) is
    one group for each audit row.
    """
    limit = max(1, min(int(limit), 100))
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT a.id, a.at, a.actor, a.channel, a.route, a.row_id, a.action, a.field,
                   a.old_value, a.new_value, a.change_set_id, cs.undone_at, cs.undone_by, cs.origin
              FROM ops.audit_log a
              LEFT JOIN ops.change_set cs ON cs.id = a.change_set_id
             WHERE a.table_name = 'core.photo_criterion'
               AND a.row_id IN (SELECT id::text FROM core.photo_criterion WHERE saved_search_id = %s)
             ORDER BY a.id DESC
             LIMIT 1000
            """,
            (search_id,),
        )
        rows = await cur.fetchall()
    groups: dict[Any, dict[str, Any]] = {}
    for r in rows:
        gkey = r["change_set_id"] if r["change_set_id"] is not None else f"audit:{r['id']}"
        g = groups.get(gkey)
        if g is None:
            if len(groups) >= limit:
                continue
            g = groups[gkey] = {
                "change_set_id": r["change_set_id"],
                "at": r["at"],
                "actor": r["actor"],
                "origin": r["origin"],
                "undone_at": r["undone_at"],
                "undone_by": r["undone_by"],
                "changes": [],
            }
        # The newest row comes first. The time of the group is the time of its first change.
        g["at"] = min(g["at"], r["at"])
        if r["action"] != "undo":
            g["actor"] = r["actor"]
        g["changes"].append(
            {
                "criterion_id": int(r["row_id"]) if r["row_id"].isdigit() else r["row_id"],
                "action": r["action"],
                "field": r["field"],
                "old_value": _show(r["old_value"]),
                "new_value": _show(r["new_value"]),
                "route": r["route"],
            }
        )
    out = list(groups.values())
    for g in out:
        g["changes"].reverse()
        g["can_undo"] = g["change_set_id"] is not None and g["undone_at"] is None
    return out


def _show(value: Any) -> Any:
    """Return only the screening fields of a full-row value (an insert). Keep other values."""
    if isinstance(value, dict) and "key" in value and "definition" in value:
        return {k: value.get(k) for k in (*SCREEN_FIELDS, "active", "sort")}
    return value


async def recent_findings(conn: AsyncConnection, criterion_id: int, *, limit: int = 20) -> list[dict]:
    """Return the newest finding of the criterion for each of the last screened listings.

    The "Test this criterion" button uses it. It sends no AI request. The reason is untrusted text.
    """
    limit = max(1, min(int(limit), 20))
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT f.listing_id, f.stage, f.verdict, f.confidence, f.reason, f.source,
                   f.criteria_version, f.created_at, l.address_line, l.city
              FROM (SELECT DISTINCT ON (listing_id) *
                      FROM core.photo_finding
                     WHERE criterion_id = %s
                     ORDER BY listing_id, created_at DESC, id DESC) f
              JOIN core.listing l ON l.id = f.listing_id
             ORDER BY f.created_at DESC
             LIMIT %s
            """,
            (criterion_id, limit),
        )
        return await cur.fetchall()


# Write ------------------------------------------------------------------------------------------


@dataclass
class SaveResult:
    criterion_id: int
    criteria_version: int
    change_set_id: int | None
    changed: list[str] = field(default_factory=list)
    created: bool = False


async def _lock_and_check_version(conn: AsyncConnection, search_id: int, expected: int | None) -> int:
    await conn.execute(_LOCK_SQL)
    version = await get_version(conn, search_id)
    if expected is not None and expected != version:
        raise VersionConflict(
            f"The criteria changed after you opened them (version {expected}, now {version}). "
            "Load them again."
        )
    return version


async def _check_limits(conn: AsyncConnection, search_id: int, criterion_id: int | None) -> None:
    """Raise CriteriaLimit when one more live criterion in the search breaks a limit."""
    cur = await conn.execute(
        "SELECT count(*) FROM core.photo_criterion"
        " WHERE saved_search_id = %s AND active AND hidden_at IS NULL AND id IS DISTINCT FROM %s",
        (search_id, criterion_id),
    )
    row = await cur.fetchone()
    live = int(row[0]) if row else 0
    if live >= MAX_ACTIVE:
        raise CriteriaLimit(
            f"A saved search can have {MAX_ACTIVE} active photo criteria or fewer. Remove a criterion first."
        )
    if live == 0:
        cur = await conn.execute(
            "SELECT count(DISTINCT saved_search_id) FROM core.photo_criterion"
            " WHERE active AND hidden_at IS NULL AND saved_search_id <> %s",
            (search_id,),
        )
        row = await cur.fetchone()
        if row and int(row[0]) >= MAX_SCREENED_SEARCHES:
            raise CriteriaLimit(
                f"Only {MAX_SCREENED_SEARCHES} saved searches can have active photo criteria. "
                "Remove the criteria of another search first."
            )


def _map_db_error(exc: psycopg.errors.CheckViolation) -> CriteriaError:
    name = getattr(exc.diag, "constraint_name", None)
    if name in _LIMIT_CONSTRAINTS:
        return CriteriaLimit(exc.diag.message_primary or "The change breaks a criteria limit.")
    return CriteriaInputError(
        "A value breaks a rule of the criteria table." + (f" Rule: {name}." if name else "")
    )


async def add(
    cs: ChangeSet,
    search_id: int,
    data: Mapping[str, Any] | CriterionNew,
    *,
    expected_version: int | None = None,
) -> SaveResult:
    """Add a criterion to a saved search.

    A removed criterion with the same key comes back with the new values. A live criterion with the
    same key gives CriteriaInputError.
    """
    search_id = check_search_id(search_id)
    new = parse_new(data)
    conn = cs.conn
    try:
        async with conn.transaction():
            await _lock_and_check_version(conn, search_id, expected_version)
            cur = await conn.execute(
                "SELECT id, active, hidden_at IS NOT NULL FROM core.photo_criterion"
                " WHERE saved_search_id = %s AND key = %s FOR UPDATE",
                (search_id, new.key),
            )
            old = await cur.fetchone()
            if old is not None and old[1] and not old[2]:
                raise CriteriaInputError(
                    f"The search has a criterion with the key {new.key} already. Change that criterion."
                )
            await _check_limits(conn, search_id, int(old[0]) if old else None)
            values = new.model_dump()
            if old is None:
                key = await cs.insert(TABLE, {"saved_search_id": search_id, **values})
                criterion_id = int(key["id"])
                changed = list(values)
                created = True
            else:
                criterion_id = int(old[0])
                if old[2]:
                    await cs.unhide(TABLE, {"id": criterion_id})
                values.pop("key")
                values["active"] = True
                diff = await cs.update(TABLE, {"id": criterion_id}, values, lock=False)
                changed = sorted(diff) + (["hidden_at"] if old[2] else [])
                created = False
            version = await get_version(conn, search_id)
    except psycopg.errors.CheckViolation as exc:
        raise _map_db_error(exc) from None
    return SaveResult(criterion_id, version, cs.id, changed, created)


async def change(
    cs: ChangeSet,
    search_id: int,
    criterion_id: int,
    data: Mapping[str, Any] | CriterionPatch,
    *,
    expected_version: int | None = None,
) -> SaveResult:
    """Change fields of one criterion. A value equal to the current value is not a change."""
    search_id = check_search_id(search_id)
    patch = parse_patch(data)
    values = patch.values()
    conn = cs.conn
    try:
        async with conn.transaction():
            await _lock_and_check_version(conn, search_id, expected_version)
            cur = await conn.execute(
                "SELECT saved_search_id, active, hidden_at IS NOT NULL FROM core.photo_criterion"
                " WHERE id = %s FOR UPDATE",
                (criterion_id,),
            )
            row = await cur.fetchone()
            if row is None or int(row[0]) != search_id:
                raise CriterionNotFound(
                    f"The criterion {criterion_id} does not exist in saved search {search_id}."
                )
            if row[2]:
                raise CriteriaInputError(
                    f"The criterion {criterion_id} was removed by an undo. Add it again with its key."
                )
            if values.get("active") is True and not row[1]:
                await _check_limits(conn, search_id, criterion_id)
            diff = await cs.update(TABLE, {"id": criterion_id}, values, lock=False)
            version = await get_version(conn, search_id)
    except psycopg.errors.CheckViolation as exc:
        raise _map_db_error(exc) from None
    return SaveResult(criterion_id, version, cs.id, sorted(diff))


async def remove(
    cs: ChangeSet, search_id: int, criterion_id: int, *, expected_version: int | None = None
) -> SaveResult:
    """Remove a criterion: set active to false. The row stays for the findings and the history."""
    return await change(cs, search_id, criterion_id, {"active": False}, expected_version=expected_version)


# Suggestions from an AI (review item kind criterion_suggestion) ----------------------------------

SUGGESTION_KIND = "criterion_suggestion"
SUGGESTION_ACTIONS = ("add", "change", "remove")


def check_suggestion(refs: Mapping[str, Any]) -> tuple[int, str, int | None, Any]:
    """Check the refs of a criterion suggestion. Return (search_id, action, criterion_id, value).

    refs:
      saved_search_id  The saved search.
      action           add, change or remove.
      criterion_id     The criterion of a change or a removal.
      criterion        The fields of a new criterion (add) or the changed fields (change).
    """
    search_id = check_search_id(refs.get("saved_search_id"))
    action = refs.get("action")
    if action not in SUGGESTION_ACTIONS:
        raise CriteriaInputError("The suggestion action must be add, change or remove.")
    criterion_id = refs.get("criterion_id")
    if action == "add":
        if criterion_id is not None:
            raise CriteriaInputError("A suggestion to add a criterion has no criterion_id.")
        return search_id, action, None, parse_new(refs.get("criterion"))  # type: ignore[arg-type]
    if not isinstance(criterion_id, int) or isinstance(criterion_id, bool) or criterion_id <= 0:
        raise CriteriaInputError("A suggestion to change or remove a criterion needs its criterion_id.")
    if action == "change":
        return search_id, action, criterion_id, parse_patch(refs.get("criterion"))  # type: ignore[arg-type]
    if refs.get("criterion") not in (None, {}):
        raise CriteriaInputError("A suggestion to remove a criterion has no criterion fields.")
    return search_id, action, criterion_id, None


def _suggestion_summary(search_id: int, action: str, criterion_id: int | None) -> str:
    # Code writes the summary from typed values only. The label of an AI stays in refs.
    if action == "add":
        return f"Photo criterion suggestion for saved search {search_id}: add one criterion."
    if action == "change":
        return f"Photo criterion suggestion for saved search {search_id}: change criterion {criterion_id}."
    return f"Photo criterion suggestion for saved search {search_id}: remove criterion {criterion_id}."


async def suggest(
    conn: AsyncConnection,
    search_id: int,
    action: str,
    *,
    criterion: Mapping[str, Any] | None = None,
    criterion_id: int | None = None,
    extra_refs: Mapping[str, Any] | None = None,
) -> int:
    """Add one open criterion_suggestion review item. Return its id. The criteria do not change.

    The submission processing (SUB-01) and the preference profile (JRN-01) call this function.
    extra_refs holds the links of the source, for example {"submission_item_id": 7}.
    """
    refs: dict[str, Any] = dict(extra_refs or {})
    for reserved in ("saved_search_id", "action", "criterion_id", "criterion", "handler"):
        refs.pop(reserved, None)
    refs.update({"saved_search_id": search_id, "action": action})
    if criterion_id is not None:
        refs["criterion_id"] = criterion_id
    if criterion is not None:
        refs["criterion"] = dict(criterion)
    sid, act, cid, value = check_suggestion(refs)
    if value is not None:
        # Store the checked values, so that the review list shows what accept applies.
        refs["criterion"] = value.model_dump() if act == "add" else value.values()
    if cid is not None:
        found = await get_criterion(conn, cid)
        if found is None or int(found["saved_search_id"]) != sid:
            raise CriterionNotFound(f"The criterion {cid} does not exist in saved search {sid}.")
    return await review.create(conn, SUGGESTION_KIND, _suggestion_summary(sid, act, cid), refs)


async def _accept_suggestion(cs: ChangeSet, item: review.ReviewItem, choice: str) -> None:
    """Apply an accepted suggestion through the same service functions as the UI."""
    try:
        search_id, action, criterion_id, value = check_suggestion(item.refs)
        if action == "add":
            await add(cs, search_id, value)
        elif action == "change":
            assert criterion_id is not None
            await change(cs, search_id, criterion_id, value)
        else:
            assert criterion_id is not None
            await remove(cs, search_id, criterion_id)
    except CriteriaError as exc:
        raise review.ReviewInputError(str(exc)) from None


review.register_handler(
    SUGGESTION_KIND,
    review.ReviewHandler(
        apply=_accept_suggestion,
        choices=(review.ACCEPT,),
        description="Apply a photo criterion suggestion of an AI through the criteria service.",
    ),
)
