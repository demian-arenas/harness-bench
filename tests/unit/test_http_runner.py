"""Unit tests for OpenAIHttpRunner against a local mock HTTP server."""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from harness_bench.dispatch import AttemptStore, run_campaign
from harness_bench.domain import BudgetPolicy
from harness_bench.ledger import BudgetLedger
from harness_bench.runners import OpenAIHttpConfig, OpenAIHttpRunner, openai_http
from harness_bench.schedule import build_sealed_schedule


def _start_mock_server(
    responses: list[tuple[int, dict[str, Any] | str]],
    captured: list[bytes] | None = None,
) -> tuple[ThreadingHTTPServer, str]:
    queue = list(responses)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            request_body = self.rfile.read(length)
            if captured is not None:
                captured.append(request_body)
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
    host = str(server.server_address[0])
    port = int(server.server_address[1])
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


def test_openai_http_config_from_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1/")
    monkeypatch.setenv("LLM_API_KEY", "dummy")
    monkeypatch.setenv("LLM_MODEL", "gpt-6.1-terra")
    cfg = OpenAIHttpConfig.from_env()
    assert cfg.base_url == "http://127.0.0.1:8080/v1"
    assert cfg.model == "gpt-6.1-terra"

    # Also verify .env fallback works without overriding explicit environment variables.
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        'LLM_BASE_URL="http://127.0.0.1:9000/v1/"\n'
        "LLM_API_KEY='dotenv-key'\n"
        "LLM_MODEL=gpt-6.1-terra\n",
        encoding="utf-8",
    )
    cfg2 = OpenAIHttpConfig.from_env(dotenv_path=dotenv)
    assert cfg2.base_url == "http://127.0.0.1:9000/v1"
    assert cfg2.api_key == "dotenv-key"
    assert cfg2.model == "gpt-6.1-terra"


def test_openai_http_runner_fences_malformed_payloads_before_settlement(tmp_path: Path) -> None:
    valid_usage = {
        "prompt_tokens": 500,
        "completion_tokens": 20,
        "total_tokens": 520,
    }
    server, base_url = _start_mock_server(
        [
            # Valid usage but malformed choices (missing message.content) -> must fence cleanly
            (200, {"choices": [{"delta": {"content": "stream"}}], "usage": valid_usage}),
            # Non-dict JSON body -> must fence cleanly
            (200, "[]"),
            # Empty choices list -> must fence cleanly
            (200, {"choices": [], "usage": valid_usage}),
            # Valid payload, but grader returns out-of-range reward -> settled, cell infra_invalid
            (200, {"choices": [{"message": {"content": "BAD_GRADE"}}], "usage": valid_usage}),
        ]
    )
    try:
        policy = BudgetPolicy(
            limit_micro=30_000_000, budget_guard_micro=2_000_000, request_limit=20
        )
        sched = build_sealed_schedule(
            tasks=["t1", "t2", "t3", "t4"],
            harnesses=["http-agent"],
            repetitions=1,
            seed=12,
        )
        runner = OpenAIHttpRunner(
            OpenAIHttpConfig(base_url=base_url, api_key="test-token", model="gpt-6.1-terra"),
            grader=lambda _cell, text: 2.5 if "BAD_GRADE" in text else 1.0,
        )
        result = run_campaign(
            tmp_path / "malformed",
            schedule=sched,
            policy=policy,
            runner=runner,
            max_attempts=1,
            infra_streak_limit=10,
        )
        assert result.stop_reason == "incomplete"
        assert result.scored_cells == 0
        assert result.infra_invalid_count == 4
        snap = BudgetLedger(tmp_path / "malformed" / "budget.sqlite", policy).snapshot()
        assert snap.fenced_count == 3
        assert snap.settled_count == 1
        assert snap.reserved_count == 0
    finally:
        server.shutdown()
        server.server_close()


def test_openai_http_runner_fences_truncated_chunked_and_invalid_utf8(tmp_path: Path) -> None:
    """Raw TCP payloads causing IncompleteRead and UnicodeDecodeError must fence cleanly."""
    raw_responses = [
        # Truncated chunked response -> raises http.client.IncompleteRead
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: application/json\r\n\r\n50\r\nhello",
        # Invalid UTF-8 bytes -> raises UnicodeDecodeError
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nContent-Type: application/json\r\n\r\n\xff\xfe\xfd\xfc",
    ]
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]

    def _serve() -> None:
        for payload in raw_responses:
            conn, _ = srv.accept()
            try:
                _ = conn.recv(4096)
                conn.sendall(payload)
            finally:
                conn.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    try:
        policy = BudgetPolicy(
            limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=20
        )
        sched = build_sealed_schedule(
            tasks=["t-trunc", "t-utf8"], harnesses=["http-agent"], repetitions=1, seed=13
        )
        runner = OpenAIHttpRunner(
            OpenAIHttpConfig(
                base_url=f"http://127.0.0.1:{port}",
                api_key="test-token",
                model="gpt-6.1-terra",
                timeout_sec=5.0,
            ),
            grader=lambda _cell, _text: 1.0,
        )
        result = run_campaign(
            tmp_path / "truncated",
            schedule=sched,
            policy=policy,
            runner=runner,
            max_attempts=1,
            infra_streak_limit=10,
        )
        assert result.stop_reason == "incomplete"
        assert result.scored_cells == 0
        assert result.infra_invalid_count == 2
        snap = BudgetLedger(tmp_path / "truncated" / "budget.sqlite", policy).snapshot()
        assert snap.fenced_count == 2
        assert snap.reserved_count == 0
        assert snap.settled_count == 0
    finally:
        t.join(timeout=5.0)
        srv.close()


@pytest.mark.parametrize(
    "base_url", ["file:///etc/passwd", "ftp://example.test/v1", "localhost:8080/v1", "http://"]
)
def test_openai_http_config_rejects_non_http_base_url(base_url: str) -> None:
    with pytest.raises(ValueError, match="http:// or https://"):
        OpenAIHttpConfig(base_url=base_url, api_key="k", model="gpt-6.1-terra")


def test_openai_http_runner_sends_max_tokens_and_bounds_response_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    valid = {
        "choices": [{"message": {"content": "PASS_TOKEN"}}],
        "usage": {"prompt_tokens": 500, "completion_tokens": 20, "total_tokens": 520},
    }
    captured: list[bytes] = []
    server, base_url = _start_mock_server([(200, valid)], captured)
    try:
        policy = BudgetPolicy(
            limit_micro=20_000_000, budget_guard_micro=2_000_000, request_limit=20
        )
        # Oversized body: anything beyond the cap must fence, never settle or be parsed.
        monkeypatch.setattr(openai_http, "MAX_RESPONSE_BYTES", len(json.dumps(valid)) - 1)
        sched = build_sealed_schedule(
            tasks=["t1"], harnesses=["http-agent"], repetitions=1, seed=21
        )
        runner = OpenAIHttpRunner(
            OpenAIHttpConfig(base_url=base_url, api_key="test-token", model="gpt-6.1-terra"),
            grader=lambda _cell, _text: 1.0,
        )
        result = run_campaign(
            tmp_path / "big", schedule=sched, policy=policy, runner=runner, max_attempts=1
        )
        assert result.scored_cells == 0
        assert result.infra_invalid_count == 1

        ledger = BudgetLedger(tmp_path / "big" / "budget.sqlite", policy)
        snap = ledger.snapshot()
        assert (snap.fenced_count, snap.settled_count, snap.reserved_count) == (1, 0, 0)
        row = AttemptStore.read_attempts_readonly(tmp_path / "big" / "dispatch.sqlite", sched)[0]
        assert row.reason == "gateway_response_too_large"
        req = ledger.get_request(f"{row.cell_id}-t00")
        assert req is not None and req.fence_reason == "response_too_large"

        # The wire request caps generation at the ledger's reserved output-token bound.
        assert len(captured) == 1
        sent = json.loads(captured[0])
        assert sent["max_tokens"] == policy.pricing.max_output_tokens
    finally:
        server.shutdown()
        server.server_close()
