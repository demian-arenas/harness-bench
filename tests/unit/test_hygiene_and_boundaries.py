"""Unit tests for the hygiene scanner and AST boundary checker."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import check_boundaries  # noqa: E402
import scan_hygiene  # noqa: E402


def test_hygiene_passes_on_clean_text() -> None:
    clean = (
        "Paired task-blocked evaluation across 34 public coding benchmarks.\n"
        "API-equivalent cost computed from explicit micro-USD rates.\n"
        "Median wall-clock duration: 5.3 minutes.\n"
    )
    assert scan_hygiene.scan_text(clean, source="sample.md") == []


def test_hygiene_detects_private_ips_paths_secrets_and_webhooks() -> None:
    dirty_samples = [
        ("private-ipv4-10", "connect to " + ".".join(["10", "20", "30", "40"])),
        ("private-ipv4-192-168", "host " + ".".join(["192", "168", "1", "50"])),
        ("cgnat-ipv4-100-64", "peer " + ".".join(["100", "88", "12", "5"])),
        ("private-fs-path", "read " + "/".join(["", "Users", "alice", "secret.txt"])),
        ("private-fs-path", "mount " + "/".join(["", "srv", "internal", "data"])),
        ("api-key-sk", "token = " + "-".join(["sk", "proj", "abcdefghijklmnop123456"])),
        ("github-token", "_".join(["ghp", "1234567890abcdefghij123456"])),
        (
            "webhook-url",
            "https://" + "/".join(["hooks.slack.com", "services", "T00", "B00", "XXX"]),
        ),
    ]
    for expected_rule, line in dirty_samples:
        findings = scan_hygiene.scan_text(line, source="dirty.txt")
        rules = {f.rule for f in findings}
        assert expected_rule in rules, f"Expected {expected_rule} in {rules} for {line!r}"


def test_hygiene_git_history_scans_commit_messages(tmp_path: Path) -> None:
    subprocess.run(["git", "-C", str(tmp_path), "init", "-b", "main"], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.email", "t@example.com"], check=True
    )
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Tester"], check=True)
    (tmp_path / "ok.txt").write_text("clean content\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "ok.txt"], check=True)
    bad_msg = "leak " + ".".join(["10", "0", "0", "9"])
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", bad_msg], check=True)

    findings = scan_hygiene.scan_git_history(tmp_path)
    assert any(f.source.startswith("git-msg:") and f.rule == "private-ipv4-10" for f in findings)


def test_boundary_checker_catches_illegal_import(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "harness_bench"
    (pkg / "domain").mkdir(parents=True)
    (pkg / "ledger").mkdir(parents=True)
    (pkg / "domain" / "bad.py").write_text(
        "from harness_bench.ledger import store\n",
        encoding="utf-8",
    )
    (pkg / "domain" / "bad_rel.py").write_text(
        "from .. import ledger\n",
        encoding="utf-8",
    )
    errors = check_boundaries.check_boundaries(tmp_path / "src")
    assert len(errors) == 2
    assert all("layer 'domain' cannot import 'ledger'" in e for e in errors)


def test_boundary_checker_passes_on_repo() -> None:
    assert check_boundaries.check_boundaries(ROOT / "src") == []
