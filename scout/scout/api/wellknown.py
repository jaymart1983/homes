"""The two app-link documents of the phone shells (PLAN.md section 7.5, work package DL-01).

- GET /.well-known/apple-app-site-association: iPhone universal links.
- GET /.well-known/assetlinks.json: Android App Links.

Rules:
- Both documents are public. They hold no personal data and no secret.
- Both use the content type application/json. Apple needs this type, no redirect and no file extension.
- Until phase 6 (MOB-02, MOB-03) the documents are placeholders with no app. Then links open the PWA or
  the browser. The owner sets the app values in the env file of the app. No code change is necessary.
- SCOUT_IOS_APP_IDS: a comma list of iPhone app IDs (<team id>.<bundle id>).
- SCOUT_ANDROID_CERT_SHA256: a comma list of SHA-256 fingerprints of the Android signing certificate.
- A value that is not valid is not used. The app logs the variable name, not the value.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

log = logging.getLogger("scout.wellknown")

router = APIRouter(tags=["well-known"])

AASA_PATH = "/.well-known/apple-app-site-association"
ASSETLINKS_PATH = "/.well-known/assetlinks.json"
MEDIA_TYPE = "application/json"
# Apple and Google read the files again from time to time. One hour lets a change arrive soon.
CACHE_CONTROL = "public, max-age=3600"

IOS_ENV = "SCOUT_IOS_APP_IDS"
ANDROID_ENV = "SCOUT_ANDROID_CERT_SHA256"
# Owner decision of 2026-11-14: the Android package (and the iPhone bundle) is net.scoutguide.app.
ANDROID_PACKAGE = "net.scoutguide.app"

# The path forms of section 7.5 that the app opens. Each other path stays in the browser.
LINK_PATTERNS = ("/l/*", "/p/*", "/e/*", "/a/*", "/n/*", "/s/*", "/map")

_IOS_APP_ID_RE = re.compile(r"^[A-Z0-9]{10}\.[A-Za-z0-9][A-Za-z0-9.-]{0,154}$")
_HEX_PAIR_RE = re.compile(r"^[0-9A-F]{64}$")


def _items(name: str) -> list[str]:
    return [part.strip() for part in (os.environ.get(name) or "").split(",") if part.strip()]


def ios_app_ids() -> list[str]:
    """Return the valid iPhone app IDs of SCOUT_IOS_APP_IDS. An empty list means the placeholder."""
    out: list[str] = []
    for item in _items(IOS_ENV):
        if _IOS_APP_ID_RE.fullmatch(item):
            if item not in out:
                out.append(item)
        else:
            log.error("%s has a value that is not <team id>.<bundle id>. The app does not use it.", IOS_ENV)
    return out


def android_fingerprints() -> list[str]:
    """Return the valid fingerprints of SCOUT_ANDROID_CERT_SHA256 as AA:BB:... text."""
    out: list[str] = []
    for item in _items(ANDROID_ENV):
        flat = item.replace(":", "").upper()
        if _HEX_PAIR_RE.fullmatch(flat):
            text = ":".join(flat[i : i + 2] for i in range(0, 64, 2))
            if text not in out:
                out.append(text)
        else:
            log.error(
                "%s has a value that is not a SHA-256 fingerprint. The app does not use it.", ANDROID_ENV
            )
    return out


def apple_app_site_association() -> dict[str, Any]:
    """Return the universal-link document. With no app ID, the document lists no app (placeholder)."""
    ids = ios_app_ids()
    if not ids:
        return {"applinks": {"details": []}}
    components = [{"/": pattern} for pattern in LINK_PATTERNS]
    return {"applinks": {"details": [{"appIDs": ids, "components": components}]}}


def assetlinks() -> list[dict[str, Any]]:
    """Return the App Links statement list. With no fingerprint, the list is empty (placeholder)."""
    prints = android_fingerprints()
    if not prints:
        return []
    return [
        {
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": ANDROID_PACKAGE,
                "sha256_cert_fingerprints": prints,
            },
        }
    ]


def _json(payload: Any) -> JSONResponse:
    return JSONResponse(payload, media_type=MEDIA_TYPE, headers={"Cache-Control": CACHE_CONTROL})


@router.api_route(AASA_PATH, methods=["GET", "HEAD"], include_in_schema=False)
def get_apple_app_site_association() -> JSONResponse:
    """Serve the iPhone universal-link document. No session is necessary."""
    return _json(apple_app_site_association())


@router.api_route(ASSETLINKS_PATH, methods=["GET", "HEAD"], include_in_schema=False)
def get_assetlinks() -> JSONResponse:
    """Serve the Android App Links document. No session is necessary."""
    return _json(assetlinks())
