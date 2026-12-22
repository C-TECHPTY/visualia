import base64
import csv
import io
import queue
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import main
from catalog_core import build_product_jobs
from usage_tracker import UsageLedger, UsageRecord, record_from_response

MODEL = "gpt-image-2.5-sunburst"


def response(text=1000, image=2000, output=4000):
    buffer = io.BytesIO()
    Image.effect_noise((64, 64), 80).convert("RGB").save(buffer, "PNG")
    return SimpleNamespace(
        data=[SimpleNamespace(b64_json=base64.b64encode(buffer.getvalue()).decode())],
        usage=SimpleNamespace(input_tokens=text + image, output_tokens=output,
                              input_tokens_details=SimpleNamespace(text_tokens=text, image_tokens=image)),
    )


class UsageTests(unittest.TestCase):
    def test_cost_uses_reported_tokens_and_official_rates(self):
        for model in (MODEL, MODEL + "-2026-09-08", "gpt-image-2-2026-04-21"):
            record = record_from_response(response(), "A", model, "high", "1024x1024")
            # 1000 x $5 + 2000 x $8 + 4000 x $30, per million tokens.
            self.assertAlmostEqual(record.cost_usd, 0.141)

    def test_unknown_price_or_missing_usage_is_never_invented(self):
        record = record_from_response(response(), "A", "gpt-image-1", "high", "1024x1024")
        self.assertIsNone(record.cost_usd)
        self.assertEqual((record.input_tokens, record.output_tokens), (3000, 4000))
        self.assertIsNone(record_from_response(SimpleNamespace(), "A", MODEL, "low", "x").cost_usd)

    def test_ledger_persists_skips_damaged_lines_and_groups_by_utc_period(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sub" / "consumo.jsonl"
            ledger = UsageLedger(path)
            for stamp, cost in (("2026-12-22T01:00:00+00:00", 0.1), ("2026-12-02T01:00:00+00:00", 0.2),
                                ("2026-11-30T23:00:00+00:00", 0.4)):
                ledger.add(UsageRecord(stamp, "A", MODEL, "high", "1024x1024", cost_usd=cost))
            with path.open("a", encoding="utf-8") as handle:
                handle.write('{"timestamp": "dañado\n[]\n')
            periods = UsageLedger(path).periods(datetime(2026, 12, 22, 12, tzinfo=timezone.utc))
            self.assertAlmostEqual(periods["today"]["cost"], 0.1)
            self.assertAlmostEqual(periods["month"]["cost"], 0.3)
            self.assertAlmostEqual(periods["total"]["cost"], 0.7)
            self.assertAlmostEqual(ledger.average_cost(MODEL, "high", "1024x1024"), 0.7 / 3)
            self.assertIsNone(ledger.average_cost(MODEL, "low", "1024x1024"))

    def test_paid_retry_is_counted_twice_in_events_and_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "in").mkdir()
            Image.new("RGB", (64, 64), "red").save(root / "in" / "A1.png")
            client = Mock()
            client.images.edit.side_effect = lambda **_: response()
            events, real_save, calls = queue.Queue(), main.save_final_image, []

            def fail_once(*args, **kwargs):
                calls.append(1)
                if len(calls) == 1:
                    raise OSError("disco ocupado")
                return real_save(*args, **kwargs)

            with patch.object(main, "OpenAI", return_value=client), \
                    patch.object(main, "load_settings", return_value=("test", MODEL, 0.06)), \
                    patch.object(main, "save_final_image", side_effect=fail_once):
                main.process_catalog_jobs(
                    build_product_jobs(root / "in"), root / "out", "x", "1024x1024", "high", False, False,
                    "Imagen IA", False, False, False, 1, events, threading.Event(), 0.06)
            usages = [event for event in events.queue if event[0] == "usage"]
            self.assertEqual(len(usages), 2)
            report = next(event[1] for event in events.queue if event[0] == "report")
            with report.open(encoding="utf-8-sig") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row["status"], "OK")
            self.assertAlmostEqual(float(row["real_cost_usd"]), 0.282)
            self.assertEqual((row["input_tokens"], row["output_tokens"]), ("6000", "8000"))


if __name__ == "__main__":
    unittest.main()
