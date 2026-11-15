#!/usr/bin/env python3
"""Make the address list of the Email Worker from the Stalwart directory (PLAN.md row M2).

The Worker accepts mail only for the addresses in its secret VALID_ADDRESSES. This script makes that
value. It also compares the Worker list (addresses.txt) with the Stalwart directory.

Usage:
  sync-addresses.py check --env MAIL_ENV --directory FILE [--list FILE]
  sync-addresses.py build --env MAIL_ENV --directory FILE [--list FILE]

  --env        mail.env. The script reads only MAIL_DOMAIN, MAIL_OWNER_NAME and MAIL_WIFE_NAME.
  --directory  NDJSON with the Domain and Account objects of Stalwart. Use "-" for stdin.
               Use the output of "apply-config.sh --render" or of "stalwart-cli snapshot Domain Account".
  --list       The Worker list in template form. Default: addresses.txt next to this script.

check  Exit 0 if the two lists are equal. Exit 1 and print each difference if they are not equal.
build  Do the check. If it passes, print the JSON array for "wrangler secret put VALID_ADDRESSES".

Exit codes: 0 = equal, 1 = the lists are different, 2 = an input is not valid.
The script uses only the Python standard library. It opens no network connection.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_LIST = HERE / "addresses.txt"

NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9._-]{0,62}[a-z0-9])?$")
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
ADDRESS_RE = re.compile(r"^[a-z0-9!#$&'*/=?^_`{|}~.-]+@[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
ENV_KEYS = ("MAIL_DOMAIN", "MAIL_OWNER_NAME", "MAIL_WIFE_NAME")


class InputError(Exception):
    """An input file is missing or not valid."""


def read_env(path: Path) -> dict[str, str]:
    """Read MAIL_DOMAIN, MAIL_OWNER_NAME and MAIL_WIFE_NAME from mail.env. Do not run the file as code."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as err:
        raise InputError(f"Cannot read the env file {path}: {err.strerror}.") from err
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = re.match(r"^([A-Z][A-Z0-9_]*)=(.*)$", line.strip())
        if match and match.group(1) in ENV_KEYS:
            # The last line wins, as in apply-config.sh.
            values[match.group(1)] = match.group(2).strip().strip('"')
    domain = values.get("MAIL_DOMAIN", "")
    if not DOMAIN_RE.match(domain):
        raise InputError("MAIL_DOMAIN in the env file must be a lower-case domain name.")
    for key in ("MAIL_OWNER_NAME", "MAIL_WIFE_NAME"):
        if not NAME_RE.match(values.get(key, "")):
            raise InputError(f"{key} in the env file must be a lower-case local part.")
    return {"domain": domain, "owner": values["MAIL_OWNER_NAME"], "wife": values["MAIL_WIFE_NAME"]}


def check_address(address: str, source: str) -> str:
    """Return the address in lower case. Refuse an address that the Worker cannot match."""
    value = address.strip().lower()
    if "+" in value:
        raise InputError(f"{source}: the address {value} has '+'. The Worker removes the text after '+'.")
    if not ADDRESS_RE.match(value):
        raise InputError(f"{source}: the value {value!r} is not a valid address.")
    return value


def worker_list(path: Path, names: dict[str, str]) -> set[str]:
    """Read the template list and put in the names. Return the set of addresses."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as err:
        raise InputError(f"Cannot read the Worker list {path}: {err.strerror}.") from err
    result: set[str] = set()
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        for key, value in names.items():
            line = line.replace("{" + key + "}", value)
        if "{" in line or "}" in line:
            raise InputError(f"{path.name} line {number}: the placeholder in {raw.strip()!r} is not known.")
        address = check_address(line, f"{path.name} line {number}")
        if address in result:
            raise InputError(f"{path.name} line {number}: the address {address} is in the list two times.")
        result.add(address)
    if not result:
        raise InputError(f"The Worker list {path} has no address.")
    return result


def _enabled(item: dict) -> bool:
    return item.get("enable", True) is not False


def _domain_of(ref: object, domains: dict[str, dict], source: str) -> dict:
    key = ref[1:] if isinstance(ref, str) and ref.startswith("#") else ref
    if not isinstance(key, str) or key not in domains:
        raise InputError(f"{source}: the domain id {ref!r} is not in the directory.")
    return domains[key]


def _items(value: object) -> Iterable[dict]:
    if isinstance(value, dict):
        value = list(value.values())
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise InputError("The directory has an object value that is not a map of objects.")
    return value


def directory_addresses(lines: Iterable[str]) -> set[str]:
    """Return each address that the Stalwart directory accepts: accounts and enabled aliases."""
    domains: dict[str, dict] = {}
    accounts: list[dict] = []
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as err:
            raise InputError(f"Directory line {number} is not valid JSON: {err.msg}.") from err
        kind = obj.get("object") if isinstance(obj, dict) else None
        if kind == "Domain":
            value = obj.get("value")
            if not isinstance(value, dict):
                raise InputError(f"Directory line {number}: the Domain value is not a map.")
            domains.update({k: v for k, v in value.items() if isinstance(v, dict)})
        elif kind == "Account":
            accounts.extend(_items(obj.get("value")))
    if not domains:
        raise InputError("The directory has no Domain object.")
    if not accounts:
        raise InputError("The directory has no Account object.")

    for domain in domains.values():
        if domain.get("catchAllAddress") not in (None, ""):
            raise InputError(
                f"The domain {domain.get('name')} has a catch-all address. The Worker list cannot show it."
            )

    result: set[str] = set()

    def add(name: object, domain: dict, source: str) -> None:
        if not isinstance(name, str) or not name.strip():
            raise InputError(f"{source}: an account or alias has no name.")
        if not _enabled(domain):
            return
        address = name if "@" in name else f"{name}@{domain.get('name', '')}"
        result.add(check_address(address, source))

    for account in accounts:
        source = f"account {account.get('name')!r}"
        if not _enabled(account):
            continue
        domain = _domain_of(account.get("domainId"), domains, source)
        add(account.get("name"), domain, source)
        aliases = account.get("aliases") or {}
        for alias in _items(aliases):
            if not _enabled(alias):
                continue
            alias_domain = _domain_of(alias.get("domainId", account.get("domainId")), domains, source)
            add(alias.get("name"), alias_domain, f"{source}, alias {alias.get('name')!r}")
    return result


def compare(worker: set[str], directory: set[str]) -> list[str]:
    """Return one message for each difference. An empty list means equal."""
    problems = [
        f"The address {a} is in the Stalwart directory but not in the Worker list. "
        "The Worker rejects mail to it."
        for a in sorted(directory - worker)
    ]
    problems += [
        f"The address {a} is in the Worker list but not in the Stalwart directory. "
        "The Worker accepts mail that Stalwart then refuses."
        for a in sorted(worker - directory)
    ]
    return problems


def read_directory(arg: str) -> list[str]:
    if arg == "-":
        return sys.stdin.read().splitlines()
    try:
        return Path(arg).read_text(encoding="utf-8").splitlines()
    except OSError as err:
        raise InputError(f"Cannot read the directory file {arg}: {err.strerror}.") from err


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Make and check the address list of the Email Worker.")
    parser.add_argument("command", choices=["check", "build"])
    parser.add_argument("--env", required=True, type=Path, help="mail.env")
    parser.add_argument("--directory", required=True, help="Stalwart directory NDJSON, or - for stdin")
    parser.add_argument("--list", default=DEFAULT_LIST, type=Path, help="Worker list template")
    args = parser.parse_args(argv)
    try:
        names = read_env(args.env)
        worker = worker_list(args.list, names)
        directory = directory_addresses(read_directory(args.directory))
    except InputError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 2
    problems = compare(worker, directory)
    for problem in problems:
        print(f"DIFFERENCE: {problem}", file=sys.stderr)
    if problems:
        print(f"ERROR: the lists have {len(problems)} differences. Make them equal.", file=sys.stderr)
        return 1
    print(f"OK: the Worker list and Stalwart have the same {len(worker)} addresses.", file=sys.stderr)
    if args.command == "build":
        print(json.dumps(sorted(worker), separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
