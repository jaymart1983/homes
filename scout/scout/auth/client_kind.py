"""Client kind of an MCP token for notes and submissions (work package CH-6).

Design: subsystem-shared-chat.md section 5.2, PLAN.md sections 7.1 and 7.3.

Rules:
- auth.oauth_client.client_kind comes from the CIMD client ID or the redirect URI
  (oauth_config.client_kind_for).
  Scout never uses the self-asserted client_name for this value.
- send_to_scout reads the person and the client kind from the token. The caller cannot set them.
- The worker writes each note of a submission with the person and the client of the submission row.
  So each note from send_to_scout shows ai:<user id>:<client>, for example ai:2:gemini.
"""

from __future__ import annotations

from dataclasses import dataclass

from scout.auth.oauth_config import client_kind_for, client_kind_for_redirect
from scout.auth.oauth_store import Caller

# Client values of core.submission.client. The agent token gets 403 on /mcp, so it never sends a submission.
SUBMISSION_CLIENTS = ("claude", "gemini", "mcp_other")


@dataclass(frozen=True)
class Actor:
    """Who makes a change. The old Scouting plan notes are gone (AIR-PLAN S1). This is a minimal copy.

    user_id is the person. client is the client kind. ai is True for an AI write.
    channel is the ops.audit_log channel.
    """

    user_id: int
    client: str = "ui"
    ai: bool = False
    channel: str = "ui"

    @property
    def text(self) -> str:
        """Return the actor text: user:<id> or ai:<user id>:<client>."""
        return f"ai:{self.user_id}:{self.client}" if self.ai else f"user:{self.user_id}"


class ClientKindError(ValueError):
    """The token cannot write a submission or a note through /mcp."""


def submission_client(client_kind: str) -> str:
    """Return the core.submission.client value for a token client kind.

    An unknown kind gives mcp_other. The kind agent raises ClientKindError.
    """
    if client_kind == "agent":
        raise ClientKindError("An agent token cannot send a submission through /mcp.")
    return client_kind if client_kind in SUBMISSION_CLIENTS else "mcp_other"


def actor_for_caller(caller: Caller) -> Actor:
    """Return the note actor of an MCP token: the person and the client kind of the token, as an AI write."""
    return Actor(user_id=caller.user_id, client=submission_client(caller.client_kind), ai=True, channel="mcp")


def actor_for_submission(author_user_id: int, client: str) -> Actor:
    """Return the note actor for a note that the parser writes from one submission row.

    The person and the client come from the submission row. The submission row got them from the token.
    """
    return Actor(user_id=author_user_id, client=submission_client(client), ai=True, channel="parser")


__all__ = [
    "Actor",
    "SUBMISSION_CLIENTS",
    "ClientKindError",
    "actor_for_caller",
    "actor_for_submission",
    "client_kind_for",
    "client_kind_for_redirect",
    "submission_client",
]
