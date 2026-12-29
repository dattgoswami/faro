#!/usr/bin/env python3
"""Capability grep-gate (specs/04 §3.4) — a tripwire, not the boundary (OAuth scopes are).

Three sweeps over source files:
  1. Gmail mutation tokens in Gmail-adjacent modules (connectors/gmail, delivery).
  2. Anywhere in src/: composite Gmail mutation call patterns and forbidden scope strings.
  3. Layering rules: `import modal` outside adapters/; raw HTTP client imports outside
     the sanctioned modules (G3 network-egress allowlist, specs/04 §5).

Allowlist: tools/scope_gate_allowlist.txt, lines of "<path-suffix>:<pattern>".
Exit code 1 on any violation. Also run as a pytest via tests/unit/test_scope_gate.py.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

GMAIL_MODULE_MARKERS = ("connectors/gmail", "delivery/")
GMAIL_MUTATION_TOKENS = [
    r"\.trash\(",
    r"\.untrash\(",
    r"\.delete\(",
    r"\.batchDelete\(",
    r"\.batchModify\(",
    r"\.modify\(",
    r"\.insert\(",
    r"\.import_\(",
]
GLOBAL_PATTERNS = [
    r"messages\(\)\s*\.\s*(trash|untrash|delete|batchDelete|batchModify|modify|insert|import_)",
    r"gmail\.modify",
    r"gmail\.compose",
    r"gmail\.labels",
    r"mail\.google\.com/\s*$",  # full-access scope
]
HTTP_IMPORT_PATTERN = re.compile(r"^\s*(import (requests|httpx|aiohttp)\b|from (requests|httpx|aiohttp)\b|import urllib\.request|from urllib\.request\b|from urllib import request\b)", re.M)
# G3 egress allowlist: modules permitted to construct network clients.
HTTP_ALLOWED_SUFFIXES = (
    "connectors/gmail/auth.py",   # tokeninfo scope assertion (Google endpoint)
    "llm/provider.py",            # OpenAI-compatible + Bedrock clients
    "pipeline/run.py",            # content-free healthchecks ping
)
MODAL_ALLOWED_SUFFIXES = ("adapters/modal_app.py",)


def _load_allowlist(root: Path) -> set[tuple[str, str]]:
    path = root / "tools" / "scope_gate_allowlist.txt"
    entries: set[tuple[str, str]] = set()
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and ":" in line:
                suffix, pattern = line.split(":", 1)
                entries.add((suffix.strip(), pattern.strip()))
    return entries


def _allowed(allowlist: set[tuple[str, str]], rel: str, pattern: str) -> bool:
    return any(rel.endswith(suffix) and pattern == pat for suffix, pat in allowlist)


def scan(src_root: Path, repo_root: Path | None = None) -> list[str]:
    repo_root = repo_root or src_root.parent
    allowlist = _load_allowlist(repo_root)
    violations: list[str] = []

    for py in sorted(src_root.rglob("*.py")):
        rel = py.as_posix()
        text = py.read_text(errors="replace")

        if any(marker in rel for marker in GMAIL_MODULE_MARKERS):
            for token in GMAIL_MUTATION_TOKENS:
                for m in re.finditer(token, text):
                    if not _allowed(allowlist, rel, token):
                        line = text[: m.start()].count("\n") + 1
                        violations.append(f"{rel}:{line}: forbidden Gmail token {m.group(0)!r}")

        for pattern in GLOBAL_PATTERNS:
            for m in re.finditer(pattern, text):
                if not _allowed(allowlist, rel, pattern):
                    line = text[: m.start()].count("\n") + 1
                    violations.append(f"{rel}:{line}: forbidden pattern {m.group(0)!r}")

        if "import modal" in text and not rel.endswith(MODAL_ALLOWED_SUFFIXES):
            violations.append(f"{rel}: `import modal` outside adapters/ (specs/01 §2)")

        if HTTP_IMPORT_PATTERN.search(text) and not rel.endswith(HTTP_ALLOWED_SUFFIXES):
            violations.append(f"{rel}: raw HTTP client import outside egress allowlist (specs/04 §5)")

    return violations


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    violations = scan(repo_root / "src", repo_root)
    if violations:
        print("scope-gate FAILED:")
        for v in violations:
            print(f"  {v}")
        return 1
    print("scope-gate ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
