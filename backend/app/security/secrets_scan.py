"""Committed-secret scanner (Phase 11, spec section 23).

Scans the repo tree for committed-secret patterns and fails (exit
1) when any file matches. Runs in CI (``tests.yml``) on every push
and pull request. It scans *source text only*: binary/undecodable
files are skipped, as are ``.git``, ``__pycache__`` and the live
database (``data/ane.db``).

The allowlist (``secrets-allowlist.txt`` at the repo root, one
relative path per line, ``#`` comments) covers documented test
fixtures that deliberately contain fake tokens, clearly marked.
Nothing else is allowlisted: a real secret in a real file must be
removed, never added to the allowlist.

Findings print ``path:line: pattern-name`` only — never the
matching text itself, so a real secret is never echoed into a
build log.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from backend.app.config import PROJECT_ROOT

#: (name, compiled pattern). Thresholds are deliberately high
#: enough that the pattern literals in this file, the workflow
#: files (``${{ secrets.CLOUDFLARE_API_TOKEN }}``) and the Phase 9
#: test (which names ``ghp_`` without a value) never match — the
#: scanner is tested against its own source tree.
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("openai_key", re.compile(r"sk-[A-Za-z0-9]{16,}")),
    ("openai_proj_key", re.compile(r"sk-proj-[A-Za-z0-9_-]{16,}")),
    ("github_pat", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("github_fine_grained_pat",
     re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("api_key_assignment", re.compile(
        r"(?i)\b(api_key|apikey|secret_key|access_token)"
        r"\s*[:=]\s*['\"][^'\"]{8,}['\"]")),
    ("cloudflare_token_assignment", re.compile(
        # Token-shaped value only (>= 20 token chars): the deploy
        # script's docstring shows ``CLOUDFLARE_API_TOKEN=<redacted>``
        # as a placeholder, and that must not match.
        r"CLOUDFLARE_API_TOKEN\s*=\s*['\"]?[A-Za-z0-9_-]{20,}")),
    ("private_key", re.compile(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"Bearer [A-Za-z0-9._-]{20,}")),
]

#: Directories never scanned (plus the live DB, below).
EXCLUDED_DIRS = {".git", "__pycache__", ".pytest_cache", "node_modules"}

#: Files never scanned (repo-relative).
EXCLUDED_FILES = {"data/ane.db", "data/ane.db-wal", "data/ane.db-shm"}

DEFAULT_ALLOWLIST = PROJECT_ROOT / "secrets-allowlist.txt"


def load_allowlist(path: Path | None) -> set[str]:
    """Read an allowlist file (relative paths, one per line,
    ``#`` comments, blank lines ignored). A missing file means an
    empty allowlist — the scan still runs."""
    if path is None or not Path(path).is_file():
        return set()
    allowed: set[str] = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        allowed.add(line)
    return allowed


def scan_tree(root: Path, allowlist: set[str] | None = None,
              allowlist_path: Path | None = None) -> list[dict]:
    """Scan ``root`` and return findings::

        [{"path": "backend/x.py", "line": 12, "pattern": "aws_access_key"}]

    ``allowlist`` is a set of repo-relative paths to skip (loaded
    from ``allowlist_path`` when given and ``allowlist`` is None).
    Findings never include the matching text.
    """
    root = Path(root)
    if allowlist is None:
        allowlist = load_allowlist(allowlist_path or DEFAULT_ALLOWLIST)
    findings: list[dict] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in EXCLUDED_DIRS for part in path.parts):
            continue
        try:
            rel = str(path.relative_to(root))
        except ValueError:
            continue
        if rel in EXCLUDED_FILES or rel in allowlist:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary / unreadable: not scannable source text
        for lineno, line in enumerate(text.splitlines(), start=1):
            for name, pattern in PATTERNS:
                if pattern.search(line):
                    findings.append({"path": rel, "line": lineno,
                                     "pattern": name})
                    break  # one finding per line is enough
    return findings


def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.security.secrets_scan [--root PATH]
    [--allowlist PATH]``. Exit 0 = clean, 1 = findings, 2 = bad
    usage (root does not exist)."""
    parser = argparse.ArgumentParser(
        description="Scan the repo tree for committed secrets "
                    "(Phase 11).")
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT,
                        help="tree to scan (default: project root)")
    parser.add_argument("--allowlist", type=Path,
                        default=DEFAULT_ALLOWLIST,
                        help="allowlist file of documented fake-token "
                             "fixtures (default: secrets-allowlist.txt)")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        print(f"secrets_scan: root {args.root} is not a directory",
              file=sys.stderr)
        return 2
    findings = scan_tree(args.root, allowlist_path=args.allowlist)
    if not findings:
        print(f"secrets_scan: clean ({args.root}, "
              f"{len(load_allowlist(args.allowlist))} allowlisted)")
        return 0
    print(f"secrets_scan: {len(findings)} finding(s):", file=sys.stderr)
    for finding in findings:
        print(f"  {finding['path']}:{finding['line']}: "
              f"{finding['pattern']}", file=sys.stderr)
    print("secrets_scan: remove the secret(s); never commit "
          "credentials. To allowlist a documented fake-token fixture, "
          "add its path to secrets-allowlist.txt with a comment.",
          file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
