"""Synthetic portal alert messages for the M9 tests.

IMPORTANT: these layouts are invented. They are not copies of real portal mail. The owner has not saved
real alert messages yet (owner action 4.10). The layouts use the element order and the link forms that
the parsers of scout.connectors.alert_mail_parsers expect:
- "redfin": price first, then the numbers, then the address in one line. The link has /home/<id>.
- "zillow": price first, then the numbers, then the address in one line. The link has <id>_zpid.
- "realtor": street line, then city line, then price and numbers. The link has _M<5 digits>-<5 digits>.

Each message has a tracking image, redirect links, a hidden preheader and a footer with the postal
address of the portal company. No test opens a link.
"""

from __future__ import annotations

from dataclasses import dataclass
from email.message import EmailMessage
from urllib.parse import quote

SENDERS = {
    "redfin": "listings@redfin.com",
    "zillow": "alerts@mail.zillow.com",
    "realtor": "homes@notifications.realtor.com",
}
# The postal address of the portal company, as a portal writes it in the footer of its mail.
FOOTERS = {
    "redfin": "Redfin, 1099 Stewart St, Suite 600, Seattle, WA 98101",
    "zillow": "Zillow, Inc., 1301 Second Avenue, Floor 31, Seattle, WA 98101",
    "realtor": "Move, Inc., 30700 Russell Ranch Rd, Westlake Village, CA 91362",
}
# A company address that no parser knows.
UNKNOWN_FOOTER = "Portal Mail Inc., 500 Corporate Pkwy, Suite 100, Denver, CO 80202"
PIXEL = '<img src="https://track.portal.invalid/open.gif?m=1" width="1" height="1" alt="">'

STREETS = (
    "E Example St",
    "S 500 E",
    "W Maple Ave",
    "N Harvest Moon Dr",
    "E 5600 S",
    "S Juniper Ridge Ct",
    "W Canyon View Ln",
    "E Sego Lily Way",
)
CITIES = (
    ("Salt Lake City", "UT", "84105"),
    ("Sandy", "UT", "84093"),
    ("Lehi", "UT", "84043"),
    ("South Jordan", "UT", "84095"),
    ("Boise", "ID", "83716"),
    ("Cottonwood Heights", "UT", "84121"),
)
LABELS = ("New Listing", "Price Drop", "Open House", "Back on Market", "Sold", "New Listing")
EVENT_OF_LABEL = {
    "New Listing": "new_listing",
    "Price Drop": "price_change",
    "Open House": "open_house",
    "Back on Market": "status_change",
    "Sold": "sold",
}


@dataclass(frozen=True)
class Home:
    street: str
    city: str
    state: str
    zip: str
    price: int
    beds: int
    baths: float
    sqft: int
    ext: str
    unit: str | None = None

    @property
    def line(self) -> str:
        unit = f" #{self.unit}" if self.unit else ""
        return f"{self.street}{unit}, {self.city}, {self.state} {self.zip}"

    @property
    def slug(self) -> str:
        return f"{self.street}-{self.city}-{self.state}-{self.zip}".replace(" ", "-")


def home(n: int, portal: str = "redfin") -> Home:
    """Return synthetic home number n. The values depend only on n and the portal."""
    city, state, zip_ = CITIES[n % len(CITIES)]
    if portal == "redfin":
        ext = str(90000000 + n)
    elif portal == "zillow":
        ext = str(70000000 + n)
    else:
        ext = f"{10000 + n}-{20000 + n}"
    return Home(
        street=f"{1000 + 37 * n} {STREETS[n % len(STREETS)]}",
        city=city,
        state=state,
        zip=zip_,
        price=300000 + 12500 * (n % 60),
        beds=2 + n % 4,
        baths=1 + (n % 5) / 2,
        sqft=1100 + 150 * (n % 12),
        ext=ext,
        unit=str(1 + n % 9) if n % 7 == 3 else None,
    )


def _baths(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def _wrap(preheader: str, body: str, footer: str = "", footer_first: bool = False) -> str:
    """Return the full message. footer_first puts the company address before the Unsubscribe line."""
    address = f"<p>{footer}</p>" if footer else ""
    unsubscribe = (
        "<p>You get this message because you saved a search. "
        '<a href="https://click.portal.invalid/unsub?u=1">Unsubscribe</a></p>'
    )
    end = address + unsubscribe if footer_first else unsubscribe + address
    return (
        "<!doctype html><html><head><title>Alert</title><style>.x{color:red}</style></head><body>"
        f'<div style="display:none;max-height:0">{preheader}</div>'
        f"<table><tr><td>{body}</td></tr></table>"
        f"{PIXEL}{end}<p>Copyright 2026 Portal. All rights reserved.</p></body></html>"
    )


def _redirect(target: str) -> str:
    return "https://click.portal.invalid/r?u=" + quote(target, safe="")


def redfin_html(
    homes: list[Home], label: str = "New Listing", footer: str = FOOTERS["redfin"], footer_first: bool = False
) -> str:
    cards = []
    for h in homes:
        url = _redirect(f"https://www.redfin.com/{h.state}/{h.city.replace(' ', '-')}/{h.slug}/home/{h.ext}")
        cards.append(
            f'<table class="card"><tr><td><a href="{url}">'
            '<img src="https://ssl.cdn-redfin.com/photo/1/bigphoto/2/3_0.jpg" alt="Home photo"></a></td></tr>'
            f"<tr><td><span>{label}</span></td></tr>"
            f"<tr><td><b>${h.price:,}</b></td></tr>"
            f"<tr><td>{h.beds} Beds &middot; {_baths(h.baths)} Baths &middot; {h.sqft:,} Sq. Ft.</td></tr>"
            f'<tr><td><a href="{url}">{h.line}</a></td></tr>'
            f'<tr><td><a href="{url}">View home</a></td></tr></table>'
        )
    return _wrap("Homes that match your search", "".join(cards), footer, footer_first)


def zillow_html(
    homes: list[Home], label: str = "New Listing", footer: str = FOOTERS["zillow"], footer_first: bool = False
) -> str:
    cards = []
    for h in homes:
        url = _redirect(f"https://www.zillow.com/homedetails/{h.slug}/{h.ext}_zpid/")
        extra = "<div>Price cut: $10,000 (Nov 3)</div>" if label == "Price Drop" else ""
        cards.append(
            f'<div class="card"><a href="{url}"><div>${h.price:,}</div>'
            f"<div>{h.beds} bd | {_baths(h.baths)} ba | {h.sqft:,} sqft</div>"
            f"<div>{h.line}</div></a>"
            f"<div>{label}</div>{extra}</div>"
        )
    return _wrap("New homes for you", "".join(cards), footer, footer_first)


def realtor_html(
    homes: list[Home],
    label: str = "New Listing",
    footer: str = FOOTERS["realtor"],
    footer_first: bool = False,
) -> str:
    cards = []
    for h in homes:
        url = _redirect(f"https://www.realtor.com/realestateandhomes-detail/{h.slug}_M{h.ext}")
        unit = f" #{h.unit}" if h.unit else ""
        cards.append(
            f"<div><p>{label}</p>"
            f'<p><a href="{url}">{h.street}{unit}<br>{h.city}, {h.state} {h.zip}</a></p>'
            f"<p>${h.price:,}</p>"
            f"<p>{h.beds} bed {_baths(h.baths)} bath {h.sqft:,} sqft</p></div>"
        )
    return _wrap("Listings near you", "".join(cards), footer, footer_first)


BUILDERS = {"redfin": redfin_html, "zillow": zillow_html, "realtor": realtor_html}


@dataclass(frozen=True)
class Sample:
    portal: str
    sender: str
    subject: str
    html: str
    homes: tuple[Home, ...]
    label: str


def sample(portal: str, n: int) -> Sample:
    """Return synthetic alert message number n of the portal. It holds 1 to 4 homes.

    Each message has the company footer. In each second message, the footer is before the Unsubscribe line.
    """
    count = 1 + n % 4
    homes = tuple(home(n * 5 + i, portal) for i in range(count))
    label = LABELS[n % len(LABELS)]
    return Sample(
        portal=portal,
        sender=SENDERS[portal],
        subject=f"{label}: {count} home{'s' if count > 1 else ''} in {homes[0].city}",
        html=BUILDERS[portal](list(homes), label, footer_first=n % 2 == 1),
        homes=homes,
        label=label,
    )


def corpus(portal: str, size: int = 20) -> list[Sample]:
    """Return the synthetic stand-in for the 20 saved alert messages of one portal."""
    return [sample(portal, n) for n in range(size)]


def to_eml(s: Sample, message_id: str = "<m9-sample@portal.invalid>") -> bytes:
    """Return the sample as a raw message with a text part and an HTML part."""
    msg = EmailMessage()
    msg["From"] = f"Portal <{s.sender}>"
    msg["To"] = "alerts@scoutguide.net"
    msg["Subject"] = s.subject
    msg["Message-ID"] = message_id
    msg.set_content("Open the HTML part to see the homes.")
    msg.add_alternative(s.html, subtype="html")
    return msg.as_bytes()


UNKNOWN_LAYOUT_HTML = _wrap(
    "Your weekly market report",
    "<h1>Market report</h1><p>Median price in your area: $512,000. Homes sold: 41.</p>",
)
