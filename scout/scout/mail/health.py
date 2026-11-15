"""Health alerts of the mail push listener (work package M8a, design subsystem-mail.md section 8).

Rule of the design: the worker sends a push alert to the owner when a JMAP call returns 401 or 403, or
when the push listener cannot connect for 5 minutes.

This module writes admin alerts to ops.notification only. The alert step of the worker (scout.jobs.alerts)
sends one Web Push for each new alert to each admin phone, one time each minute.

Rules:
- A refused key (HTTP 401 or 403) writes one alert at once. It also sets ops.mail_accounts.auth_failed_at.
- A stream that is down for DOWN_AFTER_S seconds writes one alert.
- The next good connection clears the fault. A later fault writes a new alert.
- check() also reads the refusal marks that the app container wrote (auth_failed_at) and writes one alert
  for each mark.
- No alert holds a key, a URL or text from a message.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger("scout.mail.health")

DOWN_AFTER_S = 300.0
KIND_DOWN = "mail.listener_down"
KIND_KEY = "mail.key_refused"


class HealthStore(Protocol):
    """The database calls of the health check. scout.mail.listener.PgStore is the real one."""

    async def alert(self, kind: str, title: str, body: str, refs: Mapping[str, Any]) -> None: ...

    async def mark_auth_failed(self, slot: str) -> None: ...

    async def clear_auth_failed(self, slot: str) -> None: ...

    async def auth_marks(self) -> list[tuple[str, str]]: ...


@dataclass
class _SlotState:
    down_since: float | None = None
    down_alerted: bool = False
    key_alerted: bool = False
    # Count of faults since the worker start. It makes the refs of each new alert unique.
    episode: int = 0


class ListenerHealth:
    """Track the state of each listener stream and write the alerts."""

    def __init__(
        self,
        store: HealthStore,
        *,
        down_after_s: float = DOWN_AFTER_S,
        clock: Callable[[], float] = time.monotonic,
        started_at: str | None = None,
    ) -> None:
        self.store = store
        self.down_after_s = down_after_s
        self._clock = clock
        # The start time makes the alert refs of this worker process different from an older process.
        self._started = started_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self._slots: dict[str, _SlotState] = {}

    def _slot(self, slot: str) -> _SlotState:
        return self._slots.setdefault(slot, _SlotState())

    def is_down(self, slot: str) -> bool:
        return self._slot(slot).down_since is not None

    async def connected(self, slot: str) -> None:
        """Record a good connection. Clear the fault state and the refusal mark of the worker key."""
        state = self._slot(slot)
        if state.down_since is not None or state.key_alerted:
            log.info("The mail listener of the account %s is connected again.", slot)
        was_refused = state.key_alerted
        state.down_since, state.down_alerted, state.key_alerted = None, False, False
        if was_refused:
            await self.store.clear_auth_failed(slot)

    async def failed(self, slot: str, reason: str) -> None:
        """Record that the stream is down. Write the alert when it is down for down_after_s seconds."""
        state = self._slot(slot)
        if state.down_since is None:
            state.down_since = self._clock()
            state.episode += 1
            log.warning("The mail listener of the account %s is down: %s", slot, reason)
        await self._check_down(slot, state)

    async def auth_failed(self, slot: str) -> None:
        """Record that the mail server refused the worker key. Write one alert at once."""
        state = self._slot(slot)
        if state.down_since is None:
            state.down_since = self._clock()
            state.episode += 1
        if state.key_alerted:
            return
        state.key_alerted = True
        log.error("The mail server refused the worker key of the account %s (HTTP 401 or 403).", slot)
        await self.store.mark_auth_failed(slot)
        await self.store.alert(
            KIND_KEY,
            "Mail key refused",
            f"The mail server refused the worker key of the mail account {slot}. "
            "New mail gives no notification. Make a new key with the runbook mail-push.md.",
            {"slot": slot, "container": "worker", "since": self._started, "n": state.episode},
        )

    async def _check_down(self, slot: str, state: _SlotState) -> None:
        if state.down_since is None or state.down_alerted or state.key_alerted:
            return
        if self._clock() - state.down_since < self.down_after_s:
            return
        state.down_alerted = True
        minutes = max(1, round(self.down_after_s / 60))
        await self.store.alert(
            KIND_DOWN,
            "Mail listener down",
            f"The mail listener of the account {slot} cannot connect to the mail server for {minutes} "
            "minutes. New mail gives no notification. Read the runbook mail-push.md.",
            {"slot": slot, "since": self._started, "n": state.episode},
        )

    async def check(self) -> None:
        """Run the timed checks. The listener calls this each 30 seconds."""
        for slot, state in list(self._slots.items()):
            await self._check_down(slot, state)
        for slot, marked_at in await self.store.auth_marks():
            state = self._slot(slot)
            if state.key_alerted:
                continue
            await self.store.alert(
                KIND_KEY,
                "Mail key refused",
                f"The mail server refused a key of the mail account {slot}. "
                "The mail screen of this account does not work. Make a new key with the runbook mail-api.md.",
                {"slot": slot, "container": "app", "at": marked_at},
            )
