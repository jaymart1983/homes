"""E-2 egress import check (PLAN.md section 6.3).

Rule: only the package scout.egress can import an HTTP client or a socket library.
The folder scout/tests/ is exempt, because the FastAPI test client imports httpx.

Usage: python check_egress_imports.py [ROOT]
ROOT is the folder that holds pyproject.toml. The default is the folder two levels above this file.
The script exits with 1 when it finds a violation and prints each violation.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

# Top-level modules that open outbound connections. Keep this list in sync with AGENTS.md.
# The SDK modules (anthropic, httpx2, pywebpush, aiobotocore, aiohttp_retry, h2) open their own connections.
# Production code reaches them only through scout/scout/egress/sdk.py.
BANNED_MODULES = frozenset(
    {
        "aiobotocore",
        "aiohttp",
        "aiohttp_retry",
        "anthropic",
        "asyncssh",
        "botocore",
        "boto3",
        "ftplib",
        "grpc",
        "h2",
        "http.client",
        "httpcore",
        "httplib2",
        "httpx",
        "httpx2",
        "imaplib",
        "paramiko",
        "poplib",
        "pycurl",
        "pywebpush",
        "requests",
        "smtplib",
        "socket",
        "socketserver",
        "telnetlib",
        "treq",
        "urllib.request",
        "urllib3",
        "websocket",
        "websockets",
        "xmlrpc.client",
    }
)

# Calls that open a connection or a listener with no banned import, for example asyncio.open_connection().
# The check flags these names as a method call, as a plain call and as a "from asyncio import" name.
BANNED_ATTRIBUTES = frozenset(
    {
        "create_connection",
        "create_datagram_endpoint",
        "create_server",
        "create_unix_connection",
        "create_unix_server",
        "open_connection",
        "open_unix_connection",
        "sock_connect",
        "start_server",
        "start_unix_server",
    }
)

# Programs that send network requests. The check flags a subprocess or os call that starts one of them.
BANNED_PROGRAMS = frozenset({"curl", "wget", "nc", "ncat", "netcat", "socat", "ssh", "scp", "telnet"})
# The os.exec* and os.spawn* functions. The program name can be in the first or the second argument.
EXEC_FUNCTIONS = frozenset({"execl", "execlp", "execv", "execvp", "spawnl", "spawnlp", "spawnv", "spawnvp"})
# Functions that start a program.
PROCESS_FUNCTIONS = frozenset(
    {
        "Popen",
        "call",
        "check_call",
        "check_output",
        "create_subprocess_exec",
        "create_subprocess_shell",
        "execl",
        "execlp",
        "execv",
        "execvp",
        "getoutput",
        "getstatusoutput",
        "popen",
        "run",
        "spawnl",
        "spawnlp",
        "spawnv",
        "spawnvp",
        "system",
    }
)

# Package folders that may open outbound connections. Paths are relative to ROOT.
ALLOWED_DIRS = ("scout/egress",)
# Folders that the check does not scan. Paths are relative to ROOT.
EXEMPT_DIRS = ("tests",)


def _is_banned(module: str) -> bool:
    """Return True when the module or one of its parents is in the banned list."""
    parts = module.split(".")
    return any(".".join(parts[: i + 1]) in BANNED_MODULES for i in range(len(parts)))


def _program_name(arg: ast.expr) -> str:
    """Return the program name of a literal command, or an empty string."""
    text = ""
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        text = arg.value
    elif isinstance(arg, (ast.List, ast.Tuple)) and arg.elts:
        first = arg.elts[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            text = first.value
    words = text.strip().split()
    if not words:
        return ""
    return words[0].rsplit("/", 1)[-1]


def _violations_in_source(source: str, filename: str) -> list[str]:
    """Return one message for each banned import or call in the source text."""
    tree = ast.parse(source, filename=filename)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_banned(alias.name):
                    found.append(f"{filename}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if _is_banned(node.module):
                found.append(f"{filename}:{node.lineno}: from {node.module} import ...")
            else:
                for alias in node.names:
                    full = f"{node.module}.{alias.name}"
                    if _is_banned(full):
                        found.append(f"{filename}:{node.lineno}: from {node.module} import {alias.name}")
                    elif node.module.split(".")[0] == "asyncio" and alias.name in BANNED_ATTRIBUTES:
                        found.append(f"{filename}:{node.lineno}: from {node.module} import {alias.name}")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in BANNED_ATTRIBUTES:
                found.append(f"{filename}:{node.lineno}: call .{func.attr}()")
            elif isinstance(func, ast.Name) and func.id in BANNED_ATTRIBUTES:
                found.append(f"{filename}:{node.lineno}: call {func.id}()")
            # A subprocess or os call that starts a network program.
            # Example: subprocess.run(["curl", url]).
            func_name = ""
            if isinstance(func, ast.Attribute):
                func_name = func.attr
            elif isinstance(func, ast.Name):
                func_name = func.id
            if func_name in PROCESS_FUNCTIONS and node.args:
                count = 2 if func_name in EXEC_FUNCTIONS else 1
                programs = {_program_name(a) for a in node.args[:count]}
                program = next(iter(sorted(programs & BANNED_PROGRAMS)), "")
                if program:
                    found.append(f"{filename}:{node.lineno}: start the network program {program}")
            # Dynamic imports: __import__("httpx") and importlib.import_module("httpx").
            name = ""
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            if name in {"__import__", "import_module"} and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and _is_banned(arg.value):
                    found.append(f"{filename}:{node.lineno}: dynamic import {arg.value}")
    return found


def check(root: Path) -> list[str]:
    """Scan each Python file under ROOT and return all violations."""
    root = root.resolve()
    violations: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if any(part in {".venv", "node_modules", "__pycache__"} for part in path.parts):
            continue
        if rel.startswith(tuple(d + "/" for d in EXEMPT_DIRS)):
            continue
        if rel.startswith(tuple(d + "/" for d in ALLOWED_DIRS)):
            continue
        try:
            violations.extend(_violations_in_source(path.read_text(encoding="utf-8"), rel))
        except SyntaxError as exc:
            violations.append(f"{rel}: cannot parse the file: {exc.msg}")
    return violations


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[2]
    violations = check(root)
    for line in violations:
        print(f"E-2 violation: {line}")
    if violations:
        print(f"E-2 failed: {len(violations)} violation(s). Only scout.egress can open outbound connections.")
        return 1
    print("E-2 passed: no HTTP client or socket import outside scout.egress.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
