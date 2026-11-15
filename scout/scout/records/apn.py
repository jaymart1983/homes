"""APN normalizer (work package PC-2, subsystem-property-context.md section 5.3, rules 1 and 2).

Rule 1: change letters to uppercase. Keep letters and digits only. Remove spaces, dashes and dots.
Rule 2: the match key is (county_fips, apn_norm).

Examples:
    07-25-301-003-0000  ->  07253010030000   (Salt Lake County)
    r0044300030         ->  R0044300030      (Ada County keeps the letter prefix R or O)

The key keeps ASCII letters and digits only. The database check on core.parcel.apn_norm is ^[A-Z0-9]{1,32}$.
This module opens no network connection.
"""

from __future__ import annotations

from typing import NamedTuple

# Counties of the rebuild: Salt Lake County, Utah County (Lehi) and Ada County.
COUNTY_FIPS = frozenset({"49035", "49049", "16001"})
APN_MAX_LEN = 32


class ApnError(ValueError):
    """The value is not a usable parcel number, or the county is not known."""


class ParcelKey(NamedTuple):
    """Match key of a parcel: (county_fips, apn_norm)."""

    county_fips: str
    apn_norm: str


def normalize_apn(raw: object) -> str | None:
    """Return the normalized parcel number, or None when no letter or digit remains.

    The function accepts a str or an int. It raises ApnError for another type and for a result
    that is longer than 32 characters.
    """
    if raw is None:
        return None
    # bool is a subclass of int. A bool is not a parcel number.
    if isinstance(raw, bool) or not isinstance(raw, str | int):
        raise ApnError(f"A parcel number must be text or an integer, not {type(raw).__name__}.")
    text = str(raw)
    # Filter before the case change. "ß".upper() gives "SS", and the key must not get new letters.
    kept = "".join(c for c in text if c.isascii() and c.isalnum()).upper()
    if not kept:
        return None
    if len(kept) > APN_MAX_LEN:
        raise ApnError(f"The parcel number has {len(kept)} characters. The maximum is {APN_MAX_LEN}.")
    return kept


def check_county(county_fips: str) -> str:
    """Return the county FIPS code. Raise ApnError if the county is not a county of the rebuild."""
    if county_fips not in COUNTY_FIPS:
        raise ApnError(f"The county FIPS code {county_fips!r} is not 49035, 49049 or 16001.")
    return county_fips


def parcel_key(county_fips: str, raw: object) -> ParcelKey | None:
    """Return the match key of a parcel number, or None when the value has no letter or digit."""
    check_county(county_fips)
    apn = normalize_apn(raw)
    return None if apn is None else ParcelKey(county_fips, apn)
