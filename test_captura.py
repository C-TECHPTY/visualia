import os, shutil, tempfile, time, unittest

from PIL import Image

import captura_motor as motor
from captura_logos import Logos, reconocer


class CapturaTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        self.a, self.b, self.d = (os.path.join(self.t, n) for n in ("cloud", "drive", "destino"))
        os.mkdir(self.a), os.mkdir(self.b)
        self.etiquetas = {}   # color de la foto -> (es etiqueta, item)

    def lector(self, ruta):
        with Image.open(ruta) as im:
            return self.etiquetas.get(im.convert("RGB").getpixel((5, 5))[0] // 10, (False, "", []))

    def foto(self, carpeta, nombre, minuto, tono, dia=22):
        im = Image.new("RGB", (40, 40), (tono * 10 + 5, 0, 0))
        ex = Image.Exif()
        ex.get_ifd(0x8769)[36867] = f"2026:12:{dia} 15:{minuto:02d}:00"
        ruta = os.path.join(carpeta, nombre)
        im.save(ruta, exif=ex, quality=95)
        return ruta

    def sesion(self, primero=False):
        return motor.Sesion(self.d, primero, self.lector)

    def agregar(self, s, ruta):
        return s.agregar(ruta, ruta, "x")

    def salida(self, sub=""):
        p = os.path.join(self.d, sub)
        return sorted(f for f in os.listdir(p) if f.endswith(".jpg")) if os.path.isdir(p) else []

    def test_etiqueta_despues(self):
        self.etiquetas = {3: (True, "100-9729", [])}
        s = self.sesion()
        for n, m, t in (("1.jpg", 1, 1), ("2.jpg", 2, 2)):
            self.agregar(s, self.foto(self.a, n, m, t))
        self.assertEqual(self.salida("_SIN_ITEM"), ["1.jpg", "2.jpg"])
        self.agregar(s, self.foto(self.a, "3.jpg", 3, 3))
        self.agregar(s, self.foto(self.a, "4.jpg", 4, 4))
        self.assertEqual(self.salida(), ["100-9729_01.jpg", "100-9729_02.jpg"])
        self.assertEqual(self.salida("_ETIQUETAS"), ["100-9729_ETIQUETA_01.jpg"])
        self.assertEqual(self.salida("_SIN_ITEM"), ["4.jpg"])

    def test_etiqueta_antes(self):
        self.etiquetas = {1: (True, "A-1", [])}
        s = self.sesion(True)
        self.agregar(s, self.foto(self.a, "1.jpg", 1, 1))
        self.agregar(s, self.foto(self.a, "2.jpg", 2, 2))
        self.assertEqual(self.salida(), ["A-1_01.jpg"])

    def test_llegan_desordenadas(self):
        """La etiqueta intermedia llega de ultima y corrige lo ya renombrado."""
        self.etiquetas = {2: (True, "AAA-1", []), 4: (True, "BBB-2", [])}
        s = self.sesion()
        rutas = [self.foto(self.a, f"{i}.jpg", i, i) for i in (1, 2, 3, 4)]
        for i in (3, 2, 0):
            self.agregar(s, rutas[i])
        self.assertEqual(self.salida(), ["BBB-2_01.jpg", "BBB-2_02.jpg"])
        self.agregar(s, rutas[1])
        self.assertEqual({r["original"]: r["item"] for r in s.fotos},
                         {"1.jpg": "AAA-1", "2.jpg": "AAA-1", "3.jpg": "BBB-2", "4.jpg": "BBB-2"})
        self.assertEqual(len(self.salida()), 2)
        self.assertTrue(any(f.startswith("AAA-1_") for f in self.salida()))

    def test_otro_dia_no_se_mezcla(self):
        self.etiquetas = {2: (True, "A-1", [])}
        s = self.sesion()
        self.agregar(s, self.foto(self.a, "1.jpg", 1, 1, dia=21))
        self.agregar(s, self.foto(self.a, "2.jpg", 2, 2))
        self.assertEqual(self.salida("_SIN_ITEM"), ["1.jpg"])

    def test_etiqueta_ilegible_y_correccion(self):
        self.etiquetas = {2: (True, "", [])}
        s = self.sesion()
        self.agregar(s, self.foto(self.a, "1.jpg", 1, 1))
        r = self.agregar(s, self.foto(self.a, "2.jpg", 2, 2))
        self.assertEqual(self.salida("_SIN_ITEM"), ["1.jpg"])
        s.asignar({r["huella"]}, "x/9")
        self.assertEqual(self.salida(), ["X_9_01.jpg"])
        s.cambiar_tipo({r["huella"]})
        self.assertEqual(self.salida("_SIN_ITEM"), ["1.jpg", "2.jpg"])

    def test_no_sobrescribe(self):
        self.etiquetas = {2: (True, "A-1", [])}
        s = self.sesion()
        with open(os.path.join(self.d, "A-1_01.jpg"), "w") as f:
            f.write("ajeno")
        self.agregar(s, self.foto(self.a, "1.jpg", 1, 1))
        self.agregar(s, self.foto(self.a, "2.jpg", 2, 2))
        self.assertEqual(self.salida(), ["A-1_01.jpg", "A-1_02.jpg"])
        with open(os.path.join(self.d, "A-1_01.jpg")) as f:
            self.assertEqual(f.read(), "ajeno")

    def test_incompleta_no_entra(self):
        ruta = self.foto(self.a, "1.jpg", 1, 1)
        datos = open(ruta, "rb").read()
        with open(ruta, "wb") as f:
            f.write(datos[:len(datos) * 2 // 3])
        s = self.sesion()
        with self.assertRaises(Exception):
            self.agregar(s, ruta)
        self.assertEqual(s.fotos, [])

    def esperar(self, condicion):
        fin = time.time() + 10
        while time.time() < fin and not condicion():
            time.sleep(0.05)
        self.assertTrue(condicion())

    def test_dos_carpetas_una_caida_y_repetida(self):
        vieja = self.foto(self.b, "vieja.jpg", 0, 9)
        avisos = []
        s = self.sesion()
        v = motor.Vigilante(s, {"My Cloud": os.path.join(self.t, "caida"), "Google Drive": self.b, "Otra": self.a},
                            avisar=lambda *a: avisos.append(a), cada=0.1)
        v.iniciar()
        self.addCleanup(v.detener)
        self.esperar(lambda: any(a[:3] == ("origen", "My Cloud", False) for a in avisos)
                     and any(a[:3] == ("origen", "Google Drive", True) for a in avisos)
                     and any(a[:3] == ("origen", "Otra", True) for a in avisos))
        nueva = self.foto(self.b, "n.jpg", 1, 1)
        original = open(nueva, "rb").read()
        shutil.copy2(nueva, os.path.join(self.a, "n.jpg"))   # la misma foto por los dos caminos
        self.esperar(lambda: sum(k.split("|")[0].endswith("n.jpg") for k in list(s.vistos)) == 2)
        self.assertEqual([r["original"] for r in s.fotos], ["n.jpg"])
        self.assertEqual(open(nueva, "rb").read(), original)
        self.assertEqual(sum(a[0] == "llegando" for a in avisos), 1)   # la repetida no se vuelve a mostrar
        self.assertTrue(os.path.exists(vieja))
        # al reabrir no se repite nada
        self.assertEqual(len(self.sesion().fotos), 1)

    def producto(self):
        self.etiquetas = {4: (True, "912-0004-28", [])}
        s = self.sesion()
        rs = [self.agregar(s, self.foto(self.a, f"{i}.jpg", i, i)) for i in (1, 2, 3, 4)]
        return s, rs

    def test_unida(self):
        s, rs = self.producto()
        self.assertEqual(s.actualizar_unidas(), [("912-0004-28", "")])
        self.assertEqual(self.salida("UNIDAS"), ["912-0004-28.jpg"])
        self.assertEqual(len(self.salida()), 3)   # las separadas se conservan
        with Image.open(s.ruta_unida("912-0004-28")) as im:
            self.assertEqual(im.size, (2000, 2000))
            self.assertGreater(min(im.getpixel((5, 5))), 250)
        self.assertEqual(s.unidas["912-0004-28"]["fotos"], [r["huella"] for r in rs[:3]])   # sin la etiqueta
        self.assertEqual(s.actualizar_unidas(), [])
        self.assertEqual(self.sesion().actualizar_unidas(), [])   # tampoco al reabrir

    def test_unida_sigue_los_cambios(self):
        s, rs = self.producto()
        s.actualizar_unidas()
        s.dejar_fuera({rs[0]["huella"]})
        self.assertEqual(s.actualizar_unidas(), [("912-0004-28", "")])
        self.assertEqual(len(s.unidas["912-0004-28"]["fotos"]), 2)
        os.remove(os.path.join(self.d, rs[1]["archivo"]))
        s.actualizar_unidas()
        self.assertEqual(s.unidas["912-0004-28"]["fotos"], [rs[2]["huella"]])
        s.asignar({rs[3]["huella"]}, "B-2")   # corregir la etiqueta cambia el nombre de la unida
        s.actualizar_unidas()
        self.assertEqual(self.salida("UNIDAS"), ["B-2.jpg"])

    def test_unida_retocada_o_movida(self):
        s, rs = self.producto()
        s.actualizar_unidas()
        ruta = s.ruta_unida("912-0004-28")
        with open(ruta, "ab") as f:
            f.write(b"retocada")
        s.dejar_fuera({rs[0]["huella"]})
        s.actualizar_unidas()
        self.assertEqual(self.salida("_ANTERIORES"), ["912-0004-28.jpg"])
        os.remove(ruta)
        self.assertEqual(s.actualizar_unidas(), [])
        self.assertEqual(s.actualizar_unidas(["912-0004-28"]), [("912-0004-28", "")])

    def test_unidas_en_otra_carpeta(self):
        s, rs = self.producto()
        s.actualizar_unidas()
        with open(s.ruta_unida("912-0004-28"), "ab") as f:
            f.write(b"retocada")
        otra = os.path.join(self.t, "servidor", "unidas")
        os.makedirs(otra)
        with open(os.path.join(otra, "912-0004-28.jpg"), "wb") as f:
            f.write(b"de otro")
        s = motor.Sesion(self.d, unidas_en=otra)
        self.assertEqual(s.actualizar_unidas(), [])   # se muda tal cual, con su retoque
        self.assertEqual(os.listdir(otra), ["912-0004-28.jpg"])
        with open(s.ruta_unida("912-0004-28"), "rb") as f:
            self.assertTrue(f.read().endswith(b"retocada"))
        self.assertEqual(self.salida("_ANTERIORES"), ["912-0004-28.jpg"])   # la que habia no se pierde
        self.assertFalse(os.path.exists(os.path.join(self.d, "UNIDAS")))
        self.assertEqual(len(self.salida()), 3)
        s.dejar_fuera({rs[0]["huella"]})   # las siguientes tambien se hacen alli
        self.assertEqual(len(s.actualizar_unidas()), 1)
        s = motor.Sesion(self.d)   # y se puede volver
        self.assertEqual(s.actualizar_unidas(), [])
        self.assertEqual(self.salida("UNIDAS"), ["912-0004-28.jpg"])
        self.assertEqual(os.listdir(otra), [])

    def test_carpeta_de_unidas_sin_conexion(self):
        s, rs = self.producto()
        s.actualizar_unidas()
        malo = os.path.join(self.t, "archivo")
        open(malo, "w").close()
        s = motor.Sesion(self.d, unidas_en=os.path.join(malo, "x"))
        with self.assertRaises(OSError):
            s.actualizar_unidas()
        self.assertEqual(self.salida("UNIDAS"), ["912-0004-28.jpg"])
        s.unidas_en = os.path.join(self.t, "ya")   # cuando vuelve, se muda
        self.assertEqual(s.actualizar_unidas(), [])
        self.assertEqual(os.listdir(s.unidas_en), ["912-0004-28.jpg"])

    def logos(self):
        carpeta = os.path.join(self.t, "logos")
        os.mkdir(carpeta)
        for n in ("FINECASA", "ACENOX", "Lav", "Recurso 21PNG"):
            im = Image.new("RGBA", (300, 200))
            im.paste((255, 0, 0, 255), (50, 50, 250, 150))
            im.save(os.path.join(carpeta, n + ".png"))
        return Logos(carpeta, os.path.join(self.t, "copia"))

    def test_logo_en_la_unida(self):
        self.etiquetas = {4: (True, "A-1", ["Item # A-1", "Finecasar"])}
        s = self.sesion()
        s.logos = self.logos()
        for i in (1, 2, 3, 4):
            self.agregar(s, self.foto(self.a, f"{i}.jpg", i, i))
        self.assertEqual(s.actualizar_unidas(), [("A-1", "FINECASA")])
        with Image.open(s.ruta_unida("A-1")) as im:
            r, g, b = im.getpixel((100, 100))
            self.assertTrue(r > 230 and g < 40 and b < 40)
            self.assertGreater(min(im.getpixel((1500, 100))), 250)
        self.assertEqual(s.actualizar_unidas(), [])
        s.elegir_marca("A-1", "")
        self.assertEqual(s.actualizar_unidas(), [("A-1", "")])
        s.elegir_marca("A-1", "FINECASA VERDE")
        self.assertEqual(s.actualizar_unidas(), [("A-1", "FINECASA VERDE")])
        shutil.rmtree(os.path.join(self.t, "logos"))   # red caida: sirve la copia local
        s.logos._leido = None
        self.assertEqual(s.actualizar_unidas(), [])
        s2 = self.sesion()   # ni red ni copia: no se quita el logo que ya tiene
        s2.logos = Logos("Z:/no", os.path.join(self.t, "vacia"))
        self.assertEqual(s2.actualizar_unidas(), [])

    def test_reconocer_marca(self):
        marcas = ("ACENOX", "ANIMAL PLANET", "FINECASA", "FINECASA VERDE", "LAV", "RAF", "RODEO IMPORT", "HEREVIN")
        for textos, marca in ((["Rodeo Collection", "Finecasar"], "FINECASA"), (["SIEMPREEN TU HOGAR"], "FINECASA"),
                              (["animal", "planet"], "ANIMAL PLANET"), (["Acen0x"], "ACENOX"), (["LAV"], "LAV"),
                              (["no lavar en maquina", "grafito", "lavable"], ""), (["conditions herein"], ""),
                              (["Rodeo Import", "Made in P.R.C"], ""), ([], "")):
            self.assertEqual(reconocer(tuple(textos), marcas), marca, textos)

    def test_varios_logos_de_una_marca(self):
        lo = self.logos()
        for n in ("ANIMAL PLANET", "ANIMAL-PLANET", "ANIMAL-PLANET2"):
            Image.new("RGBA", (9, 9)).save(os.path.join(lo.carpeta, n + ".png"))
        lo.refrescar()
        self.assertTrue({"ANIMAL PLANET", "ANIMAL-PLANET", "ANIMAL PLANET2"} <= set(lo.mapa))
        for texto in ("animal planet", "anima1 planet2", "animol planet"):
            self.assertEqual(reconocer((texto,), tuple(lo.mapa)), "ANIMAL PLANET")

    def test_la_tarjeta_mejora_la_foto_sin_duplicarla(self):
        s, rs = self.producto()
        s.actualizar_unidas()
        chica = os.path.join(self.a, "1.jpg")
        with Image.open(chica) as im:
            exif, grande = im.info["exif"], im.resize((400, 400))
        ruta = os.path.join(self.b, "1.JPG")
        grande.save(ruta, exif=exif)
        self.assertIsNotNone(self.agregar(s, ruta))
        self.assertEqual(len(s.fotos), 4)
        with Image.open(os.path.join(self.d, "912-0004-28_01.jpg")) as im:
            self.assertEqual(im.size, (400, 400))
        self.assertEqual(len(s.actualizar_unidas()), 1)
        os.utime(chica)
        self.assertIsNone(s.agregar(chica, "otra", "x"))   # la chica ya no la reemplaza
        self.assertEqual(len(self.sesion().fotos), 4)

    def test_carpeta_elegida(self):
        self.foto(self.b, "1.jpg", 1, 1)
        avisos, s = [], self.sesion()
        v = motor.Vigilante(s, {}, avisar=lambda *a: avisos.append(a))
        v.iniciar()
        self.addCleanup(v.detener)
        v.buscar_en(self.b)
        self.esperar(lambda: any(a[0] == "halladas" for a in avisos))
        nuevos = next(a for a in avisos if a[0] == "halladas")[2]
        self.assertEqual(len(nuevos), 1)
        v.procesar_lista(nuevos)
        self.esperar(lambda: len(s.fotos) == 1 and not v.ocupado())

    def test_una_sola_ventana(self):
        b = motor.Bloqueo(self.d)
        with self.assertRaises(OSError):
            motor.Bloqueo(self.d)
        b.soltar()
        motor.Bloqueo(self.d).soltar()

    def test_carpetas_no_validas(self):
        self.assertTrue(motor.problema_origen("X:\\"))
        self.assertTrue(motor.problema_origen("G:\\Mi unidad"))
        self.assertFalse(motor.problema_origen("G:\\Mi unidad\\CAMARA"))
        self.assertTrue(motor.dentro_de("C:\\a\\b", "C:\\a"))
        self.assertFalse(motor.dentro_de("C:\\ab", "C:\\a"))


if __name__ == "__main__":
    unittest.main()
