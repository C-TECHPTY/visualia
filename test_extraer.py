import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook
from PIL import Image

import extraer_motor as motor
from catalog_core import ITEM_PHOTOS_GROUPING, build_product_jobs
from product_sources import load_product_source


class ExtraerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src, self.out = self.root / "servidor", self.root / "dest" / "lista"

    def photo(self, name, color="red"):
        path = self.src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (20, 20), color).save(path)
        return path

    def run_all(self, items, all_photos=False, by_folder=False):
        found = motor.buscar(items, motor.indexar(self.src, excluir=self.out), all_photos)
        motor.copiar(found, self.out, by_folder)
        return found

    def excel(self, *rows, name="p.xlsx"):
        book = Workbook()
        for row in rows:
            book.active.append(row)
        path = self.root / name
        book.save(path)
        return path

    def test_reads_items_under_a_title_and_numbers_without_decimals(self):
        path = self.excel(["LISTA DE PRECIOS"], [], ["Precio", "Referencia"], [1, 465733], [2, "100-9729 "],
                          [3, "100-9729"], [4, None])
        self.assertEqual(motor.leer_items(path)[0], ["465733", "100-9729"])

    def test_item_column_wins_over_reference(self):
        self.assertEqual(motor.leer_items(self.excel(["Referencia", "ITEM"], ["X", "A-1"]))[0], ["A-1"])

    def test_old_exports(self):
        html = "<table><tr><th>Item</th></tr><tr><td>173-029 TAUPE</td></tr></table>"
        for name, data in (("h.xls", html.encode("utf-16")), ("t.xls", "Item\tP\nA-1\t2\n".encode("utf-16")),
                           ("c.csv", "P;ITEM\n1,5;A-1\n".encode("cp1252"))):
            with self.subTest(name=name):
                (self.root / name).write_bytes(data)
                self.assertEqual(motor.leer_items(self.root / name)[0], ["173-029 TAUPE" if name == "h.xls" else "A-1"])
        (self.root / "x.csv").write_text("a,b\n1,2\n")
        with self.assertRaises(ValueError):
            motor.leer_items(self.root / "x.csv")

    def test_finds_same_item_written_differently_and_saves_item_name(self):
        self.photo("sub/173-029-taupe.JPG")
        self.photo("12-34.png")
        found = self.run_all(["173-029 TAUPE", "12/34", "NO-HAY"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()),
                         ["12-34.png", "173-029-TAUPE.jpg", motor.REPORTE])
        self.assertEqual([len(r.copiadas) for r in found], [1, 1, 0])
        rows = list(load_workbook(self.out / motor.REPORTE).active.values)
        self.assertEqual(rows[1][0], "NO-HAY")

    def test_all_photos_never_mix_items(self):
        for name in ("DX191.jpg", "DX191_01.jpg", "DX191 (2).jpg", "DX191-frente.jpg", "DX191-1.jpg", "DX191-10.jpg",
                     "DX191_ETIQUETA.jpg", "otra/DX191_01.jpg"):
            self.photo(name)
        one, all_photos = (motor.buscar(["DX191", "DX191-1"], motor.indexar(self.src), a) for a in (False, True))
        self.assertEqual([[f.name for f in r.fotos] for r in one], [["DX191.jpg"], ["DX191-1.jpg"]])
        self.assertEqual({f.name for f in all_photos[0].fotos},
                         {"DX191.jpg", "DX191_01.jpg", "DX191 (2).jpg", "DX191-frente.jpg"})
        self.assertEqual([f.name for f in all_photos[1].fotos], ["DX191-1.jpg"])

    def test_missing_item_suggests_similar_and_reports_duplicates(self):
        self.photo("173-029-TAUPE.jpg")
        self.photo("a/B-1.jpg"), self.photo("b/B-1.jpg")
        missing, repeated = motor.buscar(["173-029", "B-1"], motor.indexar(self.src), False)
        self.assertEqual((missing.fotos, missing.parecidas), ([], ["173-029-TAUPE.jpg"]))
        self.assertIn("2 fotos", repeated.aviso)

    def test_repeat_does_not_duplicate_and_sets_aside_old(self):
        original = self.photo("A-1.jpg")
        self.photo("B-1.jpg")
        self.run_all(["A-1", "B-1"])
        found = self.run_all(["A-1"])
        old = motor.sobrantes(found, self.out)
        self.assertEqual([p.name for p in old], ["B-1.jpg"])
        motor.apartar(old, self.out)
        self.assertEqual([p.name for p in self.out.iterdir()], ["A-1.jpg"])
        self.assertTrue((motor.derivadas(self.out)[0] / "B-1.jpg").is_file())
        self.assertTrue(original.is_file())

    def test_results_inside_the_source_are_not_photos(self):
        self.photo("A-1.jpg")
        self.photo(".AppleDouble/A-2.jpg")
        self.out = self.src / "lista"
        self.run_all(["A-1"])
        generated = motor.derivadas(self.out)[1]
        generated.mkdir()
        Image.new("RGB", (9, 9)).save(generated / "A-1.png")
        self.assertEqual(motor.indexar(self.src, excluir=self.out), [str(self.src / "A-1.jpg")])

    def test_extracted_photos_load_in_visualia(self):
        for name in ("173-029-TAUPE.jpg", "173-029-TAUPE_01.jpg", "AB_12.jpg"):
            self.photo(name)
        source = self.excel(["ITEM", "MARCA"], ["173-029 TAUPE", "RODEO"], ["AB_12", "OTRA"])
        for by_folder, grouping in ((False, ITEM_PHOTOS_GROUPING), (True, "Por subcarpeta")):
            with self.subTest(by_folder=by_folder):
                self.out = self.root / f"o{by_folder}"
                self.run_all(motor.leer_items(source)[0], True, by_folder)
                jobs = build_product_jobs(self.out, grouping, source)
                self.assertEqual([(len(j.images), j.metadata.get("marca")) for j in jobs], [(2, "RODEO"), (1, "OTRA")])

    def test_cancel_and_missing_folder(self):
        self.photo("A-1.jpg")
        with self.assertRaises(motor.Cancelado):
            motor.indexar(self.src, cancelado=lambda: True)
        with self.assertRaises(FileNotFoundError):
            motor.indexar(self.root / "nada")

    def test_reference_column_only_identifies_when_alone(self):
        self.assertEqual(set(load_product_source(self.excel(["Referencia", "Marca"], ["A-1", "X"]))), {"a-1"})
        rows = load_product_source(self.excel(["ITEM", "Referencia"], ["A", "R"], ["B", "R"]))
        self.assertEqual(set(rows), {"a", "b"})


if __name__ == "__main__":
    unittest.main()
