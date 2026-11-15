"""Registry of the connectors. A new source is one connector class with a register_connector decorator."""

from __future__ import annotations

from scout.ingest.connector import QUEUE_DEFAULT, QUEUE_INTERACTIVE, Connector

_CONNECTORS: dict[str, type[Connector]] = {}


class UnknownConnectorError(LookupError):
    """No connector exists with the key."""


def register_connector[C: type[Connector]](cls: C) -> C:
    """Register a connector class. Use it as a class decorator."""
    key = getattr(cls, "key", None)
    if not key:
        raise ValueError(f"The connector {cls.__name__} has no key.")
    if not getattr(cls, "source_slug", None):
        raise ValueError(f"The connector {key} has no source_slug.")
    if cls.queue not in (QUEUE_DEFAULT, QUEUE_INTERACTIVE):
        raise ValueError(f"The connector {key} names the unknown queue {cls.queue!r}.")
    if key in _CONNECTORS and _CONNECTORS[key] is not cls:
        raise ValueError(f"A connector with the key {key!r} exists already.")
    _CONNECTORS[key] = cls
    return cls


def unregister_connector(key: str) -> None:
    """Remove a connector. Tests use this function."""
    _CONNECTORS.pop(key, None)


def get_connector(key: str) -> Connector:
    """Return a new instance of the connector with the key."""
    try:
        return _CONNECTORS[key]()
    except KeyError:
        raise UnknownConnectorError(f"No connector exists with the key {key!r}.") from None


def connector_keys() -> list[str]:
    return sorted(_CONNECTORS)
