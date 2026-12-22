import base64
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import fotos_motor as motor
import main
from catalog_core import ITEM_PHOTOS_GROUPING, build_product_jobs


def photo(path: Path, color="red"):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 64), color).save(path)


class PhotoItemTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_numbered_photos_become_one_product_without_labels(self):
        for name in ("100-9901_01.jpg", "100-9901_02.jpg", "100-9901_ETIQUETA.jpg", "100-9901_ETIQUETA_2.jpg",
                     "100-9902_01.jpg"):
            photo(self.root / "in" / name)
        source = self.root / "p.csv"
        source.write_text("ITEM,PRODUCTO\n100-9901,Canasta\n", encoding="utf-8")
        jobs = build_product_jobs(self.root / "in", ITEM_PHOTOS_GROUPING, source)
        self.assertEqual([(j.key, j.item_code, len(j.images)) for j in jobs],
                         [("100-9901", "100-9901", 2), ("100-9902", "100-9902", 1)])
        self.assertEqual(jobs[0].metadata["producto"], "Canasta")

    def test_prompt_prints_item_without_photo_number(self):
        for name in ("100-9901_01.jpg", "100-9901_02.jpg"):
            photo(self.root / "in" / name)
        client = Mock()
        client.images.edit.return_value = SimpleNamespace(data=[SimpleNamespace(
            b64_json=base64.b64encode((self.root / "in" / "100-9901_01.jpg").read_bytes()).decode())])
        events = queue.Queue()
        with patch.object(main, "OpenAI", return_value=client), \
                patch.object(main, "load_settings", return_value=("test", "gpt-image-2", 0.06)):
            main.process_catalog_jobs(
                build_product_jobs(self.root / "in", ITEM_PHOTOS_GROUPING), self.root / "out", "x", "1024x1024",
                "low", False, False, "Imagen IA", False, False, False, 0, events, threading.Event(), 0.06)
        client.images.edit.assert_called_once()
        sent = client.images.edit.call_args.kwargs
        self.assertIn("\nITEM: 100-9901\n", sent["prompt"])
        self.assertNotIn("100-9901_01", sent["prompt"])
        self.assertEqual(len(sent["image"]), 2)
        self.assertEqual(next(e[1].item for e in events.queue if e[0] == "usage"), "100-9901")
        self.assertTrue((self.root / "out" / "100-9901.png").is_file())

    def test_item_with_color_matches_excel_written_with_space(self):
        photo(self.root / "in" / "173-029-TAUPE.jpg")
        source = self.root / "p.csv"
        source.write_text("ITEM,SKU,MARCA\n173-029 TAUPE,173-029-TAUPE,RODEO\n173-029 GREY,,OTRA\n", encoding="utf-8")
        jobs = build_product_jobs(self.root / "in", "Individual", source)
        self.assertEqual(jobs[0].metadata["marca"], "RODEO")
        source.write_text("ITEM,MARCA\n173-029 TAUPE,A\n173-029  TAUPE,B\n", encoding="utf-8")
        self.assertEqual(build_product_jobs(self.root / "in", "Individual", source)[0].metadata, {})

    def test_photos_of_previous_run_are_set_aside_not_deleted(self):
        for name in ("3_UNIDAS/A-1.jpg", "3_UNIDAS/B-2.jpg", "2_POR_ITEM/A-1_01.jpg",
                     "2_POR_ITEM/B-2_01.jpg", "2_POR_ITEM/B-2_ETIQUETA.jpg"):
            photo(self.root / name)
        old = motor.anteriores(str(self.root), {"a-1"})
        self.assertEqual(sorted(f for _, f in old), ["B-2.jpg", "B-2_01.jpg", "B-2_ETIQUETA.jpg"])
        motor.apartar(str(self.root), old)
        self.assertEqual(motor.anteriores(str(self.root), {"A-1"}), [])
        self.assertTrue((self.root / "_trabajo/anteriores/3_UNIDAS/B-2.jpg").is_file())
        self.assertTrue((self.root / "3_UNIDAS/A-1.jpg").is_file())

    def test_label_reading_rules(self):
        line = lambda text: [[[], text, 1.0]]
        self.assertEqual(motor.buscar_item(line("ITEM NO: 100-9729")), "100-9729")
        self.assertEqual(motor.buscar_item(line("Item No.:173-029 TAUPE")), "173-029-TAUPE")
        self.assertEqual(motor.buscar_item(line("ITEMNO:AP-301-003")), "AP-301-003")
        self.assertEqual(motor.buscar_item(line("ITEM NO: L26-BD030T")), "L26-BD030T")
        self.assertEqual(motor.buscar_item(line("ITEM NO-123")), "")
        rows = [{"archivo": str(i), "tipo": t, "leido": r} for i, (t, r) in enumerate(
            (("FOTO", ""), ("ETIQUETA", "A1"), ("FOTO", ""), ("FOTO", ""), ("ETIQUETA", "B2")))]
        motor.agrupar(rows, False)
        self.assertEqual([r["item"] for r in rows], ["A1", "A1", "B2", "B2", "B2"])

    def test_consecutive_labels_with_different_items_are_different_products(self):
        def items(first, *photos):
            rows = [{"archivo": str(i), "tipo": t, "leido": r} for i, (t, r) in enumerate(photos)]
            motor.agrupar(rows, first)
            return [r["item"] for r in rows]
        label = lambda code: ("ETIQUETA", code)
        photo_row = ("FOTO", "")
        self.assertEqual(items(False, photo_row, label("A1"), label(""), label("A1"), label("B2")),
                         ["A1"] * 4 + ["B2"])
        self.assertEqual(items(True, label("A1"), label("B2"), photo_row), ["A1", "B2", "B2"])

    def test_code_without_item_word(self):
        box = lambda x, y, w=300: [[x, y], [x + w, y], [x + w, y + 30], [x, y + 30]]
        bars = [box(870, 886), "453131000839", 1.0]
        read = lambda *extra: motor.buscar_item([*extra, bars, [box(735, 1287), "RODEODEPOTSA", 1.0]])
        self.assertEqual(read([box(897, 695), "AP-300-003", 1.0]), "AP-300-003")
        self.assertEqual(read([box(897, 695), "AP \u2013 300-003", 1.0]), "AP-300-003")
        self.assertEqual(read([box(897, 695), "173-029 TAUPE", 1.0]), "173-029-TAUPE")
        self.assertEqual(read([box(897, 695), "L26-BD030T", 1.0]), "L26-BD030T")
        self.assertEqual(motor.buscar_item([[box(0, 0), "AP-300-003", 1.0]]), "AP-300-003")
        for text in ("2025-10-03", "507-430-1234", "EN-71-3", "Designed in USA", "35-30 cm", "LOT-2025"):
            with self.subTest(text=text):
                self.assertEqual(read([box(897, 695), text, 1.0]), "")
        self.assertEqual(read([box(9000, 9000), "XK9-4410B", 1.0]), "")  # far from the barcode


if __name__ == "__main__":
    unittest.main()
