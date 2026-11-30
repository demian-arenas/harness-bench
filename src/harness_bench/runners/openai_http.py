"""OpenAI-compatible HTTP CellRunner wired to BudgetLedger."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from harness_bench.dispatch import CellRunOutcome
from harness_bench.domain import CellSpec, sha256_bytes
from harness_bench.ledger import BudgetLedger, MalformedUsageFencedError


@dataclass(frozen=True, slots=True)
class OpenAIHttpConfig:
    """Runtime settings for an OpenAI-compatible chat-completions endpoint."""

    base_url: str
    api_key: str
    model: str
    timeout_sec: float = 60.0

    @classmethod
    def from_env(cls) -> OpenAIHttpConfig:
        base_url = os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
        api_key = os.environ.get("LLM_API_KEY", "").strip()
        model = os.environ.get("LLM_MODEL", "").strip()
        if not base_url or not model:
            raise ValueError("LLM_BASE_URL and LLM_MODEL environment variables are required")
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


class OpenAIHttpRunner:
    """Minimal stdlib HTTP CellRunner demonstrating live ledger reserve/settle/fence."""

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
        payload = {
            "model": self._config.model,
            "messages": self._prompt_builder(cell),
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
        try:
            with urllib.request.urlopen(http_req, timeout=self._config.timeout_sec) as resp:
                body = resp.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            ledger.fence(request_id=req_id, reason=f"http_error:{type(exc).__name__}")
            return CellRunOutcome(
                status="infra_invalid",
                reward=None,
                duration_sec=round(time.monotonic() - started, 3),
                reason="gateway_transport_error",
            )

        try:
            data = json.loads(body)
            usage = data.get("usage")
            if not isinstance(usage, dict):
                raise ValueError("Missing usage object in HTTP response")
            ledger.settle(request_id=req_id, raw_usage=usage)
            choices = data.get("choices") or []
            content = str(choices[0]["message"]["content"]) if choices else ""
        except MalformedUsageFencedError:
            return CellRunOutcome(
                status="infra_invalid",
                reward=None,
                duration_sec=round(time.monotonic() - started, 3),
                reason="gateway_accounting_error",
            )
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            ledger.fence(request_id=req_id, reason=f"malformed_response:{type(exc).__name__}")
            return CellRunOutcome(
                status="infra_invalid",
                reward=None,
                duration_sec=round(time.monotonic() - started, 3),
                reason="gateway_truncated_stream",
            )

        reward = float(self._grader(cell, content))
        return CellRunOutcome(
            status="scored",
            reward=reward,
            duration_sec=round(time.monotonic() - started, 3),
            reason="completed",
        )
