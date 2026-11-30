"""Unit tests for OpenAIHttpRunner against a local mock HTTP server."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from harness_bench.dispatch import run_campaign
from harness_bench.domain import BudgetPolicy
from harness_bench.ledger import BudgetLedger
from harness_bench.runners import OpenAIHttpConfig, OpenAIHttpRunner
from harness_bench.schedule import build_sealed_schedule


def _start_mock_server(
    responses: list[tuple[int, dict[str, Any] | str]],
) -> tuple[ThreadingHTTPServer, str]:
    queue = list(responses)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            status, payload = queue.pop(0)
            body = (
                payload.encode("utf-8")
                if isinstance(payload, str)
                else json.dumps(payload).encode("utf-8")
            )
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}"


def test_openai_http_runner_settles_and_fences_real_http(tmp_path: Path) -> None:
    server, base_url = _start_mock_server(
        [
            (
                200,
                {
                    "choices": [{"message": {"content": "PASS_TOKEN"}}],
                    "usage": {
                        "prompt_tokens": 1200,
                        "completion_tokens": 80,
                        "total_tokens": 1280,
                        "prompt_tokens_details": {"cached_tokens": 1024},
                    },
                },
            ),
            # HTTP 500 -> must fence reservation and return infra_invalid
            (500, {"error": "upstream overloaded"}),
            # Retry attempt 2 succeeds
            (
                200,
                {
                    "choices": [{"message": {"content": "FAIL_TOKEN"}}],
                    "usage": {
                        "prompt_tokens": 1000,
                        "completion_tokens": 50,
                        "total_tokens": 1050,
                    },
                },
            ),
        ]
    )
    try:
        policy = BudgetPolicy(
            limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=20
        )
        sched = build_sealed_schedule(
            tasks=["t1", "t2"], harnesses=["http-agent"], repetitions=1, seed=9
        )
        runner = OpenAIHttpRunner(
            OpenAIHttpConfig(base_url=base_url, api_key="test-token", model="gpt-6.1-terra"),
            grader=lambda _cell, text: 1.0 if "PASS_TOKEN" in text else 0.0,
        )
        result = run_campaign(tmp_path / "live", schedule=sched, policy=policy, runner=runner)
        assert result.stop_reason == "completed"
        assert result.scored_cells == 2
        assert result.infra_invalid_count == 1
        assert result.reconciled_match == 2
        assert result.reconciled_mismatch == 0

        snap = BudgetLedger(tmp_path / "live" / "budget.sqlite", policy).snapshot()
        assert snap.settled_count == 2
        assert snap.fenced_count == 1
        assert snap.fenced_micro == 3_585_000
    finally:
        server.shutdown()
        server.server_close()


def test_openai_http_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1/")
    monkeypatch.setenv("LLM_API_KEY", "dummy")
    monkeypatch.setenv("LLM_MODEL", "gpt-6.1-terra")
    cfg = OpenAIHttpConfig.from_env()
    assert cfg.base_url == "http://127.0.0.1:8080/v1"
    assert cfg.model == "gpt-6.1-terra"
