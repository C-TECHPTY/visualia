import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import reducir_motor as motor
from reducir_motor import Ajustes


def ruido(size=(900, 700), mode="RGB"):
    return Image.frombytes(mode, size, os.urandom(size[0] * size[1] * len(mode)))


class ReducirTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name) / "fotos"
        self.out = Path(temp.name) / "out"
        self.base.mkdir()

    def correr(self, ajustes=Ajustes(max_mb=0.1), salida="out", **k):
        archivos = motor.listar(self.base, True)
        return motor.procesar(archivos, self.base, self.out if salida == "out" else salida, ajustes, **k)

    def test_reaches_target_keeps_name_and_ratio(self):
        ruido().save(self.base / "173-029.jpg", quality=98)
        r, = self.correr()
        self.assertEqual(r.salida.name, "173-029.jpg")
        self.assertLessEqual(r.salida.stat().st_size, 0.1 * 1024 * 1024)
        with Image.open(r.salida) as im:
            w, h = im.size
        self.assertAlmostEqual(w / h, 900 / 700, places=1)

    def test_without_shrinking_dimensions_warns(self):
        ruido().save(self.base / "a.jpg", quality=98)
        r, = self.correr(Ajustes(max_mb=0.05, achicar_si_falta=False))
        self.assertEqual(r.dim_despues, (900, 700))
        self.assertIn("No alcanzó", r.aviso)

    def test_small_photo_is_copied_untouched(self):
        Image.new("RGB", (50, 50), "red").save(self.base / "a.jpg")
        r, = self.correr()
        self.assertEqual(r.estado, motor.CUMPLE)
        self.assertEqual(r.salida.read_bytes(), (self.base / "a.jpg").read_bytes())

    def test_never_heavier_than_original(self):
        ruido().save(self.base / "a.jpg", quality=40)
        r, = self.correr(Ajustes(modo=motor.CALIDAD, calidad=95))
        self.assertEqual(r.estado, motor.SIN_MEJORA)
        self.assertEqual(r.salida.stat().st_size, r.antes)

    def test_png_becomes_jpg_unless_transparent(self):
        ruido().save(self.base / "opaca.png")
        im = ruido((300, 300), "RGBA")
        im.paste((0, 0, 0, 0), (0, 0, 150, 150))
        im.save(self.base / "logo.png")
        rs = {r.origen.name: r for r in self.correr()}
        self.assertEqual(rs["opaca.png"].salida.name, "opaca.jpg")
        self.assertEqual(rs["logo.png"].salida.name, "logo.png")
        with Image.open(rs["logo.png"].salida) as logo:
            self.assertEqual(logo.convert("RGBA").getpixel((0, 0))[3], 0)

    def test_same_name_different_extension_do_not_overwrite(self):
        ruido().save(self.base / "A1.png")
        ruido().save(self.base / "A1.jpg", quality=98)
        for salida in ("out", None):
            with self.subTest(salida=salida):
                rs = self.correr(salida=salida)
                self.assertEqual(len({r.salida for r in rs}), 2)
                self.assertTrue(all(r.salida.is_file() and r.estado != motor.ERROR for r in rs))

    def test_replace_keeps_originals_in_backup(self):
        ruido().save(self.base / "a.jpg", quality=98)
        original = (self.base / "a.jpg").read_bytes()
        r, = self.correr(salida=None)
        self.assertEqual((motor.carpeta_respaldo(self.base) / "a.jpg").read_bytes(), original)
        self.assertLess((self.base / "a.jpg").stat().st_size, len(original))
        self.assertEqual([p.name for p in self.base.iterdir()], ["a.jpg"])

    def test_damaged_photo_does_not_stop_batch(self):
        (self.base / "mala.jpg").write_bytes(b"no es imagen")
        ruido().save(self.base / "ok.jpg", quality=98)
        rs = {r.origen.name: r.estado for r in self.correr()}
        self.assertEqual(rs, {"mala.jpg": motor.ERROR, "ok.jpg": motor.REDUCIDA})
        self.assertFalse((self.out / "mala.jpg").exists())

    def test_rotation_and_max_side(self):
        exif = Image.Exif()
        exif[274] = 6
        ruido((800, 400)).save(self.base / "a.jpg", quality=98, exif=exif)
        r, = self.correr(Ajustes(modo=motor.CALIDAD, lado_max=200, metadatos=True))
        with Image.open(r.salida) as im:
            self.assertEqual(im.size, (100, 200))
            self.assertEqual(im.getexif().get(274, 1), 1)

    def test_subfolders_cancel_and_same_folder(self):
        (self.base / "s").mkdir()
        ruido().save(self.base / "s" / "a.jpg", quality=98)
        self.assertEqual(self.correr(cancelado=lambda: True), [])
        r, = self.correr()
        self.assertEqual(r.salida, self.out / "s" / "a.jpg")
        with self.assertRaises(ValueError):
            self.correr(salida=self.base)

    def test_cmyk_photo_becomes_rgb(self):
        ruido((400, 400), "CMYK").save(self.base / "a.jpg", quality=98)
        r, = self.correr(Ajustes(modo=motor.CALIDAD, calidad=70))
        with Image.open(r.salida) as im:
            self.assertEqual(im.mode, "RGB")


if __name__ == "__main__":
    unittest.main()
