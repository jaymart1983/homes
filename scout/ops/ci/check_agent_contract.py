"""Hash check for the agent contract AG-0 (design/subsystem-ai-agents.md section 12).

The Scout copy is scout/contracts/agent/. The scout-agents repository holds a copy in contracts/.
The file SHA256SUMS lists the SHA-256 hash of each contract file. It uses the format of sha256sum.

Usage:
  python check_agent_contract.py sums [DIR]           Check that SHA256SUMS agrees with the files in DIR.
  python check_agent_contract.py compare DIR COPY     Check that COPY is an exact copy of DIR.
  python check_agent_contract.py write [DIR]          Write SHA256SUMS again after a contract change.

DIR is scout/contracts/agent by default. The script exits with 1 when it finds a problem.
The script uses only the standard library, so the scout-agents repository can run it too.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

SUMS_NAME = "SHA256SUMS"
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "contracts/agent"


def _files(root: Path) -> list[str]:
    """Return the relative path of each contract file in root, sorted. SHA256SUMS is not included."""
    names = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == SUMS_NAME or any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        names.append(rel)
    return sorted(names)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render_sums(root: Path) -> str:
    return "".join(f"{_hash(root / name)}  {name}\n" for name in _files(root))


def read_sums(path: Path) -> dict[str, str]:
    """Read a SHA256SUMS file. Return a map from the relative path to the hash."""
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        result[name] = digest
    return result


def write_sums(root: Path) -> None:
    (root / SUMS_NAME).write_text(render_sums(root), encoding="utf-8")


def verify_sums(root: Path) -> list[str]:
    """Return one problem line for each difference between SHA256SUMS and the files in root."""
    sums_path = root / SUMS_NAME
    if not sums_path.is_file():
        return [f"{sums_path}: file is missing."]
    listed = read_sums(sums_path)
    present = set(_files(root))
    problems = []
    for name in sorted(present - set(listed)):
        problems.append(f"{name}: file is not in {SUMS_NAME}. Run 'check_agent_contract.py write'.")
    for name in sorted(set(listed) - present):
        problems.append(f"{name}: file in {SUMS_NAME} is missing.")
    for name in sorted(present & set(listed)):
        if _hash(root / name) != listed[name]:
            problems.append(f"{name}: hash does not agree with {SUMS_NAME}.")
    if not problems and sums_path.read_text(encoding="utf-8") != render_sums(root):
        problems.append(f"{SUMS_NAME}: format or order is not canonical. Run the 'write' command.")
    return problems


def compare(source: Path, copy: Path) -> list[str]:
    """Return one problem line for each difference between the Scout copy and the other copy."""
    problems = [f"source {p}" for p in verify_sums(source)]
    if not copy.is_dir():
        return [*problems, f"{copy}: folder is missing."]
    source_files = set(_files(source))
    copy_files = set(_files(copy))
    for name in sorted(source_files - copy_files):
        problems.append(f"{name}: file is missing in the copy.")
    for name in sorted(copy_files - source_files):
        problems.append(f"{name}: file is in the copy only.")
    for name in sorted(source_files & copy_files):
        if _hash(source / name) != _hash(copy / name):
            problems.append(f"{name}: hash of the copy does not agree with the Scout copy.")
    source_sums = source / SUMS_NAME
    copy_sums = copy / SUMS_NAME
    if not copy_sums.is_file() or copy_sums.read_bytes() != source_sums.read_bytes():
        problems.append(f"{SUMS_NAME}: the copy does not agree with the Scout copy.")
    return problems


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in {"sums", "compare", "write"}:
        print(__doc__, file=sys.stderr)
        return 2
    command, args = argv[0], argv[1:]
    if command == "compare":
        if len(args) != 2:
            print("compare needs DIR and COPY.", file=sys.stderr)
            return 2
        problems = compare(Path(args[0]), Path(args[1]))
    else:
        root = Path(args[0]) if args else DEFAULT_DIR
        if command == "write":
            write_sums(root)
            print(f"Wrote {root / SUMS_NAME}.")
            return 0
        problems = verify_sums(root)
    for line in problems:
        print(line, file=sys.stderr)
    if problems:
        print(f"Agent contract check failed with {len(problems)} problems.", file=sys.stderr)
        return 1
    print("Agent contract check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
