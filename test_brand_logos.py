import tempfile
import unittest
from pathlib import Path

from PIL import Image

from catalog_core import (
    ProductJob,
    assign_brand_logos,
    brand_logo_key,
    enrich_prompt,
    index_logo_folder,
)
from main import apply_logo_to_image


def make_image(path: Path, color=(255, 255, 255, 255), size=(200, 60)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGBA", size, color)
    (image.convert("RGB") if path.suffix.lower() in {".jpg", ".jpeg"} else image).save(path)
    return path


class BrandLogoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.logos = self.root / "logos"
        self.product = make_image(self.root / "fotos" / "100-9901.png")

    def tearDown(self):
        self.temp.cleanup()

    def job(self, brand: str | None) -> ProductJob:
        metadata = {"producto": "Canasta"}
        if brand is not None:
            metadata["marca"] = brand
        return ProductJob(key="100-9901", images=[self.product], metadata=metadata)

    def test_brand_key_ignores_case_accents_spaces_and_extension(self):
        self.assertEqual(brand_logo_key("FINECASA"), brand_logo_key("finecasa.png"))
        self.assertEqual(brand_logo_key("Fine Casa"), brand_logo_key("FINE_CASA.jpg"))
        self.assertEqual(brand_logo_key("Muñeca Ñandú"), brand_logo_key("muneca nandu.PNG"))

    def test_marca_column_picks_matching_logo_file(self):
        finecasa = make_image(self.logos / "FINECASA.png")
        make_image(self.logos / "TONKA.png")
        jobs = [self.job("Finecasa")]
        assign_brand_logos(jobs, self.logos)
        self.assertEqual(jobs[0].logo_path, finecasa)
        self.assertIn("FINECASA.png", jobs[0].logo_source)

    def test_marca_value_with_extension_and_png_preferred(self):
        png = make_image(self.logos / "FINECASA.png")
        make_image(self.logos / "FINECASA.jpg")
        self.assertEqual(index_logo_folder(self.logos)[brand_logo_key("FINECASA")], png)
        jobs = [self.job("FINECASA.png")]
        assign_brand_logos(jobs, self.logos)
        self.assertEqual(jobs[0].logo_path, png)

    def test_missing_logo_never_invented(self):
        make_image(self.logos / "TONKA.png")
        jobs = [self.job("FINECASA"), self.job(None)]
        assign_brand_logos(jobs, self.logos)
        self.assertIsNone(jobs[0].logo_path)
        self.assertIn("SIN LOGO", jobs[0].logo_source)
        self.assertIsNone(jobs[1].logo_path)
        prompt = enrich_prompt("Crear ficha", jobs[0])
        self.assertNotIn("REGLA PRIORITARIA DE LOGOTIPO", prompt)

    def test_default_logo_used_when_brand_file_missing(self):
        make_image(self.logos / "TONKA.png")
        default = make_image(self.root / "general.png")
        jobs = [self.job("FINECASA")]
        assign_brand_logos(jobs, self.logos, default)
        self.assertEqual(jobs[0].logo_path, default)

    def test_prompt_forbids_ai_logo_and_reserves_zone(self):
        make_image(self.logos / "FINECASA.png")
        jobs = [self.job("FINECASA")]
        assign_brand_logos(jobs, self.logos, position="Recuadro de marca (superior izquierda)")
        prompt = enrich_prompt("Crear ficha", jobs[0])
        self.assertIn("REGLA PRIORITARIA DE LOGOTIPO", prompt)
        self.assertIn("NO dibujes", prompt)
        self.assertIn("esquina superior izquierda", prompt)
        # The ITEM rule must still be the last block of the prompt.
        self.assertTrue(prompt.index("REGLA PRIORITARIA DE LOGOTIPO") < prompt.index("ITEM_REAL:"))

    def test_brand_box_places_exact_logo_top_left(self):
        output = self.root / "salida.png"
        Image.new("RGB", (1080, 1080), (200, 180, 150)).save(output)
        logo = make_image(self.logos / "FINECASA.png", color=(0, 0, 0, 255), size=(400, 120))
        apply_logo_to_image(output, logo, "Recuadro de marca (superior izquierda)", 20)
        with Image.open(output) as result:
            self.assertEqual(result.size, (1080, 1080))
            self.assertEqual(result.convert("RGB").getpixel((60, 60)), (0, 0, 0))
            self.assertEqual(result.convert("RGB").getpixel((900, 900)), (200, 180, 150))

    def test_transparent_logo_has_no_box_behind_it(self):
        output = self.root / "salida.png"
        Image.new("RGB", (1080, 1080), (200, 180, 150)).save(output)
        logo_image = Image.new("RGBA", (400, 120), (0, 0, 0, 0))
        logo_image.paste((20, 20, 20, 255), (150, 40, 250, 80))  # only the "letters" are opaque
        logo = self.logos / "FINECASA.png"
        logo.parent.mkdir(parents=True, exist_ok=True)
        logo_image.save(logo)
        apply_logo_to_image(output, logo, "Recuadro de marca (superior izquierda)", 25)
        with Image.open(output) as result:
            rgb = result.convert("RGB")
            # Corners of the logo area keep the photo background: no white or dark panel.
            for point in ((30, 30), (45, 45), (300, 45), (45, 100)):
                self.assertEqual(rgb.getpixel(point), (200, 180, 150), point)
            # The opaque strokes of the logo are still drawn.
            dark = sum(1 for x in range(0, 400) for y in range(0, 200) if rgb.getpixel((x, y)) == (20, 20, 20))
            self.assertGreater(dark, 100)


if __name__ == "__main__":
    unittest.main()
