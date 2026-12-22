"""Real OpenAI consumption: tokens reported by the API priced with the official rates."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path

# USD per 1M tokens (text input, image input, image output), standard processing.
# Source: https://developers.openai.com/api/docs/pricing (checked 2026-12-22).
PRICES_CHECKED = "22/12/2026"
TOKEN_PRICES_USD = {
    "gpt-image-2.5-sunburst": (5.0, 8.0, 30.0),
    "gpt-image-2": (5.0, 8.0, 30.0),
}


@dataclass
class UsageRecord:
    timestamp: str
    item: str
    model: str
    quality: str
    size: str
    text_tokens: int = 0
    image_tokens: int = 0
    output_tokens: int = 0
    # None: the API did not report usage or the model has no verified price.
    cost_usd: float | None = None

    @property
    def input_tokens(self) -> int:
        return self.text_tokens + self.image_tokens

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(self.timestamp)


def token_prices(model: str) -> tuple[float, float, float] | None:
    """Dated snapshots share the price of their model."""
    return TOKEN_PRICES_USD.get(re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model))


def _tokens(source, name: str) -> int | None:
    value = getattr(source, name, None)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def record_from_response(response, item: str, model: str, quality: str, size: str) -> UsageRecord:
    record = UsageRecord(datetime.now(timezone.utc).isoformat(timespec="seconds"), item, model, quality, size)
    usage = getattr(response, "usage", None)
    total_input, output = _tokens(usage, "input_tokens"), _tokens(usage, "output_tokens")
    if total_input is None or output is None:
        return record
    details = getattr(usage, "input_tokens_details", None)
    text, image = _tokens(details, "text_tokens"), _tokens(details, "image_tokens")
    record.output_tokens = output
    if text is None or image is None:
        record.image_tokens = total_input  # Without the breakdown an exact price is not possible.
        return record
    record.text_tokens, record.image_tokens = text, image
    prices = token_prices(model)
    if prices:
        record.cost_usd = (text * prices[0] + image * prices[1] + output * prices[2]) / 1_000_000
    return record


def summarize(records: list[UsageRecord]) -> dict:
    return {
        "images": len(records),
        "cost": sum(record.cost_usd or 0.0 for record in records),
        "input": sum(record.input_tokens for record in records),
        "output": sum(record.output_tokens for record in records),
        "unpriced": sum(record.cost_usd is None for record in records),
    }


class UsageLedger:
    """Append-only history, one JSON line per paid request."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.records: list[UsageRecord] = []
        names = {item.name for item in fields(UsageRecord)}
        if path.is_file():
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    record = UsageRecord(**{key: value for key, value in json.loads(line).items() if key in names})
                    record.when, record.input_tokens + record.output_tokens, float(record.cost_usd or 0)
                    self.records.append(record)
                except (ValueError, TypeError, AttributeError):
                    continue  # A damaged line must not hide the rest of the history.

    def add(self, record: UsageRecord) -> None:
        self.records.append(record)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(asdict(record), ensure_ascii=False) + "\n")

    def periods(self, now: datetime | None = None) -> dict[str, dict]:
        """Today, this month and total. UTC days, like the OpenAI usage page."""
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        dated = [(record.when.astimezone(timezone.utc), record) for record in self.records]
        return {
            "today": summarize([r for when, r in dated if when.date() == now.date()]),
            "month": summarize([r for when, r in dated if (when.year, when.month) == (now.year, now.month)]),
            "total": summarize(self.records),
        }

    def average_cost(self, model: str, quality: str, size: str, last: int = 20) -> float | None:
        costs = [r.cost_usd for r in self.records
                 if (r.model, r.quality, r.size) == (model, quality, size) and r.cost_usd is not None][-last:]
        return sum(costs) / len(costs) if costs else None
