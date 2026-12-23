"""Motor de Captura D3400: vigila carpetas (My Cloud, Google Drive...), copia las fotos nuevas y las
renombra con el ITEM leido en la foto de la etiqueta. Los originales nunca se modifican.

Las fotos llegan por el celular y pueden llegar desordenadas, asi que se agrupan por la HORA EN QUE SE
TOMARON (EXIF) y no por el orden de llegada. Si una etiqueta llega tarde, el nombre se corrige solo.
"""
import hashlib, io, itertools, json, os, queue, shutil, threading, time
from datetime import datetime

from PIL import Image, ImageOps

import fotos_motor
from captura_logos import reconocer

EXTS = fotos_motor.EXTS
SIN_ITEM, ETIQUETAS, REGISTRO = "_SIN_ITEM", "_ETIQUETAS", "_registro.json"
UNIDAS, ANTERIORES, TAM_UNIDA = "UNIDAS", "_ANTERIORES", 2000
CADA_SEG, REINTENTO_SEG = 3, 30


def huella(ruta):
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for bloque in iter(lambda: f.read(1 << 20), b""):
            h.update(bloque)
    return h.hexdigest()


def hora_toma(ruta):
    """'AAAA:MM:DD HH:MM:SS.cc' de la camara; si no trae EXIF, la fecha del archivo."""
    try:
        with Image.open(ruta) as im:
            exif = im.getexif().get_ifd(0x8769)
        fecha = str(exif.get(36867) or "").strip("\0 ")
        datetime.strptime(fecha, "%Y:%m:%d %H:%M:%S")
        return f"{fecha}.{str(exif.get(37521) or '0').strip(chr(0) + ' '):0<3}"
    except (ValueError, OSError):
        return datetime.fromtimestamp(os.path.getmtime(ruta)).strftime("%Y:%m:%d %H:%M:%S.000")


def comprobar_imagen(ruta):
    """Lanza error si la foto esta incompleta (todavia se esta sincronizando)."""
    with Image.open(ruta) as im:
        im.load()


def pixeles(ruta):
    with Image.open(ruta) as im:
        return im.width * im.height


def dentro_de(hija, madre):
    a, b = (os.path.normcase(os.path.abspath(p)) for p in (hija, madre))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def problema_origen(carpeta):
    """Mensaje si la carpeta es demasiado general para vigilarla; '' si sirve."""
    p = os.path.abspath(carpeta)
    if os.path.dirname(p) == p or os.path.basename(p).casefold() in ("mi unidad", "my drive"):
        return f"{carpeta} es la carpeta principal y tiene de todo. Elija una carpeta solo para la cámara."
    return ""


def nombre_item(item):
    """ITEM como nombre de archivo valido en Windows."""
    return fotos_motor.nombre_archivo(item).rstrip(". ")


class Bloqueo:
    """Una sola ventana por carpeta de destino: dos a la vez duplicarian fotos y danarian el registro."""
    def __init__(self, destino):
        import msvcrt
        os.makedirs(destino, exist_ok=True)
        self.f = open(os.path.join(destino, "_en_uso.lock"), "a+b")
        try:
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.f.close()
            raise OSError("Ya hay otra ventana de captura usando esta carpeta. Ciérrela primero.") from None

    def soltar(self):
        self.f.close()   # Windows libera el bloqueo al cerrar


class LectorEtiqueta:
    """Lee la etiqueta con el mismo OCR de Visualia. Devuelve (es_etiqueta, item, [textos])."""
    def __init__(self):
        self.ocr, self.turno = None, threading.Lock()

    def __call__(self, ruta):
        with self.turno:
            return self._leer(ruta)

    def _leer(self, ruta):
        if self.ocr is None:
            from rapidocr_onnxruntime import RapidOCR
            self.ocr = RapidOCR()
        with Image.open(ruta) as im:
            grande = max(im.size) >= 3000
        # las fotos de SnapBridge son de 2 MP: reducirlas mas volveria ilegible la etiqueta
        img = fotos_motor.leer_cv(ruta, 2 if grande else 1)
        res, _ = self.ocr(img)
        lineas = [[[[float(x), float(y)] for x, y in b], t, float(s)] for b, t, s in (res or [])]
        item = fotos_motor.buscar_item(lineas)
        textos = [t for _, t, seguro in lineas if seguro >= 0.6][:60]
        return bool(item) or fotos_motor.es_etiqueta(lineas), item, textos


class Sesion:
    """Fotos ya guardadas en una carpeta de destino, con su registro."""

    def __init__(self, destino, etiqueta_primero=False, lector=None, unidas_en=""):
        """unidas_en: carpeta propia para las imagenes unidas; '' = UNIDAS dentro del destino."""
        self.unidas_en = unidas_en
        self.destino, self.etiqueta_primero = destino, etiqueta_primero
        self.lector = lector or LectorEtiqueta()
        self.candado = threading.RLock()
        os.makedirs(destino, exist_ok=True)
        self.fotos, self.vistos, self.omitidos, self.origenes = [], set(), set(), set()
        self.unidas = {}   # nombre -> {"fotos": [huellas], "huella": la de la imagen generada, "receta": ...}
        self.marcas = {}   # nombre -> marca elegida a mano ('' = sin logo)
        self.logos, self.recortar, self.sin_repetidas, self.quita_fondo = None, False, False, None
        ruta = os.path.join(destino, REGISTRO)
        if os.path.exists(ruta):
            with open(ruta, encoding="utf-8") as f:
                d = json.load(f)
            self.fotos = d["fotos"]
            self.vistos, self.omitidos, self.origenes = (set(d[k]) for k in ("vistos", "omitidos", "origenes"))
            self.unidas, self.marcas = d.get("unidas", {}), d.get("marcas", {})
        self.huellas = {r["huella"] for r in self.fotos}
        for sub in (SIN_ITEM, UNIDAS):   # restos de un cierre a medias
            carpeta = os.path.join(destino, sub)
            for f in os.listdir(carpeta) if os.path.isdir(carpeta) else ():
                if f.startswith("~") and f.endswith(".tmp"):
                    os.remove(os.path.join(carpeta, f))

    def guardar(self):
        with self.candado:
            ruta = os.path.join(self.destino, REGISTRO)
            with open(ruta + ".tmp", "w", encoding="utf-8") as f:
                json.dump({"fotos": self.fotos, "vistos": sorted(self.vistos),
                           "omitidos": sorted(self.omitidos), "origenes": sorted(self.origenes),
                           "unidas": self.unidas, "marcas": self.marcas},
                          f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(ruta + ".tmp", ruta)

    # -------------------------------------------------------------- entrada
    def agregar(self, ruta, clave, origen, al_ser_nueva=lambda: None):
        """Copia, lee y renombra una foto. Devuelve su registro, o None si ya se tenia."""
        comprobar_imagen(ruta)
        h = huella(ruta)
        with self.candado:
            if h in self.huellas:
                self.vistos.add(clave)
                self.guardar()
                return None
        al_ser_nueva()
        carpeta = os.path.join(self.destino, SIN_ITEM)
        os.makedirs(carpeta, exist_ok=True)
        base, ext = os.path.splitext(os.path.basename(ruta))
        temporal = os.path.join(carpeta, f"~{h[:16]}.tmp")
        try:
            shutil.copy2(ruta, temporal)
            if huella(temporal) != h:
                raise OSError("la copia no quedó igual al original")
            hora = hora_toma(temporal)
            with self.candado:
                igual = next((r for r in self.fotos if r["hora"] == hora
                              and r["original"].casefold() == os.path.basename(ruta).casefold()), None)
            if igual:
                return self._mejorar(igual, temporal, h, clave)
            etiqueta, item, textos = self.lector(temporal)
            with self.candado:
                final = self._libre(carpeta, base, ext.lower())
                os.rename(temporal, final)
                r = {"huella": h, "original": os.path.basename(ruta), "origen": origen, "hora": hora,
                     "tipo": "ETIQUETA" if etiqueta else "FOTO", "leido": item, "texto": textos, "manual": "", "item": "",
                     "archivo": os.path.relpath(final, self.destino)}
                self.fotos.append(r)
                self.huellas.add(h)
                self.vistos.add(clave)
                self.guardar()   # antes de renombrar: si se corta la luz, la foto no se duplica
                self.recalcular()
                return r
        finally:
            if os.path.exists(temporal):
                os.remove(temporal)

    def _mejorar(self, r, nueva, h, clave):
        """La misma toma por otro camino (la tarjeta SD la trae completa): queda la de mayor tamano."""
        actual = os.path.join(self.destino, r["archivo"])
        mejor = os.path.exists(actual) and pixeles(nueva) > pixeles(actual)   # si la borraron, no vuelve
        lectura = self.lector(nueva) if mejor and r["tipo"] == "ETIQUETA" and not r["leido"] else None
        with self.candado:
            self.vistos.add(clave)
            self.huellas.add(h)
            if mejor:
                os.replace(nueva, os.path.join(self.destino, r["archivo"]))
                r["huella"] = h
                if lectura:
                    r["leido"], r["texto"] = lectura[1:]
            self.guardar()
            if mejor:
                self.recalcular()
        return r if mejor else None

    @staticmethod
    def _libre(carpeta, base, ext):
        n, ruta = 1, os.path.join(carpeta, base + ext)
        while os.path.exists(ruta):
            n += 1
            ruta = os.path.join(carpeta, f"{base} ({n}){ext}")
        return ruta

    # -------------------------------------------------------------- agrupar y renombrar
    def recalcular(self):
        """Asigna a cada foto el ITEM de su etiqueta (mismo dia, por hora de toma) y renombra lo que cambio."""
        with self.candado:
            orden = sorted(self.fotos, key=lambda r: (r["hora"], r["original"]))
            recorrido = orden if self.etiqueta_primero else orden[::-1]
            dia, item = None, ""
            for r in recorrido:
                if r["hora"][:10] != dia:
                    dia, item = r["hora"][:10], ""
                if r["tipo"] == "ETIQUETA":
                    item = r["manual"] or r["leido"]
                    r["item"] = item
                else:
                    r["item"] = r["manual"] or item
            try:
                for r in orden:
                    self._ubicar(r)
            finally:
                self.guardar()

    def _ubicar(self, r):
        actual = os.path.join(self.destino, r["archivo"])
        if not os.path.exists(actual):
            return   # el usuario la movio o la borro: se respeta
        item = nombre_item(r["item"])
        carpeta = (os.path.join(self.destino, ETIQUETAS) if r["tipo"] == "ETIQUETA"
                   else self.destino if item else os.path.join(self.destino, SIN_ITEM))
        nombre, ext = os.path.splitext(os.path.basename(actual))
        original = os.path.splitext(r["original"])[0]
        if item:
            prefijo = item + ("_ETIQUETA_" if r["tipo"] == "ETIQUETA" else "_")
            numero = nombre[len(prefijo):]
            bien = nombre.startswith(prefijo) and numero.isdigit()
        else:
            bien = nombre == original or nombre.startswith(original + " (")
        if bien and os.path.dirname(actual) == carpeta:
            return
        os.makedirs(carpeta, exist_ok=True)
        if item:
            usados = {os.path.splitext(f)[0].casefold() for f in os.listdir(carpeta)}
            n = 1
            while f"{prefijo}{n:02d}".casefold() in usados:
                n += 1
            nuevo = os.path.join(carpeta, f"{prefijo}{n:02d}{ext}")
        else:
            nuevo = self._libre(carpeta, original, ext)
        try:
            os.rename(actual, nuevo)   # en Windows falla si ya existe: nunca sobrescribe
        except PermissionError:
            return   # abierta en otro programa: se reintenta en el proximo cambio
        r["archivo"] = os.path.relpath(nuevo, self.destino)

    # -------------------------------------------------------------- correcciones
    def _buscar(self, huellas):
        return [r for r in self.fotos if r["huella"] in huellas]

    def asignar(self, huellas, item):
        """En una etiqueta cambia todo su grupo; en una foto, solo esa. Vacio = volver a lo automatico."""
        with self.candado:
            for r in self._buscar(huellas):
                r["manual"] = item.strip().upper()
            self.recalcular()

    def cambiar_tipo(self, huellas):
        with self.candado:
            for r in self._buscar(huellas):
                r["tipo"] = "FOTO" if r["tipo"] == "ETIQUETA" else "ETIQUETA"
                r["manual"] = ""
            self.recalcular()

    def dejar_fuera(self, huellas):
        """Quita o vuelve a poner fotos en la imagen unida; el archivo no se toca."""
        with self.candado:
            for r in self._buscar(huellas):
                r["fuera"] = not r.get("fuera", False)
            self.guardar()

    # -------------------------------------------------------------- imagen unida por ITEM
    def carpeta_unidas(self, en=None):
        return (self.unidas_en if en is None else en) or os.path.join(self.destino, UNIDAS)

    def ruta_unida(self, item):
        return os.path.join(self.carpeta_unidas(), nombre_item(item) + ".jpg")

    def _mudar_unidas(self):
        """Lleva las unidas ya hechas a la carpeta elegida ahora (tambien las retocadas a mano)."""
        with self.candado:
            pendientes = [n for n, u in self.unidas.items() if u.get("en", "") != self.unidas_en]
        for nombre in pendientes:
            with self.candado:
                u = self.unidas[nombre]
                vieja = os.path.join(self.carpeta_unidas(u.get("en", "")), nombre + ".jpg")
                nueva = self.ruta_unida(nombre)
                if os.path.exists(vieja) and not os.path.samefile(os.path.dirname(vieja), os.path.dirname(nueva)):
                    if os.path.exists(nueva) and huella(nueva) != huella(vieja):
                        self._guardar_anterior(nombre, nueva)   # otra imagen con ese nombre: no se pierde
                    temporal = os.path.join(os.path.dirname(nueva), f"~{nombre}.tmp")
                    shutil.copyfile(vieja, temporal)   # la vieja se borra solo con la copia completa
                    os.replace(temporal, nueva)
                    os.remove(vieja)
                elif not os.path.exists(nueva):
                    u.pop("receta", None)   # la carpeta anterior no esta: se arma de nuevo
                u["en"] = self.unidas_en
                self.guardar()
        if pendientes and self.unidas_en:
            try:
                os.rmdir(self.carpeta_unidas(""))   # solo si quedo vacia
            except OSError:
                pass

    def _planear_unidas(self):
        """{nombre: [registros]} con las fotos de producto que existen, en el orden en que se tomaron."""
        presentes = {f.casefold() for f in os.listdir(self.destino)}   # sin acceso: error, no 'borradas'
        plan = {}
        for r in sorted(self.fotos, key=lambda r: (r["hora"], r["original"])):
            if (r["tipo"] == "FOTO" and r["item"] and not r.get("fuera")
                    and r["archivo"].casefold() in presentes):
                plan.setdefault(nombre_item(r["item"]), []).append(r)
        return plan

    def _apartar(self, nombre):
        """Quita una unida vieja. Si alguien la retoco, no se pierde: pasa a _ANTERIORES."""
        ruta = self.ruta_unida(nombre)
        if not os.path.exists(ruta):
            return
        if huella(ruta) == self.unidas.get(nombre, {}).get("huella"):
            os.remove(ruta)
            return
        self._guardar_anterior(nombre, ruta)

    def _guardar_anterior(self, nombre, ruta):
        carpeta = os.path.join(self.destino, ANTERIORES)
        os.makedirs(carpeta, exist_ok=True)
        shutil.move(ruta, self._libre(carpeta, nombre, ".jpg"))

    def elegir_marca(self, item, marca):
        """marca None = automatica, '' = sin logo."""
        with self.candado:
            nombre = nombre_item(item)
            self.marcas.pop(nombre, None)
            if marca is not None:
                self.marcas[nombre] = marca
            self.guardar()

    def marca_automatica(self, item):
        """Marca leida en la etiqueta; si no, en las fotos del producto."""
        if not self.logos:
            return ""
        nombre, marcas = nombre_item(item), tuple(self.logos.mapa)
        for tipo in ("ETIQUETA", "FOTO"):
            textos = [t for r in self.fotos if r["tipo"] == tipo and nombre_item(r["item"]) == nombre
                      for t in r.get("texto", ())]
            marca = reconocer(tuple(textos), marcas) if textos else ""
            if marca:
                return marca
        return ""

    def marca_de(self, item):
        if not self.logos:
            return ""
        elegida = self.marcas.get(nombre_item(item))
        marca = self.marca_automatica(item) if elegida is None else elegida
        return marca if marca in self.logos.mapa else ""

    def _completar_textos(self):
        """Fotos guardadas por una version que no conservaba el texto leido."""
        with self.candado:
            faltan = [r for r in self.fotos if "texto" not in r and r["item"]]
        for r in faltan:
            with self.candado:
                ruta = os.path.join(self.destino, r["archivo"])
                datos = open(ruta, "rb").read() if os.path.exists(ruta) else None
            textos = []
            if datos:
                temporal = os.path.join(self.destino, SIN_ITEM, f"~{r['huella'][:16]}.lee.tmp")
                os.makedirs(os.path.dirname(temporal), exist_ok=True)
                try:
                    with open(temporal, "wb") as f:   # el OCR no debe tener abierta la foto: impediria renombrarla
                        f.write(datos)
                    textos = self.lector(temporal)[2]
                finally:
                    os.remove(temporal)
            with self.candado:
                r["texto"] = textos
                self.guardar()

    def actualizar_unidas(self, forzar=()):
        """Arma UNIDAS/ITEM.jpg de lo que cambio. Devuelve [(ITEM, marca)] de las hechas.
        Una unida que el usuario movio no se repite mientras no cambien sus fotos."""
        forzar = {nombre_item(i) for i in forzar}
        if self.logos:
            self.logos.refrescar()
            self._completar_textos()
        with self.candado:
            plan = self._planear_unidas()
        if plan or self.unidas:
            os.makedirs(self.carpeta_unidas(), exist_ok=True)   # sin acceso a la carpeta: error y se reintenta
            self._mudar_unidas()
        with self.candado:
            plan = self._planear_unidas()
            for nombre in [n for n in self.unidas if n not in plan]:
                self._apartar(nombre)
                del self.unidas[nombre]
                self.guardar()
            pendientes = []
            for nombre, rs in plan.items():
                previa = self.unidas.get(nombre, {})
                receta = self._receta(nombre, rs)
                if self.logos and not self.logos.mapa and previa.get("receta", ["", ""])[1]:
                    receta[1] = previa["receta"][1]   # sin acceso a los logos: no se pierde el que ya tiene
                if nombre in forzar or receta != previa.get("receta"):
                    pendientes.append(nombre)
        hechas = []
        for nombre in pendientes:
            with self.candado:   # se leen enteras: abiertas no se podrian renombrar
                rs = self._planear_unidas().get(nombre, [])
                receta, marca = self._receta(nombre, rs), self.marca_de(nombre)
                datos = []
                for r in rs:
                    with open(os.path.join(self.destino, r["archivo"]), "rb") as f:
                        datos.append(f.read())
            if not datos:
                continue
            imagen = self._armar(datos, marca)
            carpeta = self.carpeta_unidas()
            os.makedirs(carpeta, exist_ok=True)
            temporal, final = os.path.join(carpeta, f"~{nombre}.tmp"), os.path.join(carpeta, nombre + ".jpg")
            try:
                imagen.save(temporal, "JPEG", quality=92)
                with self.candado:
                    self._apartar(nombre)
                    os.replace(temporal, final)
                    self.unidas[nombre] = {"fotos": receta[0], "huella": huella(final), "receta": receta,
                                           "en": self.unidas_en}
                    self.guardar()
            finally:
                if os.path.exists(temporal):
                    os.remove(temporal)
            hechas.append((nombre, marca))
        return hechas

    def _receta(self, nombre, rs):
        """Todo lo que cambia el resultado: si es igual, la unida no se rehace."""
        marca = self.marca_de(nombre)
        return [[r["huella"] for r in rs], self.logos.firma(marca) if marca else "", self.recortar, self.sin_repetidas]

    def _armar(self, datos, marca):
        if (self.recortar or self.sin_repetidas) and self.quita_fondo is None:
            self.quita_fondo = fotos_motor.QuitaFondo()

        def abrir(d, maximo):
            with Image.open(io.BytesIO(d)) as im:
                im.draft("RGB", (maximo, maximo))
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((maximo, maximo))
                return im
        if self.sin_repetidas and len(datos) > 1:
            quedan = fotos_motor.distintas([self.quita_fondo(abrir(d, 640)) for d in datos])
            datos = [datos[i] for i in quedan]
        piezas = [abrir(d, TAM_UNIDA) for d in datos]
        if self.recortar:
            piezas = [self.quita_fondo(p) for p in piezas]
        if not marca:
            return fotos_motor.componer(piezas, TAM_UNIDA)
        margen = round(TAM_UNIDA * 0.03)
        logo = self.logos.imagen(marca, round(TAM_UNIDA * 0.31), round(TAM_UNIDA * 0.125))
        imagen = fotos_motor.componer(piezas, TAM_UNIDA, margen + logo.height)
        imagen.paste(logo, (margen, margen), logo)
        return imagen


class Unidor(threading.Thread):
    """Mantiene UNIDAS al dia. Espera a que terminen de entrar fotos para no rehacer la imagen con cada una."""

    def __init__(self, sesion, ocupado=lambda: False, avisar=lambda *a: None, cada=1.0):
        super().__init__(daemon=True)
        self.s, self.ocupado, self.avisar, self.cada = sesion, ocupado, avisar, cada
        self.fin, self.pedidas = threading.Event(), queue.Queue()

    def rehacer(self, item):
        self.pedidas.put(item)

    def run(self):
        ultimo, marcas = "", None
        while not self.fin.wait(self.cada):
            if self.ocupado():
                continue
            forzar = []
            while not self.pedidas.empty():
                forzar.append(self.pedidas.get())
            try:
                for nombre, marca in self.s.actualizar_unidas(forzar):
                    self.avisar("unida", nombre, marca)
                ultimo = ""
                if self.s.logos and marcas != list(self.s.logos.mapa):
                    marcas = list(self.s.logos.mapa)
                    self.avisar("marcas")
            except Exception as ex:   # abierta en otro programa o disco sin acceso: se reintenta
                for item in forzar:
                    self.pedidas.put(item)
                if str(ex) != ultimo:
                    ultimo = str(ex)
                    self.avisar("error", f"Imagen unida: {ex}. Se reintentará.")
                self.fin.wait(3)


class Vigilante:
    """Un hilo por carpeta (una red caida no frena a la otra) y uno que procesa las fotos.
    avisar(evento, *datos): 'origen' (nombre, bien, texto) | 'llegando' (ruta) | 'foto' (registro) | 'error' (texto)."""

    def __init__(self, sesion, origenes, incluir_existentes=False, avisar=lambda *a: None, cada=CADA_SEG):
        self.s, self.origenes, self.avisar = sesion, origenes, avisar
        self.incluir, self.cada = incluir_existentes, cada
        self.cola, self.en_cola, self.espera = queue.PriorityQueue(), set(), {}
        self.turno = itertools.count()
        self.fin = threading.Event()
        self.hilos = [threading.Thread(target=self._vigilar, args=o, daemon=True) for o in origenes.items()]
        self.hilos.append(threading.Thread(target=self._procesar, daemon=True))

    def iniciar(self):
        for h in self.hilos:
            h.start()

    def detener(self):
        self.fin.set()

    def ocupado(self):
        return not self.fin.is_set() and bool(self.en_cola)

    def buscar_en(self, carpeta):
        """Busca en un hilo las fotos nuevas de una carpeta elegida a mano (tarjeta SD, fotos de antes)."""
        def buscar():
            try:
                hallados = {c: r for c, r in self.listar(carpeta, False).items()
                            if not dentro_de(r, self.s.destino) and not dentro_de(r, self.s.carpeta_unidas())}
                with self.s.candado:
                    nuevos = sorted((r, c) for c, r in hallados.items() if c not in self.s.vistos)
                self.avisar("halladas", carpeta, nuevos)
            except OSError as ex:
                self.avisar("error", f"No se pudo leer {carpeta}: {ex}")
        threading.Thread(target=buscar, daemon=True).start()

    def procesar_lista(self, nuevos):
        """Detras de las que llegan de la camara, que tienen prioridad."""
        with self.s.candado:
            for ruta, clave in nuevos:
                if clave not in self.en_cola:
                    self.en_cola.add(clave)
                    self.cola.put((1, next(self.turno), "Carpeta", ruta, clave))

    def listar(self, carpeta, estricto=True):
        """{clave: ruta} de las fotos de la carpeta y sus subcarpetas."""
        def fallo(e):
            if estricto:
                raise e
        hallados = {}
        for raiz, dirs, archivos in os.walk(carpeta, onerror=fallo):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for f in archivos:
                if f.lower().endswith(EXTS) and not f.startswith((".", "~")):
                    ruta = os.path.join(raiz, f)
                    try:
                        st = os.stat(ruta)
                    except FileNotFoundError:
                        continue
                    if st.st_size:
                        hallados[f"{ruta}|{st.st_size}|{int(st.st_mtime)}"] = ruta
        return hallados

    def revisar(self, nombre, carpeta, antes):
        """Una pasada: encola lo nuevo que no cambio desde la pasada anterior. Devuelve lo que vio."""
        ahora = self.listar(carpeta)
        clave_origen = os.path.normcase(os.path.abspath(carpeta))
        with self.s.candado:
            if clave_origen not in self.s.origenes:
                self.s.origenes.add(clave_origen)
                if not self.incluir:
                    self.s.omitidos |= set(ahora)
                self.s.guardar()
            for clave, ruta in sorted(ahora.items(), key=lambda x: x[1]):
                if (clave in antes and clave not in self.s.vistos and clave not in self.en_cola
                        and (self.incluir or clave not in self.s.omitidos)
                        and time.monotonic() >= self.espera.get(clave, 0)):
                    self.en_cola.add(clave)
                    self.cola.put((0, next(self.turno), nombre, ruta, clave))
        return set(ahora)

    def _vigilar(self, nombre, carpeta):
        antes = set()
        while not self.fin.is_set():
            try:
                antes = self.revisar(nombre, carpeta, antes)
                self.avisar("origen", nombre, True, "Conectada, esperando fotos")
            except Exception as ex:
                self.avisar("origen", nombre, False, f"Sin conexión: {getattr(ex, 'strerror', None) or ex}")
            self.fin.wait(self.cada)

    def _procesar(self):
        while not self.fin.is_set():
            try:
                _, _, nombre, ruta, clave = self.cola.get(timeout=0.3)
            except queue.Empty:
                continue
            self.procesar_una(nombre, ruta, clave)

    def procesar_una(self, nombre, ruta, clave):
        try:
            # leer la etiqueta tarda unos segundos: la foto se muestra antes
            r = self.s.agregar(ruta, clave, nombre, lambda: self.avisar("llegando", ruta))
            if r:
                self.avisar("foto", r)
        except Exception as ex:   # incompleta, red caida o disco lleno: se reintenta
            self.espera[clave] = time.monotonic() + REINTENTO_SEG
            self.avisar("error", f"{os.path.basename(ruta)}: {ex}.{' Se reintentará.' if nombre != 'Carpeta' else ''}")
        finally:
            with self.s.candado:
                self.en_cola.discard(clave)

