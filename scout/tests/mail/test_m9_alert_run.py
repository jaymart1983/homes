"""Alert parser run tests (work package M9, design subsystem-mail.md section 13, row M9).

The tests run the real run_alert_mail() as the role scout_worker on the test database. The mail server
is the in-memory transport of tests/mail/alert_fakes.py. The messages are synthetic
(tests/mail/alert_samples.py). Each acceptance check of the M9 row that has no web part has one test
with its text.
"""

from __future__ import annotations

import asyncio
import socket
from dataclasses import replace
from typing import Any

import psycopg
import pytest

from scout.connectors import alert_mail
from scout.connectors.alert_mail import AlertRunResult, run_alert_mail
from scout.mail.jmap import JmapClient
from tests.jobs.fakes import worker_pool
from tests.mail import alert_samples as s
from tests.mail.alert_fakes import ACCOUNT, EDGE_QUARANTINE, FakeAlertsJmap

PORTALS = ("redfin", "zillow", "realtor")
TABLE_COUNTS = (
    "SELECT (SELECT count(*) FROM core.mail_alert_item), (SELECT count(*) FROM core.mail_link),"
    " (SELECT count(*) FROM core.listing_event WHERE kind = 'alert')"
)


class Env:
    def __init__(self, db: dict[str, str]) -> None:
        self.db = db
        self.jmap = FakeAlertsJmap()
        with psycopg.connect(db["dsn"], autocommit=True) as conn:
            conn.execute("DELETE FROM core.mail_alert_item")
            conn.execute("DELETE FROM core.mail_link")
            conn.execute("DELETE FROM core.listing WHERE created_by = 'm9-test'")
            conn.execute(
                "UPDATE ops.mail_alert_state SET email_state = NULL, last_run_at = NULL, last_ok_at = NULL,"
                " last_error = NULL"
            )

    def sql(self, query: str, *args: Any) -> list[tuple]:
        with psycopg.connect(self.db["dsn"], autocommit=True) as conn:
            return conn.execute(query, args).fetchall()  # type: ignore[arg-type]

    def counts(self) -> tuple:
        return self.sql(TABLE_COUNTS)[0]

    def listing(
        self, street: str, zip_: str, *, unit: str | None = None, ext: tuple[str, str] | None = None
    ) -> int:
        (row,) = self.sql(
            """
            INSERT INTO core.listing (address_line, unit, city, state, postal_code, address_key, geom, status,
                                      list_price, source_id, created_by, updated_by)
            VALUES (%s, %s, 'Test City', 'UT', %s, %s, ST_GeogFromText('POINT(-111.8 40.7)'), 'active',
                    500000, (SELECT id FROM core.source WHERE slug = 'w01-test'), 'm9-test', 'm9-test')
            RETURNING id
            """,
            street,
            unit,
            zip_,
            f"{street.lower()}|{(unit or '').lower()}|{zip_}",
        )
        if ext:
            self.sql(
                "INSERT INTO core.listing_external_id (scheme, external_id, listing_id) VALUES (%s, %s, %s)"
                " RETURNING listing_id",
                ext[0],
                ext[1],
                row[0],
            )
        return row[0]

    def add(self, sample: s.Sample, **kw: Any) -> str:
        return self.jmap.add(sample.html, sender=sample.sender, subject=sample.subject, **kw)

    def run(self, **kw: Any) -> AlertRunResult:
        async def go() -> AlertRunResult:
            async with worker_pool(self.db["worker"]) as pool:
                return await run_alert_mail(pool, JmapClient(self.jmap), ACCOUNT, **kw)

        return asyncio.run(go())


@pytest.fixture
def env(db: dict[str, str]) -> Env:
    return Env(db)


# Acceptance checks of the M9 row --------------------------------------------------------------------


def test_on_20_alerts_for_each_portal_95_percent_or_more_of_the_listings_give_an_address_and_a_price(
    env: Env,
) -> None:
    homes = 0
    for portal in PORTALS:
        for sample in s.corpus(portal):
            env.add(sample)
            homes += len(sample.homes)
    result = env.run()
    assert result.error is None
    assert (result.messages, result.items, result.parse_failed) == (60, homes, 0)
    rows = env.sql(
        "SELECT portal, count(*), count(*) FILTER (WHERE address_text IS NOT NULL AND price IS NOT NULL)"
        " FROM core.mail_alert_item GROUP BY portal"
    )
    assert {r[0] for r in rows} == set(PORTALS)
    for _, total, complete in rows:
        assert complete / total >= 0.95
    assert env.sql("SELECT count(*) FROM core.mail_alert_item WHERE parse_status <> 'parsed'") == [(0,)]


def test_the_worker_traffic_during_the_run_has_zero_requests_to_a_portal_or_a_tracking_host(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run calls only JMAP read methods. No name of a portal or a tracking host is resolved."""
    for portal in PORTALS:
        for sample in s.corpus(portal, 5):
            env.add(sample)
    looked_up: list[str] = []
    real = socket.getaddrinfo

    def record(host: Any, *args: Any, **kw: Any) -> Any:
        looked_up.append(str(host))
        return real(host, *args, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", record)
    result = env.run()
    assert result.messages == 15
    assert set(env.jmap.calls) <= {"Mailbox/get", "Email/get", "Email/query", "Email/changes"}
    assert set(env.jmap.keys) == {ACCOUNT.key}
    assert all(host in ("127.0.0.1", "localhost", "::1") for host in looked_up), looked_up
    # No stored value holds a link address of a message.
    rows = env.sql("SELECT row_to_json(i)::text FROM core.mail_alert_item i")
    assert not any("http" in r[0] or "portal.invalid" in r[0] for r in rows)


def test_an_unknown_layout_gives_one_parse_failed_row_and_the_message_stays(env: Env) -> None:
    eid = env.jmap.add(s.UNKNOWN_LAYOUT_HTML, sender="listings@redfin.com", subject="Your market report")
    result = env.run()
    assert (result.messages, result.items, result.parse_failed) == (1, 0, 1)
    assert env.sql(
        "SELECT email_id, item_index, parse_status, fail_reason, portal, match_status, address_text"
        " FROM core.mail_alert_item"
    ) == [(eid, 0, "parse_failed", "no_listing_found", "redfin", "none", None)]
    assert eid in env.jmap.emails and env.jmap.emails[eid]["mailboxIds"] == {"mbin": True}
    assert env.counts() == (1, 0, 0)


def test_two_runs_on_the_same_mailbox_add_zero_rows_the_second_time(env: Env) -> None:
    home = s.home(3, "redfin")
    env.listing("1111 E Example St", home.zip, ext=("redfin", home.ext))
    for n in range(8):
        env.add(s.sample("redfin", n))
    env.jmap.add(s.UNKNOWN_LAYOUT_HTML, sender="alerts@mail.zillow.com")
    first = env.run()
    before = env.counts()
    assert first.full_scan and first.state_saved and before[0] > 8
    second = env.run()
    assert env.counts() == before
    assert (second.messages, second.items, second.full_scan) == (0, 0, False)
    assert "Email/changes" in env.jmap.calls
    # A lost state gives a full scan. It also adds zero rows.
    env.sql("UPDATE ops.mail_alert_state SET email_state = NULL RETURNING id")
    third = env.run()
    assert third.full_scan and env.counts() == before
    # A state that the server cannot use gives a full scan too.
    env.jmap.forget_changes()
    env.sql("UPDATE ops.mail_alert_state SET email_state = '1' RETURNING id")
    fourth = env.run()
    assert fourth.full_scan and fourth.state_saved and env.counts() == before


def test_a_forged_alert_in_quarantine_gives_zero_listing_event_rows_and_zero_alert_item_rows(
    env: Env,
) -> None:
    sample = s.sample("redfin", 2)
    for home in sample.homes:
        env.listing(home.street, home.zip, ext=("redfin", home.ext))
    env.add(sample, box="mbq", edge=EDGE_QUARANTINE)
    env.add(sample, box="mbj", edge=EDGE_QUARANTINE)
    first = env.run()
    assert env.counts() == (0, 0, 0)
    assert (first.messages, first.skipped) == (0, 0)  # The full scan lists only the Inbox.
    # The change list names each new message of the account. The run still skips the Quarantine folder.
    env.add(sample, box="mbq", edge=EDGE_QUARANTINE)
    second = env.run()
    assert not second.full_scan and second.skipped == 1
    assert env.counts() == (0, 0, 0)
    # The body of a Quarantine message is never read.
    assert env.jmap.calls.count("Email/get") <= 3


def test_a_message_in_the_inbox_without_the_allowed_verdict_gives_zero_rows(env: Env) -> None:
    sample = s.sample("zillow", 1)
    env.add(sample, edge=EDGE_QUARANTINE)  # A person moved it from Quarantine to the Inbox.
    env.add(sample, edge=None)  # No verdict header.
    eid = env.jmap.add(sample.html, sender=sample.sender)
    env.jmap.emails[eid]["header:X-Scout-Edge:asText:all"] = [
        EDGE_QUARANTINE,
        "alert=allowed",
    ]  # Two headers.
    result = env.run()
    assert (result.messages, result.skipped) == (0, 3)
    assert env.counts() == (0, 0, 0)


# Match rules ---------------------------------------------------------------------------------------


def test_a_property_id_match_writes_an_alert_event_and_an_auto_link_and_does_not_change_the_listing(
    env: Env,
) -> None:
    sample = s.sample("redfin", 0)
    home = sample.homes[0]
    listing = env.listing("999 Other Name Rd", "84000", ext=("redfin", home.ext))
    before = env.sql("SELECT md5(l::text) FROM core.listing l WHERE id = %s", listing)
    eid = env.add(sample)
    result = env.run()
    assert (result.items, result.matched) == (1, 1)
    assert env.sql("SELECT md5(l::text) FROM core.listing l WHERE id = %s", listing) == before
    (item,) = env.sql(
        "SELECT match_status, match_method, listing_id, listing_event_id IS NOT NULL, event_type"
        " FROM core.mail_alert_item"
    )
    assert item == ("matched", "external_id", listing, True, "new_listing")
    (event,) = env.sql(
        "SELECT e.listing_id, e.kind, e.price, e.at, s.slug, e.detail FROM core.listing_event e"
        " JOIN core.source s ON s.id = e.source_id WHERE e.kind = 'alert'"
    )
    # The price column is empty, so the market statistics do not read a price from mail.
    assert event[:3] == (listing, "alert", None)
    assert event[5]["price"] == home.price
    assert event[3].isoformat().startswith(env.jmap.emails[eid]["receivedAt"][:19])
    assert event[4] == "alert-mail"
    assert event[5]["portal"] == "redfin" and event[5]["event_type"] == "new_listing"
    assert set(event[5]) == {"portal", "event_type", "alert_item_id", "price"}
    assert env.sql(
        "SELECT scope, user_id, thread_id, entity_type, entity_id, kind, created_by, subject"
        " FROM core.mail_link"
    ) == [
        (
            "alerts",
            None,
            env.jmap.emails[eid]["threadId"],
            "listing",
            listing,
            "auto",
            "connector:alert-mail",
            sample.subject,
        )
    ]


def test_an_address_match_finds_the_listing_when_the_forms_differ(env: Env) -> None:
    listing = env.listing("1234 East 5600 South", "84121", unit="5")
    other = env.listing("1234 East 5600 South", "84121", unit="6")
    html = "<div>$410,000</div><div>2 bd 2 ba</div><div>1234 E 5600 S #5, Cottonwood Heights, UT 84121</div>"
    env.jmap.add(html, sender="alerts@mail.zillow.com", subject="Price cut")
    result = env.run()
    assert result.matched == 1
    assert env.sql("SELECT match_status, match_method, listing_id, event_type FROM core.mail_alert_item") == [
        ("matched", "address", listing, "price_change")
    ]
    assert env.sql("SELECT listing_id FROM core.listing_event WHERE kind = 'alert'") == [(listing,)]
    assert other != listing


def test_an_address_with_two_listings_is_ambiguous_and_writes_no_event(env: Env) -> None:
    env.listing("77 W Maple Ave", "84043")
    env.listing("77 West Maple Avenue", "84043")
    env.jmap.add("<div>$410,000</div><div>77 W Maple Ave, Lehi, UT 84043</div>", sender="x@zillow.com")
    env.jmap.add("<div>$300,000</div><div>5 Nowhere Ln, Lehi, UT 84043</div>", sender="x@zillow.com")
    result = env.run()
    assert (result.items, result.matched) == (2, 0)
    assert sorted(env.sql("SELECT match_status, listing_id FROM core.mail_alert_item")) == [
        ("ambiguous", None),
        ("unmatched", None),
    ]
    assert env.counts() == (2, 0, 0)


def test_the_house_number_filter_has_a_boundary(env: Env) -> None:
    """The listings 12, 120 and 1234 are on the same street with the same ZIP code."""
    twelve = env.listing("12 W Maple Ave", "84043")
    env.listing("120 W Maple Ave", "84043")
    env.listing("1234 W Maple Ave", "84043")
    spaced = env.listing("  45 w maple avenue", "84043")
    env.listing("450 W Maple Ave", "84043")
    for number in (12, 45, 123):
        env.jmap.add(
            f"<div>$410,000</div><div>{number} W Maple Ave, Lehi, UT 84043</div>", sender="x@zillow.com"
        )
    result = env.run()
    assert (result.items, result.matched) == (3, 2)
    assert env.sql(
        "SELECT address_text, match_status, listing_id FROM core.mail_alert_item ORDER BY email_id"
    ) == [
        ("12 W Maple Ave, Lehi, UT 84043", "matched", twelve),
        ("45 W Maple Ave, Lehi, UT 84043", "matched", spaced),
        ("123 W Maple Ave, Lehi, UT 84043", "unmatched", None),
    ]
    # The filter itself selects only the rows with the house number 12.
    rows = env.sql(
        "SELECT address_line FROM core.listing WHERE created_by = 'm9-test' AND address_line ~* %s",
        r"^\s*12([^0-9]|$)",
    )
    assert rows == [("12 W Maple Ave",)]


def test_a_match_after_more_than_200_rows_with_the_same_number_prefix_is_found(env: Env) -> None:
    """The old query read only the first 200 rows that start with the digits of the house number."""
    env.sql(
        """
        INSERT INTO core.listing (address_line, city, state, postal_code, address_key, geom, status,
                                  list_price, source_id, created_by, updated_by)
        SELECT '12 W Row' || n || ' St', 'Test City', 'UT', '84043', '12 w row' || n || ' st||84043',
               ST_GeogFromText('POINT(-111.8 40.7)'), 'active', 500000,
               (SELECT id FROM core.source WHERE slug = 'w01-test'), 'm9-test', 'm9-test'
          FROM generate_series(1, 230) n
        RETURNING id
        """
    )
    first = env.listing("12 W Maple Ave", "84043")
    env.jmap.add("<div>$410,000</div><div>12 W Maple Ave, Lehi, UT 84043</div>", sender="x@zillow.com")
    assert env.run().matched == 1
    assert env.sql("SELECT match_status, listing_id FROM core.mail_alert_item") == [("matched", first)]
    # A second listing with the address, also after row 200, makes the address ambiguous.
    env.listing("12 West Maple Avenue", "84043")
    env.jmap.add("<div>$410,000</div><div>12 W Maple Ave, Lehi, UT 84043</div>", sender="x@zillow.com")
    assert env.run().matched == 0
    assert env.sql("SELECT match_status FROM core.mail_alert_item ORDER BY id DESC LIMIT 1") == [
        ("ambiguous",)
    ]
    assert env.counts()[2] == 1


def test_an_unknown_property_id_falls_back_to_the_address(env: Env) -> None:
    sample = s.sample("zillow", 0)
    home = sample.homes[0]
    listing = env.listing(home.street, home.zip)  # No zillow id is stored for it.
    env.add(sample)
    env.run()
    assert env.sql("SELECT match_method, listing_id, external_id FROM core.mail_alert_item") == [
        ("address", listing, home.ext)
    ]


def test_two_alerts_for_one_listing_in_one_thread_give_two_events_and_one_link(env: Env) -> None:
    sample = s.sample("redfin", 0)
    listing = env.listing(sample.homes[0].street, sample.homes[0].zip)
    env.add(sample, thread_id="tsame")
    env.run()
    env.add(sample, thread_id="tsame")
    result = env.run()
    assert result.matched == 1 and not result.full_scan
    assert env.counts() == (2, 1, 2)
    assert env.sql("SELECT DISTINCT listing_id FROM core.listing_event WHERE kind = 'alert'") == [(listing,)]


# Other rules ---------------------------------------------------------------------------------------


def test_a_sender_with_no_parser_and_a_message_with_two_from_addresses_fail(env: Env) -> None:
    sample = s.sample("redfin", 1)
    env.jmap.add(sample.html, sender="news@portal.example")
    eid = env.jmap.add(sample.html, sender="listings@redfin.com")
    env.jmap.emails[eid]["from"].append({"name": "X", "email": "x@zillow.com"})
    env.run()
    assert sorted(env.sql("SELECT fail_reason, portal, sender_domain FROM core.mail_alert_item")) == [
        ("bad_sender", None, None),
        ("no_parser", None, "portal.example"),
    ]


def test_a_mail_server_error_stops_the_run_and_the_next_run_finishes_the_work(env: Env) -> None:
    for n in range(5):
        env.add(s.sample("realtor", n))
    env.run(chunk=2)
    done = env.counts()[0]
    for n in range(5, 9):
        env.add(s.sample("realtor", n))
    env.jmap.fail_on = "Email/changes"
    failed = env.run()
    assert failed.error and not failed.state_saved
    assert env.sql("SELECT last_error IS NOT NULL, last_ok_at IS NOT NULL FROM ops.mail_alert_state") == [
        (True, True)
    ]
    assert "API_" not in env.sql("SELECT last_error FROM ops.mail_alert_state")[0][0]
    env.jmap.fail_on = None
    again = env.run()
    assert again.error is None and again.messages == 4 and env.counts()[0] > done
    assert env.sql("SELECT last_error FROM ops.mail_alert_state") == [(None,)]


def test_a_message_with_a_non_ascii_zip_code_gives_one_parse_failed_row_and_the_next_is_parsed(
    env: Env,
) -> None:
    bad = env.jmap.add(
        "<div>$450,000</div><div>3 bd 2 ba</div><div>12 W Maple Ave, Salt Lake City, UT ٨٤١٠٦</div>",
        sender="x@zillow.com",
    )
    good = env.add(s.sample("zillow", 0))
    result = env.run()
    assert (result.error, result.message_errors, result.state_saved) == (None, 0, True)
    assert (result.messages, result.items, result.parse_failed) == (2, 1, 1)
    assert env.sql("SELECT email_id, parse_status, fail_reason FROM core.mail_alert_item ORDER BY id") == [
        (bad, "parse_failed", "no_listing_found"),
        (good, "parsed", None),
    ]


def test_an_error_for_one_message_gives_one_parse_failed_row_and_does_not_stop_the_run(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database refuses the second listing of the first message. No row of that message stays."""
    first = s.sample("redfin", 1)
    assert len(first.homes) == 2
    listing = env.listing(first.homes[0].street, first.homes[0].zip, ext=("redfin", first.homes[0].ext))
    bad = env.add(first)
    good = env.add(s.sample("redfin", 0))
    real = alert_mail.parse_email

    def poison(email: dict[str, Any]) -> Any:
        result, domain = real(email)
        if email["id"] == bad:
            items = (*result.items[:-1], replace(result.items[-1], postal_code="٨٤١٠٦"))
            result = replace(result, items=items)
        return result, domain

    monkeypatch.setattr(alert_mail, "parse_email", poison)
    result = env.run()
    assert result.error == "CheckViolation for one message"
    assert (result.message_errors, result.state_saved) == (1, True)
    assert (result.messages, result.items, result.matched, result.parse_failed) == (2, 1, 0, 1)
    assert env.sql(
        "SELECT email_id, item_index, parse_status, fail_reason, portal, parser, match_status, listing_id"
        " FROM core.mail_alert_item ORDER BY id"
    ) == [
        (bad, 0, "parse_failed", "error", "redfin", "redfin/1", "none", None),
        (good, 0, "parsed", None, "redfin", "redfin/1", "unmatched", None),
    ]
    # The event and the link of the first listing of the bad message rolled back.
    assert env.counts() == (2, 0, 0)
    assert listing
    assert env.sql(
        "SELECT last_error, last_ok_at IS NULL, email_state IS NOT NULL FROM ops.mail_alert_state"
    ) == [("CheckViolation for one message", True, True)]
    # The next run does not read the bad message again.
    monkeypatch.setattr(alert_mail, "parse_email", real)
    gets = env.jmap.calls.count("Email/get")
    second = env.run()
    assert (second.error, second.messages, second.message_errors) == (None, 0, 0)
    assert env.jmap.calls.count("Email/get") == gets
    assert env.sql("SELECT last_error, last_ok_at IS NOT NULL FROM ops.mail_alert_state") == [(None, True)]
    assert env.counts() == (2, 0, 0)


def test_an_error_in_the_parser_for_one_message_does_not_stop_the_run(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = env.add(s.sample("zillow", 0))
    good = env.add(s.sample("zillow", 1))
    real = alert_mail.parse_email

    def broken(email: dict[str, Any]) -> Any:
        if email["id"] == bad:
            raise ValueError("12 W Secret Text Ave")
        return real(email)

    monkeypatch.setattr(alert_mail, "parse_email", broken)
    result = env.run()
    assert (result.error, result.message_errors, result.state_saved) == (
        "ValueError for one message",
        1,
        True,
    )
    assert env.sql(
        "SELECT email_id, fail_reason, portal, sender_domain FROM core.mail_alert_item WHERE item_index = 0"
        " ORDER BY id"
    ) == [(bad, "error", None, None), (good, None, "zillow", "mail.zillow.com")]
    assert "Secret" not in env.sql("SELECT last_error FROM ops.mail_alert_state")[0][0]


def test_a_message_with_an_invalid_thread_id_does_not_stop_the_later_messages(env: Env) -> None:
    """No row can hold this message. The state stays, and each other message is parsed."""
    bad = env.add(s.sample("realtor", 0))
    env.jmap.emails[bad]["threadId"] = "not a valid id!"
    good = env.add(s.sample("realtor", 1))
    result = env.run()
    assert (result.error, result.message_errors, result.state_saved) == (
        "RuntimeError for one message",
        1,
        False,
    )
    assert result.messages == 1
    assert env.sql("SELECT DISTINCT email_id FROM core.mail_alert_item") == [(good,)]
    later = env.add(s.sample("realtor", 2))
    second = env.run()
    assert second.messages == 1 and second.message_errors == 1
    assert sorted(env.sql("SELECT DISTINCT email_id FROM core.mail_alert_item")) == sorted(
        [(good,), (later,)]
    )


def test_a_run_with_more_messages_than_the_limit_continues_in_the_next_run(env: Env) -> None:
    for n in range(7):
        env.add(s.sample("zillow", n))
    first = env.run(max_messages=3)
    assert first.messages == 3 and not first.state_saved
    second = env.run(max_messages=3)
    third = env.run(max_messages=3)
    assert (second.messages, third.messages, third.state_saved) == (3, 1, True)
    assert env.sql("SELECT count(DISTINCT email_id) FROM core.mail_alert_item") == [(7,)]


def test_two_runs_at_the_same_time_give_no_duplicate(env: Env) -> None:
    for n in range(10):
        env.add(s.sample("redfin", n))

    async def go() -> list[AlertRunResult]:
        async with worker_pool(env.db["worker"]) as pool:
            client = JmapClient(env.jmap)
            return list(
                await asyncio.gather(
                    run_alert_mail(pool, client, ACCOUNT), run_alert_mail(pool, client, ACCOUNT)
                )
            )

    results = asyncio.run(go())
    assert sum(r.messages for r in results) == 10
    assert sum(1 for r in results if r.locked_out) == 1


def test_the_explorer_and_query_data_roles_cannot_read_the_mail_links(env: Env) -> None:
    rows = env.sql(
        "SELECT r, has_table_privilege(r, 'core.mail_link', 'SELECT'),"
        " has_table_privilege(r, 'core.mail_alert_item', 'SELECT')"
        " FROM unnest(ARRAY['scout_explorer', 'scout_readonly']) r ORDER BY r"
    )
    assert rows == [("scout_explorer", False, True), ("scout_readonly", False, False)]
