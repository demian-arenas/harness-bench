"""OpenAI-compatible HTTP CellRunner wired to BudgetLedger with stdlib .env loading."""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harness_bench.dispatch import CellRunOutcome
from harness_bench.domain import CellSpec, sha256_bytes
from harness_bench.ledger import BudgetLedger, MalformedUsageFencedError

# Upper bound on response bytes read from the gateway; larger bodies are fenced.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


def load_dotenv(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE entries from a .env file without mutating os.environ."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


@dataclass(frozen=True, slots=True)
class OpenAIHttpConfig:
    """Runtime settings for an OpenAI-compatible chat-completions endpoint."""

    base_url: str
    api_key: str
    model: str
    timeout_sec: float = 60.0

    def __post_init__(self) -> None:
        parts = urllib.parse.urlsplit(self.base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(
                f"base_url must be an absolute http:// or https:// URL, got {self.base_url!r}"
            )

    @classmethod
    def from_env(cls, *, dotenv_path: Path | None = None) -> OpenAIHttpConfig:
        file_env = load_dotenv(dotenv_path) if dotenv_path is not None else {}

        def _get(key: str) -> str:
            return os.environ.get(key, file_env.get(key, "")).strip()

        base_url = _get("LLM_BASE_URL").rstrip("/")
        api_key = _get("LLM_API_KEY")
        model = _get("LLM_MODEL")
        if not base_url or not model:
            raise ValueError("LLM_BASE_URL and LLM_MODEL are required in environment or .env")
        return cls(base_url=base_url, api_key=api_key, model=model)


PromptBuilder = Callable[[CellSpec], list[dict[str, str]]]
ResponseGrader = Callable[[CellSpec, str], float]


def _default_prompt_builder(cell: CellSpec) -> list[dict[str, str]]:
    return [
        {
            "role": "user",
            "content": f"Solve task {cell.task_id} under harness {cell.harness} (rep {cell.repetition}).",
        }
    ]


def _extract_response_fields(body: str) -> tuple[dict[str, object], str]:
    """Parse and validate JSON response structure BEFORE settling the ledger."""
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("HTTP response body must be a JSON object")

    usage = data.get("usage")
    if not isinstance(usage, dict):
        raise ValueError("Missing usage object in HTTP response")

    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) == 0:
        raise ValueError("Missing or empty choices array in HTTP response")

    first = choices[0]
    if not isinstance(first, dict):
        raise ValueError("First choice entry must be an object")

    message = first.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("Choice message.content must be a string")

    return usage, message["content"]


class OpenAIHttpRunner:
    """Single-turn stdlib HTTP CellRunner demonstrating live ledger reserve/settle/fence."""

    def __init__(
        self,
        config: OpenAIHttpConfig,
        *,
        grader: ResponseGrader,
        prompt_builder: PromptBuilder = _default_prompt_builder,
    ) -> None:
        self._config = config
        self._grader = grader
        self._prompt_builder = prompt_builder

    def run_cell(
        self,
        *,
        cell: CellSpec,
        attempt: int,
        cell_id: str,
        ledger: BudgetLedger,
    ) -> CellRunOutcome:
        started = time.monotonic()
        # Cap generation on the wire at the same output-token bound the ledger reserves for.
        payload = {
            "model": self._config.model,
            "messages": self._prompt_builder(cell),
            "max_tokens": ledger.policy.pricing.max_output_tokens,
        }
        wire = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        req_id = f"{cell_id}-t00"
        ledger.reserve(
            request_id=req_id,
            cell_id=cell_id,
            wire_sha256=sha256_bytes(wire),
        )

        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"

        http_req = urllib.request.Request(
            f"{self._config.base_url}/chat/completions",
            data=wire,
            headers=headers,
            method="POST",
        )
        settled = False
        try:
            try:
                with urllib.request.urlopen(http_req, timeout=self._config.timeout_sec) as resp:
                    raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    ledger.fence(request_id=req_id, reason="response_too_large")
                    settled = True
                    return CellRunOutcome(
                        status="infra_invalid",
                        reward=None,
                        duration_sec=round(time.monotonic() - started, 3),
                        reason="gateway_response_too_large",
                    )
                body = raw.decode("utf-8")
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                TimeoutError,
                OSError,
                UnicodeDecodeError,
            ) as exc:
                ledger.fence(request_id=req_id, reason=f"http_error:{type(exc).__name__}")
                settled = True
                return CellRunOutcome(
                    status="infra_invalid",
                    reward=None,
                    duration_sec=round(time.monotonic() - started, 3),
                    reason="gateway_transport_error",
                )

            # Parse and validate full response structure BEFORE calling ledger.settle()
            # so malformed payloads always fence cleanly and never call fence() post-settle.
            try:
                usage, content = _extract_response_fields(body)
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                ledger.fence(request_id=req_id, reason=f"malformed_response:{type(exc).__name__}")
                settled = True
                return CellRunOutcome(
                    status="infra_invalid",
                    reward=None,
                    duration_sec=round(time.monotonic() - started, 3),
                    reason="gateway_malformed_response",
                )

            try:
                ledger.settle(request_id=req_id, raw_usage=usage)
                settled = True
            except MalformedUsageFencedError:
                settled = True
                return CellRunOutcome(
                    status="infra_invalid",
                    reward=None,
                    duration_sec=round(time.monotonic() - started, 3),
                    reason="gateway_accounting_error",
                )
        except Exception as exc:
            if not settled:
                ledger.fence_cell_reserved(cell_id, reason=f"runner_error:{type(exc).__name__}")
            raise

        try:
            reward = float(self._grader(cell, content))
            if not (0.0 <= reward <= 1.0):
                raise ValueError(f"Grader reward out of [0, 1]: {reward}")
        except Exception:
            return CellRunOutcome(
                status="infra_invalid",
                reward=None,
                duration_sec=round(time.monotonic() - started, 3),
                reason="grader_error",
            )

        return CellRunOutcome(
            status="scored",
            reward=reward,
            duration_sec=round(time.monotonic() - started, 3),
            reason="completed",
        )
