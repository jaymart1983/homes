"""Tests for the E-2 egress import check (scout/ops/ci/check_egress_imports.py)."""

import importlib.util
from pathlib import Path

import pytest

SCOUT_ROOT = Path(__file__).resolve().parents[2]
_CHECKER = SCOUT_ROOT / "ops/ci/check_egress_imports.py"
_spec = importlib.util.spec_from_file_location("check_egress_imports", _CHECKER)
assert _spec and _spec.loader
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "source",
    [
        "import httpx\n",
        "import socket\n",
        "import urllib.request\n",
        "from urllib import request\n",
        "from urllib.request import urlopen\n",
        "from http import client\n",
        "import requests as r\n",
        "from aiohttp import ClientSession\n",
        "import urllib3.poolmanager\n",
        "__import__('httpx')\n",
        "import importlib\nimportlib.import_module('socket')\n",
        "import asyncio\nasyncio.open_connection('h', 1)\n",
        "from asyncio import open_connection\n",
        "from asyncio import open_connection as oc\noc('h', 1)\n",
        "from asyncio.streams import open_connection\n",
        "open_connection('h', 1)\n",
        "async def f(loop, s):\n    await loop.sock_connect(s, ('h', 1))\n",
        "async def f(loop):\n    await loop.create_datagram_endpoint(object, remote_addr=('h', 1))\n",
        "import asyncio\nasyncio.start_server(None, 'h', 1)\n",
        "import asyncio\nasyncio.start_unix_server(None, '/tmp/s')\n",
        "from asyncio import start_server\n",
        "import subprocess\nsubprocess.run(['curl', 'https://example.test'])\n",
        "import subprocess\nsubprocess.check_output(['/usr/bin/wget', '-q', 'u'])\n",
        "import subprocess\nsubprocess.Popen('curl -s u', shell=True)\n",
        "import os\nos.system('wget u')\n",
        "import asyncio\nasyncio.create_subprocess_exec('curl', 'u')\n",
        "import os\nos.execvp('curl', ['curl', 'u'])\n",
        # SDK modules that open their own connections (review finding of work package L3).
        "import anthropic\n",
        "from anthropic import AsyncAnthropic\n",
        "def f():\n    import httpx2\n",
        "from pywebpush import webpush\n",
        "import aiobotocore.session\n",
        "from aiohttp_retry import RetryClient\n",
        "import h2.connection\n",
    ],
)
def test_banned_import_outside_egress_fails(tmp_path: Path, source: str) -> None:
    _write(tmp_path, "scout/core/bad.py", source)
    assert checker.check(tmp_path), source
    assert checker.main(["x", str(tmp_path)]) == 1


def test_banned_import_inside_egress_passes(tmp_path: Path) -> None:
    _write(tmp_path, "scout/egress/http.py", "import httpx\nimport socket\n")
    _write(tmp_path, "scout/egress/sdk.py", "def f():\n    import anthropic\n    import httpx2\n")
    assert checker.check(tmp_path) == []


def test_tests_folder_is_exempt(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_api.py", "import httpx\n")
    assert checker.check(tmp_path) == []


def test_name_prefix_of_egress_is_not_allowed(tmp_path: Path) -> None:
    _write(tmp_path, "scout/egress_extra/x.py", "import httpx\n")
    assert checker.check(tmp_path)


@pytest.mark.parametrize(
    "source",
    [
        "import urllib.parse\n",
        "from urllib.parse import urlsplit\n",
        "import http\nfrom http import HTTPStatus\n",
        "import json\nimport asyncio\n",
        "from scout.egress import http\n",
        "from asyncio import gather, sleep\n",
        "import subprocess\nsubprocess.run(['git', 'status'])\n",
        "import os\nos.system('ls')\n",
    ],
)
def test_allowed_imports_pass(tmp_path: Path, source: str) -> None:
    _write(tmp_path, "scout/core/ok.py", source)
    assert checker.check(tmp_path) == []


def test_repository_passes() -> None:
    """The real package must pass the check."""
    assert checker.check(SCOUT_ROOT) == []
