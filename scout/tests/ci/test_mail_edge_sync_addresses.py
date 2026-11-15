"""Tests for the Email Worker address sync (PLAN.md row M2).

The script is scout/ops/cloudflare/mail-edge/sync-addresses.py.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest

SCOUT_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = SCOUT_ROOT / "ops/cloudflare/mail-edge/sync-addresses.py"
_spec = importlib.util.spec_from_file_location("sync_addresses", _SCRIPT)
assert _spec and _spec.loader
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

PLAN_TEMPLATE = SCOUT_ROOT / "ops/mail/stalwart/plan.ndjson.tmpl"
WORKER_LIST = SCOUT_ROOT / "ops/cloudflare/mail-edge/addresses.txt"
NAMES = {"domain": "scoutguide.net", "owner": "jason", "wife": "pat"}


def plan_lines() -> list[str]:
    """Return the Domain and Account lines of the M1 plan with test names."""
    out = []
    # Other plan lines have placeholders that are not JSON. Select the two object types first.
    for line in PLAN_TEMPLATE.read_text(encoding="utf-8").splitlines():
        if '"object":"Domain"' in line or '"object":"Account"' in line:
            line = line.replace("@@DOMAIN@@", NAMES["domain"])
            line = line.replace("@@OWNER@@", NAMES["owner"]).replace("@@WIFE@@", NAMES["wife"])
            out.append(line)
    return out


def add_sales(acc: dict) -> None:
    acc["aliases"]["9"] = {"name": "sales", "domainId": "#dom"}


def edit_owner(lines: list[str], change) -> list[str]:
    out = []
    for line in lines:
        obj = json.loads(line)
        if obj.get("object") == "Account":
            change(obj["value"]["acc-owner"])
            line = json.dumps(obj)
        out.append(line)
    return out


def write_env(tmp_path: Path, **values: str) -> Path:
    env = {"MAIL_DOMAIN": "scoutguide.net", "MAIL_OWNER_NAME": "jason", "MAIL_WIFE_NAME": "pat"}
    env.update(values)
    path = tmp_path / "mail.env"
    path.write_text("# test\nSTALWART_DB_PASSWORD=x\n" + "".join(f"{k}={v}\n" for k, v in env.items()))
    return path


def test_plan_template_equals_worker_list() -> None:
    worker = sync.worker_list(WORKER_LIST, NAMES)
    directory = sync.directory_addresses(plan_lines())
    assert sync.compare(worker, directory) == []
    assert "jason@scoutguide.net" in worker
    assert "dmarc@scoutguide.net" in worker


def test_alias_in_stalwart_but_not_in_worker_list_fails() -> None:
    lines = edit_owner(plan_lines(), add_sales)
    problems = sync.compare(sync.worker_list(WORKER_LIST, NAMES), sync.directory_addresses(lines))
    assert len(problems) == 1
    assert "sales@scoutguide.net is in the Stalwart directory but not in the Worker list" in problems[0]


def test_address_in_worker_list_but_not_in_stalwart_fails(tmp_path: Path) -> None:
    extra = tmp_path / "addresses.txt"
    extra.write_text(WORKER_LIST.read_text() + "old@{domain}\n")
    problems = sync.compare(sync.worker_list(extra, NAMES), sync.directory_addresses(plan_lines()))
    assert problems == [
        "The address old@scoutguide.net is in the Worker list but not in the Stalwart directory. "
        "The Worker accepts mail that Stalwart then refuses."
    ]


def test_disabled_alias_and_account_are_not_addresses() -> None:
    def disable(acc: dict) -> None:
        acc["aliases"]["0"]["enable"] = False

    directory = sync.directory_addresses(edit_owner(plan_lines(), disable))
    assert "postmaster@scoutguide.net" not in directory
    directory = sync.directory_addresses(edit_owner(plan_lines(), lambda acc: acc.update({"enable": False})))
    assert "jason@scoutguide.net" not in directory
    assert "dmarc@scoutguide.net" not in directory


def test_snapshot_form_with_real_domain_ids() -> None:
    lines = [
        json.dumps({"object": "Domain", "value": {"d1": {"name": "scoutguide.net"}}}),
        json.dumps(
            {
                "object": "Account",
                "value": {
                    "a1": {"name": "Jason", "domainId": "d1", "aliases": [{"name": "dmarc"}]},
                    "a2": {"name": "alerts", "domainId": "d1", "aliases": {}},
                },
            }
        ),
    ]
    assert sync.directory_addresses(lines) == {
        "jason@scoutguide.net",
        "dmarc@scoutguide.net",
        "alerts@scoutguide.net",
    }


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([], "no Domain object"),
        (['{"object":"Domain","value":{"d":{"name":"x.net"}}}'], "no Account object"),
        (["{bad json"], "not valid JSON"),
        (
            [
                '{"object":"Domain","value":{"d":{"name":"x.net","catchAllAddress":"all@x.net"}}}',
                '{"object":"Account","value":{"a":{"name":"a","domainId":"#d"}}}',
            ],
            "catch-all",
        ),
        (
            [
                '{"object":"Domain","value":{"d":{"name":"x.net"}}}',
                '{"object":"Account","value":{"a":{"name":"a","domainId":"#other"}}}',
            ],
            "domain id",
        ),
        (
            [
                '{"object":"Domain","value":{"d":{"name":"x.net"}}}',
                '{"object":"Account","value":{"a":{"name":"a+b","domainId":"#d"}}}',
            ],
            "has '+'",
        ),
    ],
)
def test_bad_directory_is_an_input_error(lines: list[str], message: str) -> None:
    with pytest.raises(sync.InputError, match=re.escape(message)):
        sync.directory_addresses(lines)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{nobody}@{domain}\n", "placeholder"),
        ("a@{domain}\na@{domain}\n", "two times"),
        ("# only a comment\n", "no address"),
        ("a+b@{domain}\n", "has '+'"),
    ],
)
def test_bad_worker_list_is_an_input_error(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "addresses.txt"
    path.write_text(text)
    with pytest.raises(sync.InputError, match=re.escape(message)):
        sync.worker_list(path, NAMES)


def test_env_needs_valid_names(tmp_path: Path) -> None:
    assert sync.read_env(write_env(tmp_path)) == NAMES
    with pytest.raises(sync.InputError, match="MAIL_WIFE_NAME"):
        sync.read_env(write_env(tmp_path, MAIL_WIFE_NAME=""))
    with pytest.raises(sync.InputError, match="MAIL_DOMAIN"):
        sync.read_env(write_env(tmp_path, MAIL_DOMAIN="Not A Domain"))


def test_main_build_prints_sorted_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    directory = tmp_path / "plan.ndjson"
    directory.write_text("\n".join(plan_lines()) + "\n")
    env = write_env(tmp_path)
    assert sync.main(["build", "--env", str(env), "--directory", str(directory)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == sorted(out)
    assert len(out) == 7
    assert sync.main(["check", "--env", str(env), "--directory", str(directory)]) == 0
    assert capsys.readouterr().out == ""


def test_main_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = write_env(tmp_path)
    lines = edit_owner(plan_lines(), add_sales)
    directory = tmp_path / "plan.ndjson"
    directory.write_text("\n".join(lines) + "\n")
    assert sync.main(["build", "--env", str(env), "--directory", str(directory)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "sales@scoutguide.net" in captured.err
    assert sync.main(["check", "--env", str(tmp_path / "missing.env"), "--directory", str(directory)]) == 2
