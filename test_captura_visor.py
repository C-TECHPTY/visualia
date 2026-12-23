import tkinter as tk, unittest

from PIL import Image

from captura_visor import Tira, Visor, datos_camara


class VisorTest(unittest.TestCase):
    def setUp(self):
        self.r = tk.Tk()
        self.addCleanup(self.r.destroy)
        self.r.geometry("600x400+0+0")

    def visor(self):
        v = Visor(self.r)
        v.pack(fill="both", expand=True)
        self.r.update()
        v.mostrar(Image.new("RGB", (1620, 1080)))
        return v

    def test_zoom_deja_quieto_el_punto_del_raton(self):
        v = self.visor()
        w, h = v._tam()
        self.assertAlmostEqual(v.zoom, min(w / 1620, h / 1080))
        v.real()
        self.assertAlmostEqual(v.zoom, 1)
        punto = lambda x, y: (v.cx + (x - w / 2) / v.zoom, v.cy + (y - h / 2) / v.zoom)
        antes = punto(200, 150)
        v.acercar(2, 200, 150)
        for a, b in zip(antes, punto(200, 150)):
            self.assertAlmostEqual(a, b, places=3)
        for _ in range(20):
            v.acercar(1.25)
        self.assertEqual(v.zoom, 8)
        for _ in range(40):
            v.acercar(0.8)
        self.assertTrue(v.ajustado)

    def test_no_se_sale_de_la_foto(self):
        v = self.visor()
        v.real()
        v.cx = v.cy = -5000
        v.pintar()
        w, h = v._tam()
        self.assertEqual((v.cx, v.cy), (w / 2, h / 2))

    def test_tira_grande_solo_carga_lo_visible(self):
        pedidas = []
        t = Tira(self.r, lambda c: None, pedidas.append)
        t.pack(fill="x")
        t.poner([(str(i), f"{i}.jpg", "FOTO", "A", False) for i in range(3000)])
        self.r.update()
        self.assertLess(len(pedidas), 12)
        t.ver("2999")
        self.r.update()
        self.assertIn("2999", pedidas)
        self.assertLess(len(pedidas), 24)

    def test_datos_camara(self):
        im = Image.new("RGB", (9, 9))
        self.assertEqual(datos_camara(im), "")
        im.getexif().get_ifd(0x8769).update({33434: 1 / 160, 33437: 3.5, 34855: 800, 37386: 18.0})
        self.assertEqual(datos_camara(im), "1/160 s   f/3.5   ISO 800   18 mm")


if __name__ == "__main__":
    unittest.main()
