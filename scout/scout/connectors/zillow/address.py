"""Address keys for the match of a Zillow row to a listing (work package Z-01).

The match rule of the owner: the same street address and ZIP code, or a point less than 40 m away.
Zillow and Redfin write the same address in different forms, for example "1234 East 5600 South #5"
and "1234 E 5600 S Unit 5". This module makes one comparable form.

Rules:
1. Upper case. Punctuation becomes a space.
2. The unit part is split from the street: "#5", "APT 5", "UNIT 5", "STE 5", "LOT 5", "BLDG 5" and others.
3. Directional words become letters (NORTH -> N). Street type words become the USPS short form (STREET -> ST).
4. The unit loses leading zeros and each character that is not a letter or a digit ("Unit 04" -> "4").

This module is pure. It has no database access and no network access.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DIRECTIONS = {
    "NORTH": "N",
    "SOUTH": "S",
    "EAST": "E",
    "WEST": "W",
    "NORTHEAST": "NE",
    "NORTHWEST": "NW",
    "SOUTHEAST": "SE",
    "SOUTHWEST": "SW",
    "SO": "S",
}

STREET_TYPES = {
    "STREET": "ST",
    "AVENUE": "AVE",
    "AV": "AVE",
    "DRIVE": "DR",
    "ROAD": "RD",
    "LANE": "LN",
    "COURT": "CT",
    "CIRCLE": "CIR",
    "PLACE": "PL",
    "BOULEVARD": "BLVD",
    "PARKWAY": "PKWY",
    "TERRACE": "TER",
    "TRAIL": "TRL",
    "HIGHWAY": "HWY",
    "COVE": "CV",
    "POINT": "PT",
    "SQUARE": "SQ",
    "LOOP": "LOOP",
    "WAY": "WAY",
    "ROW": "ROW",
    "RUN": "RUN",
    "PASS": "PASS",
    "CROSSING": "XING",
    "HOLLOW": "HOLW",
    "RIDGE": "RDG",
    "VIEW": "VW",
}

# Words that start a unit part. "#" also starts a unit part.
UNIT_WORDS = (
    "APT",
    "APARTMENT",
    "UNIT",
    "STE",
    "SUITE",
    "LOT",
    "BLDG",
    "BUILDING",
    "SPC",
    "SPACE",
    "TRLR",
    "RM",
    "ROOM",
    "FL",
    "FLOOR",
    "NO",
)

_UNIT_RE = re.compile(r"(?:\s#\s*|\s(?:" + "|".join(UNIT_WORDS) + r")\b\.?\s*#?\s*)([A-Z0-9][A-Z0-9-]*)\s*$")
_LEAD_HASH_RE = re.compile(r"^#\s*([A-Z0-9][A-Z0-9-]*)\s*$")
_SHORT_DIRECTIONS = frozenset({"N", "S", "E", "W", "NE", "NW", "SE", "SW"})
_NUMBER_RE = re.compile(r"^([0-9]+[A-Z]?)\b")


@dataclass(frozen=True)
class AddressKey:
    """The comparable form of one address."""

    street: str
    unit: str | None
    house_number: str | None
    postal_code: str | None

    @property
    def key(self) -> str:
        """Return "street|unit|zip" in lower case. Empty parts stay empty."""
        return f"{self.street.lower()}|{(self.unit or '').lower()}|{self.postal_code or ''}"

    @property
    def street_no_type(self) -> str:
        """Return the street with no final directional and no final street type word.

        "1234 E MAIN ST" and "1234 E MAIN ST S" both give "1234 E MAIN".
        """
        words = self.street.split()
        if len(words) > 3 and words[-1] in _SHORT_DIRECTIONS and words[-2] in STREET_TYPES.values():
            words = words[:-1]
        if len(words) > 2 and words[-1] in STREET_TYPES.values():
            words = words[:-1]
        return " ".join(words)


def normalize_unit(text: str | None) -> str | None:
    """Return the unit in a comparable form, or None. "Unit 04" gives "4". "APT. 4-B" gives "4B"."""
    if not text:
        return None
    tokens = re.findall(r"[A-Z0-9]+", text.upper().replace("#", " "))
    joined = "".join(t for t in tokens if t not in UNIT_WORDS)
    if not joined:
        return None
    return joined.lstrip("0") or "0"


def normalize_zip(text: str | None) -> str | None:
    """Return the 5-digit ZIP code, or None."""
    if not text:
        return None
    match = re.match(r"^\s*([0-9]{5})", str(text))
    return match.group(1) if match else None


def _clean(text: str) -> str:
    text = text.upper().replace(".", " ").replace(",", " ")
    text = re.sub(r"[^A-Z0-9# -]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def split_unit(street_line: str) -> tuple[str, str | None]:
    """Split a street line into the street part and the unit part. The unit part is not normalized."""
    text = " " + _clean(street_line)
    match = _UNIT_RE.search(text)
    if match is None:
        return text.strip(), None
    street = text[: match.start()].strip()
    if not street:
        return text.strip(), None
    return street, match.group(1)


def normalize_street(street: str) -> str:
    """Return the street part with short directional and street type words."""
    words = []
    for word in _clean(street).replace("#", " ").replace("-", " ").split():
        word = DIRECTIONS.get(word, word)
        word = STREET_TYPES.get(word, word)
        words.append(word)
    return " ".join(words)


def address_key(
    street_line: str | None, unit: str | None = None, postal_code: str | None = None
) -> AddressKey:
    """Return the comparable form of an address. A unit argument wins over a unit in the street line."""
    street_part, unit_part = split_unit(street_line or "")
    lead = _LEAD_HASH_RE.match(_clean(unit or "")) if unit else None
    final_unit = normalize_unit(lead.group(1) if lead else unit) or normalize_unit(unit_part)
    street = normalize_street(street_part)
    number = _NUMBER_RE.match(street)
    return AddressKey(
        street=street,
        unit=final_unit,
        house_number=number.group(1) if number else None,
        postal_code=normalize_zip(postal_code),
    )


# The address_key formula of the Redfin connector (L5, scout.connectors.realtyapi_redfin.address_key) and of
# the legacy import. A Zillow-only listing stores this form. The Redfin merge (L6) can then find the same
# home with the same key, when Redfin lists it later. On the first-pull data, this formula gives the same
# key for 3,214 of 4,326 matched pairs. The match form of AddressKey.key gives it for 3,000 pairs.
_LISTING_UNIT_SUFFIX_RE = re.compile(r"(^|\s)(#|apt\.?|unit|ste\.?|suite)\s*([a-z0-9-]+)$", re.I)


def listing_unit_and_key(street_line: str, postal_code: str | None) -> tuple[str | None, str]:
    """Return the unit and the address_key of core.listing in the form of the Redfin connector (L5).

    After the phase 1 merge, this function must give the same result as
    scout.connectors.realtyapi_redfin.split_unit() and address_key(). A unit test holds examples.
    """
    street = street_line.strip()
    match = _LISTING_UNIT_SUFFIX_RE.search(street)
    unit = match.group(3).upper() if match else None
    base = street[: match.start()].strip() if match else street
    base = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", base.lower())).strip()
    return unit, f"{base}|{(unit or '').lower()}|{normalize_zip(postal_code) or ''}"


def same_address(a: AddressKey, b: AddressKey) -> bool:
    """Return True for the same street, the same unit and the same ZIP code.

    The match also accepts a street with no final street type word on one side ("MAIN" and "MAIN ST").
    """
    if not a.street or not b.street or a.postal_code is None or a.postal_code != b.postal_code:
        return False
    if a.unit != b.unit:
        return False
    return a.street == b.street or a.street_no_type == b.street_no_type


def units_compatible(a: AddressKey, b: AddressKey) -> bool:
    """Return True if both have no unit or both have the same unit."""
    return a.unit == b.unit


def units_maybe_same(a: AddressKey, b: AddressKey) -> bool:
    """Return True if the units are the same or one side has no unit.

    Zillow often gives no unit for a townhouse that Redfin gives with a unit.
    """
    return a.unit is None or b.unit is None or a.unit == b.unit
