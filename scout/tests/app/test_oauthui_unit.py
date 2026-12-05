"""OAUTH-UI unit tests with no database: the values of a new client and the command parser."""

from __future__ import annotations

import pytest

from scout.auth import oauth_admin
from scout.auth import oauth_config as cfg
from scout.mcp import clients

GOOGLE = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-1"


def test_new_client_values() -> None:
    assert clients.new_client_values("https://tool.example.test/cb", public=False) == ("mcp_other", True)
    assert clients.new_client_values("https://tool.example.test/cb", public=True) == ("mcp_other", True)
    assert clients.new_client_values("http://localhost:6274/oauth/callback", public=True) == (
        "mcp_other",
        True,
    )
    # A Google redirect URI gives a Gemini client with no refresh rotation. It must have a secret.
    assert clients.new_client_values(GOOGLE, public=False) == ("gemini", False)
    with pytest.raises(ValueError, match="must have a secret"):
        clients.new_client_values(GOOGLE, public=True)
    with pytest.raises(ValueError, match="https"):
        clients.new_client_values("http://tool.example.test/cb", public=False)
    with pytest.raises(ValueError, match="fragment"):
        clients.new_client_values("https://tool.example.test/cb#x", public=False)


def test_new_client_id_and_secret() -> None:
    assert clients.new_client_id("mcp_other").startswith("scout-mcp-other-")
    assert clients.new_client_id("gemini") != clients.new_client_id("gemini")
    secret = clients.new_client_secret()
    assert secret.startswith(cfg.CLIENT_SECRET_PREFIX) and len(secret) > 40
    assert secret != clients.new_client_secret()


@pytest.mark.parametrize("command", ["reset-secret", "delete"])
def test_commands_need_a_client_id(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        oauth_admin.main([command])
    assert exc.value.code == 2
    assert "client_id" in capsys.readouterr().err
