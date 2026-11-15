"""Tests of the mail ingest queue job (work package M3): settings, the queue "mail" and the timer."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from scout.jobs.mail import (
    ENV_KEYS,
    MAIL_QUEUE,
    TASK,
    MailConfigError,
    MailIngestDeps,
    MailWatch,
    defer_mail_ingest,
    ingest_wanted,
    load_deps,
    load_mail_settings,
)
from scout.jobs.runtime import WorkerRuntime
from scout.mail.accounts import SLOTS
from scout.mail.r2 import R2Store
from tests.jobs.fakes import worker_pool
from tests.jobs.test_runtime import run_worker, status_counts, wait_until
from tests.mail.ingest_fakes import ACCOUNT_ID, BUCKET, FakeMailServer, FakeR2, make_key, make_message

KEY_VALUE = "API_testkeytestkeytestkey"


def full_env(**over: str) -> dict[str, str]:
    env = {
        "SCOUT_MAIL_INGEST": "on",
        "SCOUT_MAIL_R2_ACCOUNT_ID": ACCOUNT_ID,
        "SCOUT_MAIL_R2_ACCESS_KEY_ID": "testaccesskeyid0123",
        "SCOUT_MAIL_R2_SECRET_ACCESS_KEY": "test-secret-not-real",
    }
    for n, slot in enumerate(SLOTS):
        env[f"MAIL_JMAP_KEY_{slot.upper()}"] = KEY_VALUE + str(n)
        env[f"MAIL_JMAP_ACCOUNT_{slot.upper()}"] = f"acc{n}"
    env.update(over)
    return env


def test_job_is_off_with_no_setting() -> None:
    assert load_mail_settings({}) is None
    assert load_mail_settings({"SCOUT_MAIL_INGEST": ""}) is None
    assert load_mail_settings({"SCOUT_MAIL_INGEST": "off", "SCOUT_MAIL_R2_ACCOUNT_ID": "x"}) is None
    assert load_deps(FakeR2(), {}) is None


def test_settings_defaults_and_no_key_in_the_repr() -> None:
    settings = load_mail_settings(full_env())
    assert settings is not None
    assert (settings.bucket, settings.smtp_host, settings.smtp_port) == (BUCKET, "172.30.240.18", 25)
    assert settings.jmap_url == "http://172.30.240.18:8080/jmap/"
    assert settings.alerts_address == "alerts@scoutguide.net"
    assert settings.accounts["wife"].account_id == "acc1"
    assert KEY_VALUE not in repr(settings) and "test-secret" not in repr(settings)
    deps = load_deps(FakeR2(), full_env())
    assert isinstance(deps, MailIngestDeps) and isinstance(deps.store, R2Store)
    assert KEY_VALUE not in repr(deps) and "test-secret" not in repr(deps)


def test_missing_setting_names_the_variable_and_no_value() -> None:
    env = full_env()
    del env["MAIL_JMAP_KEY_WIFE"]
    del env["SCOUT_MAIL_R2_SECRET_ACCESS_KEY"]
    with pytest.raises(MailConfigError) as info:
        load_mail_settings(env)
    text = str(info.value)
    assert "MAIL_JMAP_KEY_WIFE" in text and "SCOUT_MAIL_R2_SECRET_ACCESS_KEY" in text
    assert KEY_VALUE not in text


@pytest.mark.parametrize(
    "over",
    [
        {"SCOUT_MAIL_INGEST": "maybe"},
        {"SCOUT_MAIL_SMTP_PORT": "abc"},
        {"MAIL_JMAP_ACCOUNT_OWNER": "bad id"},
    ],
)
def test_bad_setting_is_refused(over: dict[str, str]) -> None:
    with pytest.raises(MailConfigError):
        load_mail_settings(full_env(**over))


@pytest.mark.parametrize(
    "over",
    [
        {"SCOUT_MAIL_R2_ACCOUNT_ID": "not-hex"},
        {"SCOUT_MAIL_SMTP_HOST": "smtp.example.org"},
        {"SCOUT_MAIL_SMTP_HOST": "8.8.8.8"},
        {"SCOUT_MAIL_INGEST_JMAP_URL": "http://mail.example.org/jmap/"},
        {"SCOUT_MAIL_INGEST_JMAP_URL": "http://8.8.8.8:8080/jmap/"},
    ],
)
def test_bad_endpoint_turns_the_job_off_and_logs_no_value(
    over: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="scout.mail.job"):
        assert load_deps(FakeR2(), full_env(**over)) is None
    assert "The mail ingest job is off" in caplog.text
    assert KEY_VALUE not in caplog.text and "test-secret" not in caplog.text


def test_ingest_is_wanted_for_each_value_that_is_not_off() -> None:
    assert ingest_wanted({}) is False
    assert ingest_wanted({"SCOUT_MAIL_INGEST": " OFF "}) is False
    assert ingest_wanted({"SCOUT_MAIL_INGEST": "0"}) is False
    assert ingest_wanted({"SCOUT_MAIL_INGEST": "on"}) is True
    # A value that is not valid turns the job off. The owner wanted it on, so the watch step must alert.
    assert ingest_wanted({"SCOUT_MAIL_INGEST": "maybe"}) is True


def test_env_template_lists_each_key() -> None:
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "ops" / "env" / "worker.env.example").read_text("utf-8")
    keys = {line.split("=", 1)[0] for line in text.splitlines() if line and not line.startswith("#")}
    assert set(ENV_KEYS) <= keys
    for line in text.splitlines():
        if line.split("=", 1)[0] in ENV_KEYS:
            assert line.endswith("="), "The template must hold no value."


# Database tests -------------------------------------------------------------------------------------


def _deps(n: int) -> tuple[MailIngestDeps, FakeR2, FakeMailServer]:
    r2 = FakeR2()
    for i in range(n):
        r2.put(make_key(i), make_message(i), rcpt_to="owner@scoutguide.net")
    store = R2Store(
        r2,
        account_id=ACCOUNT_ID,
        bucket=BUCKET,
        access_key_id="testaccesskeyid0123",
        secret_access_key="test-secret-not-real",
    )
    mail = FakeMailServer()
    return MailIngestDeps(store, mail, mail), r2, mail


def _clean(conn: psycopg.Connection) -> None:
    conn.execute("DELETE FROM ops.mail_ingest")


def test_worker_runs_the_mail_job_on_its_own_queue_each_interval(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    _clean(superuser)
    deps, r2, mail = _deps(5)

    async def body(rt: WorkerRuntime) -> None:
        await wait_until(lambda: len(mail.messages) == 5)
        # A new object arrives. The next timer step delivers it.
        r2.put(make_key(99), make_message(99), rcpt_to="owner@scoutguide.net")
        await wait_until(lambda: len(mail.messages) == 6)
        await wait_until(lambda: status_counts(superuser, TASK).get("succeeded", 0) >= 2)

    asyncio.run(
        run_worker(
            db["worker"],
            body,
            mail_ingest=deps,
            mail_interval_s=0.3,
            run_scheduler=False,
            run_alerts=False,
            run_key_state=False,
            run_push=False,
            run_photo_keep=False,
        )
    )
    assert set(mail.copies().values()) == {1} and r2.objects == {}
    rows = superuser.execute(
        "SELECT DISTINCT queue_name FROM jobs.procrastinate_jobs WHERE task_name = %s", (TASK,)
    ).fetchall()
    assert rows == [(MAIL_QUEUE,)]
    assert status_counts(superuser, TASK).get("failed", 0) == 0


# The watch step (review finding: no alert exists when the ingest job does not run) ------------------

T0 = datetime(2026, 11, 14, 19, 0, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def _reset_watch(conn: psycopg.Connection, last_ok: datetime | None = None) -> None:
    conn.execute("DELETE FROM ops.notification WHERE kind LIKE 'mail.%'")
    conn.execute("UPDATE ops.mail_ingest_state SET last_list_ok_at = %s, list_fail_since = NULL", (last_ok,))


def _alerts(conn: psycopg.Connection) -> list[tuple[str, str]]:
    return conn.execute(
        "SELECT kind, title FROM ops.notification WHERE kind LIKE 'mail.%' ORDER BY id"
    ).fetchall()


def _watch(db: dict[str, str], watch: MailWatch) -> bool:
    async def go() -> bool:
        async with worker_pool(db["worker"]) as pool:
            return await watch(pool)

    return asyncio.run(go())


def test_watch_writes_an_alert_at_once_when_the_switch_is_on_and_the_settings_are_bad(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    _reset_watch(superuser)
    clock = Clock()
    watch = MailWatch(config_ok=False, now=clock)
    assert _watch(db, watch) is True
    assert _watch(db, watch) is True
    assert _alerts(superuser) == [("mail.ingest_stalled", "The mail ingest job does not run")]
    # One alert each day.
    clock.now += timedelta(days=1)
    _watch(db, watch)
    assert len(_alerts(superuser)) == 2


def test_watch_writes_an_alert_when_the_job_never_listed_r2_for_one_hour(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    _reset_watch(superuser)
    clock = Clock()
    watch = MailWatch(config_ok=True, now=clock)
    clock.now += timedelta(minutes=59)
    assert _watch(db, watch) is False
    assert _alerts(superuser) == []
    clock.now += timedelta(minutes=2)
    assert _watch(db, watch) is True
    assert _watch(db, watch) is True
    assert _alerts(superuser) == [
        ("mail.ingest_stalled", "The mail ingest job did not list R2 for more than 1 hour")
    ]


def test_watch_writes_an_alert_when_the_last_list_is_older_than_one_hour(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    # Example: each run stops at the advisory lock, or the mail queue does not run.
    clock = Clock()
    watch = MailWatch(config_ok=True, now=clock)
    clock.now += timedelta(hours=3)
    _reset_watch(superuser, clock.now - timedelta(minutes=30))
    assert _watch(db, watch) is False
    _reset_watch(superuser, clock.now - timedelta(minutes=61))
    assert _watch(db, watch) is True
    assert [kind for kind, _ in _alerts(superuser)] == ["mail.ingest_stalled"]


def test_watch_gives_a_new_worker_one_hour_before_the_first_alert(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    # The worker was off for one day. The start must not write an alert before the first run.
    _reset_watch(superuser, T0 - timedelta(days=1))
    assert _watch(db, MailWatch(config_ok=True, now=Clock())) is False
    assert _alerts(superuser) == []


def test_worker_with_the_switch_on_and_bad_settings_writes_the_alert_and_runs_its_other_parts(
    db: dict[str, str], superuser: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_watch(superuser)
    for name in ENV_KEYS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SCOUT_MAIL_INGEST", "on")

    async def body(rt: WorkerRuntime) -> None:
        await asyncio.sleep(0.2)

    asyncio.run(
        run_worker(
            db["worker"],
            body,
            run_scheduler=False,
            run_alerts=False,
            run_key_state=False,
            run_push=False,
            run_photo_keep=False,
            run_mail_listener=False,
        )
    )
    assert _alerts(superuser) == [("mail.ingest_stalled", "The mail ingest job does not run")]
    assert status_counts(superuser, TASK) == {}


def test_worker_with_no_mail_settings_starts_no_mail_job(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    async def body(rt: WorkerRuntime) -> None:
        await asyncio.sleep(1.0)

    asyncio.run(
        run_worker(
            db["worker"],
            body,
            mail_interval_s=0.2,
            run_scheduler=False,
            run_alerts=False,
            run_key_state=False,
            run_push=False,
            run_photo_keep=False,
        )
    )
    assert status_counts(superuser, TASK) == {}


def test_queueing_lock_keeps_one_waiting_job(db: dict[str, str], superuser: psycopg.Connection) -> None:
    from scout.jobs.queue import make_app

    async def go() -> tuple[int | None, int | None]:
        app = make_app(db["worker"])
        async with app.open_async():
            return await defer_mail_ingest(app), await defer_mail_ingest(app)

    first, second = asyncio.run(go())
    assert first is not None and second is None
    assert status_counts(superuser, TASK) == {"todo": 1}
