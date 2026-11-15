"""Read and delete the objects of the inbound mail bucket in Cloudflare R2 (work package M3).

Design: subsystem-mail.md sections 5.2 and 5.3. The Email Worker writes one object for each message
(contract scout/contracts/mail-edge-object.json). The worker container lists, reads and deletes the
objects through the S3 API of R2 with one token for this bucket only.

This module opens no connection. Each request goes through the egress client of the worker
(scout.egress.http, provider row r2-mail-inbound, class mail). So the deny list, the allowlist, the
global pause and the request ledger apply. The module signs each request with AWS Signature Version 4.
It uses three calls only: ListObjectsV2, GetObject and DeleteObject.

No log line and no error text of this module holds the access key, the secret key or a signature.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import quote, unquote
from xml.etree import ElementTree  # noqa: S405 - the XML comes from the R2 API over TLS, see _parse_list().

from scout.egress.allowlist import EgressDenied
from scout.ingest.gate import EgressClient
from scout.ingest.provider_state import SendRefused

PROVIDER_KEY = "r2-mail-inbound"
HOST_SUFFIX = ".r2.cloudflarestorage.com"
REGION = "auto"
SERVICE = "s3"
KEY_PREFIX = "inbound/"
# The key form of the contract scout/contracts/mail-edge-object.json.
KEY_RE = re.compile(r"^inbound/[0-9]{8}T[0-9]{9}Z-[0-9a-f]{32}\.eml$")
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
# Email Routing accepts a message of 25 MiB at most. The limit leaves a margin.
MAX_OBJECT_BYTES = 40 * 1024 * 1024
MAX_LIST_BYTES = 4 * 1024 * 1024
# One list page holds 1,000 keys at most. 200 pages are 200,000 objects. A larger bucket is a fault.
MAX_LIST_PAGES = 200
LIST_TIMEOUT_S = 30.0
OBJECT_TIMEOUT_S = 120.0
_ACCOUNT_RE = re.compile(r"^[0-9a-f]{32}$")
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
_ACCESS_KEY_RE = re.compile(r"^[A-Za-z0-9]{8,128}$")


class R2Error(RuntimeError):
    """Base error of the R2 store. The text holds no key and no signature."""


class R2ConfigError(R2Error):
    """A setting of the R2 store is not valid."""


class R2Unavailable(R2Error):
    """R2 did not answer, or the egress rules refused the request. The caller tries again later."""


class R2AuthFailed(R2Error):
    """R2 refused the token (HTTP 401 or 403)."""


@dataclass(frozen=True)
class ObjectInfo:
    """One entry of the object list."""

    key: str
    size: int


@dataclass(frozen=True)
class StoredObject:
    """One object: the raw message and the decoded custom metadata."""

    key: str
    data: bytes = field(repr=False)
    metadata: Mapping[str, str]


class ObjectStore(Protocol):
    """The store interface that the ingest job uses. Tests give an in-memory store."""

    async def list_objects(self) -> list[ObjectInfo]: ...

    async def get(self, key: str) -> StoredObject | None: ...

    async def delete(self, key: str) -> None: ...


def r2_host(account_id: str) -> str:
    """Return the S3 API host of the account. Raise R2ConfigError when the ID is not valid."""
    if not _ACCOUNT_RE.fullmatch(account_id):
        raise R2ConfigError("The R2 account ID must be 32 hexadecimal characters in lower case.")
    return account_id + HOST_SUFFIX


def _uri(text: str, *, keep_slash: bool = False) -> str:
    return quote(text, safe="-_.~/" if keep_slash else "-_.~")


def canonical_query(params: Mapping[str, str]) -> str:
    """Return the query string in the canonical form of Signature Version 4."""
    return "&".join(f"{_uri(k)}={_uri(v)}" for k, v in sorted(params.items()))


def sign_request(
    *,
    method: str,
    host: str,
    path: str,
    params: Mapping[str, str],
    access_key_id: str,
    secret_access_key: str,
    now: datetime,
    payload_sha256: str = EMPTY_SHA256,
) -> dict[str, str]:
    """Return the headers of one signed request: x-amz-date, x-amz-content-sha256 and Authorization."""
    amz_date = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    headers = {"host": host, "x-amz-content-sha256": payload_sha256, "x-amz-date": amz_date}
    signed = ";".join(sorted(headers))
    canonical = "\n".join(
        [
            method,
            _uri(path, keep_slash=True),
            canonical_query(params),
            "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
            signed,
            payload_sha256,
        ]
    )
    scope = f"{day}/{REGION}/{SERVICE}/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()]
    )

    def mac(key: bytes, text: str) -> bytes:
        return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()

    key = mac(
        mac(mac(mac(("AWS4" + secret_access_key).encode("utf-8"), day), REGION), SERVICE), "aws4_request"
    )
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_sha256,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key_id}/{scope}, "
            f"SignedHeaders={signed}, Signature={signature}"
        ),
    }


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse_list(body: bytes) -> tuple[list[ObjectInfo], str | None]:
    """Return the objects of one ListObjectsV2 page and the token of the next page."""
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise R2Unavailable("The R2 list answer has a document type. The job does not read it.")
    try:
        # The answer comes from the R2 API over TLS and has no document type (checked above).
        root = ElementTree.fromstring(body)  # noqa: S314
    except ElementTree.ParseError:
        raise R2Unavailable("The R2 list answer is not valid XML.") from None
    if _local(root.tag) != "ListBucketResult":
        raise R2Unavailable("The R2 list answer has an unknown form.")
    items: list[ObjectInfo] = []
    truncated = False
    token: str | None = None
    for child in root:
        name = _local(child.tag)
        if name == "Contents":
            key = size = None
            for part in child:
                if _local(part.tag) == "Key":
                    key = part.text or ""
                elif _local(part.tag) == "Size":
                    size = part.text or ""
            if not key or size is None or not size.isdigit():
                raise R2Unavailable("An entry of the R2 list answer has no key or no size.")
            items.append(ObjectInfo(key=key, size=int(size)))
        elif name == "IsTruncated":
            truncated = (child.text or "").strip().lower() == "true"
        elif name == "NextContinuationToken":
            token = child.text or None
    if truncated and not token:
        raise R2Unavailable("The R2 list answer is truncated and has no token for the next page.")
    return items, token if truncated else None


class R2Store:
    """The inbound mail bucket. Each call sends one or more signed requests through the egress client."""

    def __init__(
        self,
        egress: EgressClient,
        *,
        account_id: str,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        provider_key: str = PROVIDER_KEY,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.host = r2_host(account_id)
        if not _BUCKET_RE.fullmatch(bucket):
            raise R2ConfigError("The R2 bucket name is not valid.")
        if (
            not _ACCESS_KEY_RE.fullmatch(access_key_id)
            or not secret_access_key
            or re.search(r"\s", secret_access_key)
        ):
            raise R2ConfigError(
                "The R2 access key ID or the R2 secret access key has a form that is not valid."
            )
        self.bucket = bucket
        self._egress = egress
        self._access_key_id = access_key_id
        self._secret = secret_access_key
        self._provider = provider_key
        self._now = now

    def __repr__(self) -> str:
        return f"R2Store(bucket={self.bucket!r})"

    async def _send(
        self, method: str, path: str, params: Mapping[str, str], *, timeout_s: float, max_bytes: int
    ) -> Any:
        headers = sign_request(
            method=method,
            host=self.host,
            path=path,
            params=params,
            access_key_id=self._access_key_id,
            secret_access_key=self._secret,
            now=self._now(),
        )
        # R2 must send the stored bytes with no content coding.
        headers["Accept-Encoding"] = "identity"
        query = canonical_query(params)
        url = f"https://{self.host}{_uri(path, keep_slash=True)}" + (f"?{query}" if query else "")
        try:
            response = await self._egress.request(
                method,
                url,
                provider_key=self._provider,
                run_id=None,
                headers=headers,
                timeout_s=timeout_s,
                max_bytes=max_bytes,
            )
        except (EgressDenied, SendRefused) as exc:
            raise R2Unavailable(f"The egress rules refused the R2 request ({type(exc).__name__}).") from None
        except (OSError, RuntimeError) as exc:
            # EgressNetworkError and EgressTimeout are RuntimeError classes of scout.egress.http.
            raise R2Unavailable(f"The R2 request failed ({type(exc).__name__}).") from None
        status = int(response.status_code)
        if status in (401, 403):
            raise R2AuthFailed(f"R2 refused the token (HTTP {status}).")
        if status >= 500 or status == 429:
            raise R2Unavailable(f"R2 answered with HTTP {status}.")
        return response

    async def list_objects(self) -> list[ObjectInfo]:
        """Return each object under the prefix inbound/, in key order. The call reads each list page."""
        items: list[ObjectInfo] = []
        token: str | None = None
        for _ in range(MAX_LIST_PAGES):
            params = {"list-type": "2", "prefix": KEY_PREFIX, "max-keys": "1000"}
            if token:
                params["continuation-token"] = token
            response = await self._send(
                "GET", f"/{self.bucket}", params, timeout_s=LIST_TIMEOUT_S, max_bytes=MAX_LIST_BYTES
            )
            if response.status_code != 200:
                raise R2Unavailable(f"The R2 list request got HTTP {response.status_code}.")
            page, token = _parse_list(bytes(response.content))
            items.extend(page)
            if token is None:
                return sorted(items, key=lambda item: item.key)
        raise R2Unavailable("The R2 bucket has more list pages than the limit.")

    async def get(self, key: str) -> StoredObject | None:
        """Return one object, or None when R2 has no object with this key."""
        _check_key(key)
        response = await self._send(
            "GET", f"/{self.bucket}/{key}", {}, timeout_s=OBJECT_TIMEOUT_S, max_bytes=MAX_OBJECT_BYTES
        )
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise R2Unavailable(f"The R2 read request got HTTP {response.status_code}.")
        data = bytes(response.content)
        declared = response.headers.get("content-length")
        if response.headers.get("content-encoding") or (
            declared is not None and declared.isdigit() and int(declared) != len(data)
        ):
            raise R2Unavailable("The R2 read answer does not have the declared length.")
        metadata = {
            name.lower()[len("x-amz-meta-") :]: unquote(value)
            for name, value in response.headers.items()
            if name.lower().startswith("x-amz-meta-")
        }
        return StoredObject(key=key, data=data, metadata=metadata)

    async def delete(self, key: str) -> None:
        """Delete one object. A missing object is not an error."""
        _check_key(key)
        response = await self._send(
            "DELETE", f"/{self.bucket}/{key}", {}, timeout_s=LIST_TIMEOUT_S, max_bytes=MAX_LIST_BYTES
        )
        if response.status_code not in (200, 204, 404):
            raise R2Unavailable(f"The R2 delete request got HTTP {response.status_code}.")


def _check_key(key: str) -> None:
    if not KEY_RE.fullmatch(key):
        raise R2Error("The object key does not have the form of the mail edge contract.")
