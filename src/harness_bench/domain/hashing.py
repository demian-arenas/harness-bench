"""Canonical JSON serialization, SHA-256 helpers, and micro-USD formatting."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

MICRO_USD_PER_USD = 1_000_000


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not canonically JSON-serializable")


def canonical_json(obj: Any) -> str:
    """Serialize obj to deterministic, ASCII-only, compact JSON."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=_json_default
    )


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hex SHA-256 digest of data."""
    return hashlib.sha256(data).hexdigest()


def sha256_canonical(obj: Any) -> str:
    """Return SHA-256 digest of the canonical JSON representation of obj."""
    return sha256_bytes(canonical_json(obj).encode("utf-8"))


def micro_to_usd(micro: int) -> Decimal:
    """Convert integer micro-USD to exact Decimal USD."""
    return Decimal(micro) / Decimal(MICRO_USD_PER_USD)


def format_usd(micro: int, places: int = 2) -> str:
    """Format integer micro-USD as a fixed-decimal USD string."""
    value = micro_to_usd(micro)
    return f"{value:.{places}f}"
