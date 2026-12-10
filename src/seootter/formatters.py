"""Token-efficient compact column/row and TSV formatters for AI agents and CLI pipelines."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any


def compact_table(
    items: Sequence[Any], columns: Sequence[str]
) -> dict[str, Any]:
    """Convert a list of dicts or Pydantic models into token-efficient `{columns, rows}`."""
    rows: list[list[Any]] = []
    for item in items:
        data = item.model_dump() if hasattr(item, "model_dump") else dict(item)
        rows.append([data.get(col) for col in columns])
    return {"columns": list(columns), "rows": rows, "row_count": len(rows)}


def format_tsv(columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """Render columns + rows as ultra-compact TSV (typically 60%+ fewer tokens than JSON)."""
    lines = ["\t".join(str(c) for c in columns)]
    for row in rows:
        lines.append("\t".join("" if v is None else str(v).replace("\t", " ").replace("\n", " ") for v in row))
    return "\n".join(lines)


def dumps_compact_json(payload: Any) -> str:
    """Emit minified UTF-8 JSON without redundant whitespace."""
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump(exclude_none=True)
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
