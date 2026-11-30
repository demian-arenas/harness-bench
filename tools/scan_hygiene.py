#!/usr/bin/env python3
"""Secret, private-IP, and local-path hygiene scanner for harness-bench.

Scans working-tree files (and optionally git commit messages and added diff
lines) for accidentally committed secrets, private IPv4/CGNAT addresses,
local filesystem paths, and webhook URLs.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".hypothesis",
    ".runs",
    "dist",
    "build",
}

SKIP_FILES = {
    "uv.lock",
}

BINARY_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".pdf",
    ".sqlite",
    ".sqlite3",
    ".whl",
    ".zip",
    ".gz",
    ".tar",
}

REGEX_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private-ipv4-10",
        re.compile(r"\b10(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){3}\b"),
    ),
    (
        "private-ipv4-172",
        re.compile(r"\b172\.(?:1[6-9]|2\d|3[01])(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){2}\b"),
    ),
    (
        "private-ipv4-192-168",
        re.compile(r"\b192\.168(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){2}\b"),
    ),
    (
        "cgnat-ipv4-100-64",
        re.compile(
            r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.(?:25[0-5]|2[0-4]\d|1?\d?\d)){2}\b"
        ),
    ),
    (
        "private-fs-path",
        re.compile(r"(?:^|[\s'\"`(])(?:/srv/|/Users/|/home/|/root/)[A-Za-z0-9._/-]+"),
    ),
    (
        "api-key-sk",
        re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}\b"),
    ),
    (
        "github-token",
        re.compile(
            r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
        ),
    ),
    (
        "slack-token",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"),
    ),
    (
        "aws-access-key",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ),
    (
        "private-key-header",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    (
        "bearer-token",
        re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}\b"),
    ),
    (
        "webhook-url",
        re.compile(
            r"https?://(?:discord\.com/api/webhooks|hooks\.slack\.com|ntfy\.sh)/",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class Finding:
    source: str
    line: int
    rule: str
    snippet: str


def scan_text(text: str, *, source: str) -> list[Finding]:
    """Scan a text document and return all hygiene findings."""
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in REGEX_RULES:
            if pattern.search(line):
                findings.append(
                    Finding(
                        source=source,
                        line=lineno,
                        rule=rule_name,
                        snippet=line.strip()[:100],
                    )
                )
    return findings


def iter_repo_files(root: Path) -> list[Path]:
    """Yield all scannable text files under root."""
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        if path.name in SKIP_FILES:
            continue
        if path.suffix.lower() in BINARY_EXTENSIONS:
            continue
        files.append(path)
    return files


def scan_directory(root: Path) -> list[Finding]:
    """Scan all eligible files in root."""
    findings: list[Finding] = []
    for path in iter_repo_files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(root).as_posix()
        findings.extend(scan_text(text, source=rel))
    return findings


def scan_git_history(root: Path) -> list[Finding]:
    """Scan all git commit messages and added diff lines across git history."""
    findings: list[Finding] = []
    proc = subprocess.run(
        ["git", "-C", str(root), "log", "--all", "--format=COMMIT:%H%nMSG:%s%n%b%nENDMSG", "-p"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return [Finding(source="<git>", line=0, rule="git-log-failed", snippet=proc.stderr[:100])]

    current_commit = "unknown"
    in_msg = False
    for lineno, line in enumerate(proc.stdout.splitlines(), start=1):
        if line.startswith("COMMIT:"):
            current_commit = line[7:15]
            in_msg = False
        elif line.startswith("MSG:"):
            in_msg = True
            for f in scan_text(line[4:], source=f"git-msg:{current_commit}"):
                findings.append(
                    Finding(source=f.source, line=lineno, rule=f.rule, snippet=f.snippet)
                )
        elif line == "ENDMSG":
            in_msg = False
        elif in_msg:
            for f in scan_text(line, source=f"git-msg:{current_commit}"):
                findings.append(
                    Finding(source=f.source, line=lineno, rule=f.rule, snippet=f.snippet)
                )
        elif line.startswith("+") and not line.startswith("+++"):
            for f in scan_text(line[1:], source=f"git:{current_commit}"):
                findings.append(
                    Finding(source=f.source, line=lineno, rule=f.rule, snippet=f.snippet)
                )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan repository for secrets and private paths.")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root to scan.",
    )
    parser.add_argument(
        "--git-history",
        action="store_true",
        help="Also scan git commit messages and diff history.",
    )
    args = parser.parse_args(argv)

    findings = scan_directory(args.root)
    if args.git_history:
        findings.extend(scan_git_history(args.root))

    if findings:
        for finding in findings:
            print(f"[HYGIENE] {finding.source}:{finding.line} ({finding.rule}): {finding.snippet}")
        print(f"Hygiene check FAILED: {len(findings)} finding(s).")
        return 1

    print(f"Hygiene check PASSED: 0 findings across {len(iter_repo_files(args.root))} files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
