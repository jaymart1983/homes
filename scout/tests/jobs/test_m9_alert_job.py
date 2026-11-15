"""Tests of the alert parser queue job (work package M9): the switch, the queue "mail" and the timer step."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from scout.jobs import mail_alerts
from scout.jobs.mail import MAIL_QUEUE, MailConfigError
from scout.jobs.mail_alerts import SWITCH, TASK, AlertJobDeps, load_deps, switch_on
from scout.jobs.runtime import WorkerRuntime
from scout.mail.jmap import JmapClient
from tests.jobs.test_m3_mail_job import full_env
from tests.jobs.test_runtime import run_worker, status_counts, wait_until
from tests.mail import alert_samples as s
from tests.mail.alert_fakes import ACCOUNT, FakeAlertsJmap


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    mail_alerts.set_deps(None)
    yield
    mail_alerts.set_deps(None)


def test_the_job_is_off_with_no_setting() -> None:
    assert switch_on({}) is False
    assert switch_on({SWITCH: ""}) is False
    assert switch_on({SWITCH: "off"}) is False
    assert load_deps({}) is None
    assert load_deps(full_env()) is None  # The mail ingest is on, but the switch is not set.


def test_a_bad_switch_value_is_refused() -> None:
    with pytest.raises(MailConfigError, match=SWITCH):
        switch_on({SWITCH: "maybe"})
    assert load_deps(full_env(**{SWITCH: "maybe"})) is None


def test_the_job_needs_the_mail_ingest_settings(caplog: pytest.LogCaptureFixture) -> None:
    assert load_deps({SWITCH: "on"}) is None
    assert "SCOUT_MAIL_INGEST is off" in caplog.text
    deps = load_deps(full_env(**{SWITCH: "on"}))
    assert isinstance(deps, AlertJobDeps)
    assert deps.account.slot == "alerts"
    assert deps.account.key not in repr(deps)


def test_the_env_template_lists_the_switch_with_no_value() -> None:
    text = (Path(__file__).resolve().parents[2] / "ops" / "env" / "worker.env.example").read_text("utf-8")
    assert f"\n{SWITCH}=\n" in text


def test_the_timer_step_queues_nothing_when_the_job_is_off(
    db: dict[str, str], superuser: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.jobs.queue import make_app

    monkeypatch.delenv(SWITCH, raising=False)

    async def go() -> bool:
        app = make_app(db["worker"])
        async with app.open_async():
            return await mail_alerts.timer_step(app)

    assert asyncio.run(go()) is False
    assert status_counts(superuser, TASK) == {}


def test_the_timer_step_queues_one_job_for_each_interval(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    from scout.jobs.queue import make_app

    mail_alerts.set_deps(AlertJobDeps(JmapClient(FakeAlertsJmap()), ACCOUNT))

    async def go() -> list[bool]:
        app = make_app(db["worker"])
        async with app.open_async():
            first = await mail_alerts.timer_step(app, interval_s=3600)
            second = await mail_alerts.timer_step(app, interval_s=3600)
            third = await mail_alerts.timer_step(app, interval_s=0)  # The queueing lock keeps one job.
            return [first, second, third]

    assert asyncio.run(go()) == [True, False, False]
    assert status_counts(superuser, TASK) == {"todo": 1}
    row = superuser.execute(
        "SELECT queue_name FROM jobs.procrastinate_jobs WHERE task_name = %s", (TASK,)
    ).fetchone()
    assert row == (MAIL_QUEUE,)


def test_the_worker_runs_the_alert_job_on_the_mail_queue(
    db: dict[str, str], superuser: psycopg.Connection
) -> None:
    from tests.jobs.test_m3_mail_job import _deps

    superuser.execute("DELETE FROM core.mail_alert_item")
    superuser.execute("UPDATE ops.mail_alert_state SET email_state = NULL")
    jmap = FakeAlertsJmap()
    sample = s.sample("redfin", 3)
    jmap.add(sample.html, sender=sample.sender, subject=sample.subject)
    mail_alerts.set_deps(AlertJobDeps(JmapClient(jmap), ACCOUNT))
    ingest, _, _ = _deps(0)

    async def body(rt: WorkerRuntime) -> None:
        await wait_until(lambda: status_counts(superuser, TASK).get("succeeded", 0) >= 1, timeout=30)

    asyncio.run(
        run_worker(
            db["worker"],
            body,
            mail_ingest=ingest,
            mail_interval_s=0.2,
            run_scheduler=False,
            run_alerts=False,
            run_key_state=False,
            run_push=False,
            run_photo_keep=False,
            connector_modules=(),  # This test needs no data connector.
        )
    )
    count = superuser.execute("SELECT count(*) FROM core.mail_alert_item").fetchone()
    assert count == (len(sample.homes),)
    superuser.execute("DELETE FROM core.mail_alert_item")
