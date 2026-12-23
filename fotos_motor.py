"""Motor: lee etiquetas (OCR), agrupa fotos por ITEM, quita fondos y arma las 3 carpetas de salida."""
import gc, json, os, re, shutil, sys

import cv2
import numpy as np
from PIL import Image, ImageOps

EXTS = (".jpg", ".jpeg", ".png")
CARPETAS = ("1_ORIGINALES", "2_POR_ITEM", "3_UNIDAS")

# "ITEM NO: 100-9729", "Item #100-9721", "ITEMNO:465733", "TEMNO:465728" (OCR pierde la I), "ITEM NO: AP-301-003"
RE_ITEM = re.compile(r"I?TEM\s*(?:N[O0]\.?|#|NUM(?:ERO)?)?\s*[:#.]?\s*"
                     r"((?:(?!N[O0]-)[A-Z]{1,3}-)?[A-Z]{0,3}\d[A-Z0-9]*(?:-[A-Z0-9]+){0,2})", re.I)
COLORES = (r"NAVY\s*BLUE|BLACK|WHITE|GREY|GRAY|BEIGE|BROWN|BURGUNDY|TAUPE|BLUSH|ROSE|IVORY|SILVER"
           r"|GOLD|CHARCOAL|CREAM|NAVY|RED|BLUE|GREEN|PINK|PURPLE|YELLOW|ORANGE")
# codigos de las tarjetas colgantes, ej. DX191-1, DX147-7
RE_CODIGO = re.compile(r"(?<![A-Z0-9])([A-Z]{2}\d{3}-\d{1,2})(?![0-9])")
# etiquetas sin la palabra ITEM: codigo solo en su linea, ej. AP-300-003
RE_SOLO = re.compile(r"(?!(?:TEL|FAX|LOT|ISO|EXP|MFG|REF)-)([A-Z]{1,3}-\d{3}-\d{3,4})(" + COLORES + r")?")
# cualquier codigo con guion, valido solo si esta junto al numero del codigo de barras
RE_JUNTO = re.compile(r"(?!(?:TEL|FAX|LOT|LOTE|ISO|EXP|MFG|EN|ASTM|SIZE)-)(?=(?:\D*\d){3})[A-Z0-9]{2,8}(?:-[A-Z0-9]{1,8}){1,3}(?<!\dCM)(?<!\dMM)(?<!\dKG)(?<!\dML)(?<!\dOZ)(?<!\dPCS)")
RE_FECHA_TEL = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}-\d{1,2}-\d{2,4}|\d{3}-\d{3}-\d{4}|\d{3,4}-\d{4}-\d+")
RE_BARRAS = re.compile(r"\d{11,14}")
# numero de item suelto cuando el OCR lo separo de la palabra ITEM: 100-9729 o 465729
RE_NUMERO = re.compile(r"(?<![\d-])(\d{3}-\d{4}|\d{6})(?![\d-])")
# senales de que la foto es de una etiqueta aunque no se lea el item
RE_ETIQUETA = re.compile(r"rodeo\s*collection|made\s*in\s*p|rodeoimport|more\s*info|bolsa\s*de\s*dormir"
                         r"|c?amping\s*mat|colchoneta|I?TEM\s*N[O0]|item\s*#|(?<!\d)\d{11,14}(?!\d)", re.I)

def carpeta_app():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def listar_fotos(carpeta):
    return sorted(f for f in os.listdir(carpeta) if f.lower().endswith(EXTS) and not f.startswith(("_", ".")))


def leer_cv(ruta, reducir=2):
    """cv2.imread no acepta rutas con acentos en Windows: se lee con numpy."""
    flag = {1: cv2.IMREAD_COLOR, 2: cv2.IMREAD_REDUCED_COLOR_2, 4: cv2.IMREAD_REDUCED_COLOR_4}[reducir]
    return cv2.imdecode(np.fromfile(ruta, dtype=np.uint8), flag)


def abrir_pil(ruta, maximo):
    im = Image.open(ruta)
    im.draft("RGB", (maximo, maximo))
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((maximo, maximo))
    return im


# ------------------------------------------------------------------ OCR
class Lector:
    def __init__(self, trabajo):
        self.ruta_cache = os.path.join(trabajo, "ocr_cache.json")
        self.cache = json.load(open(self.ruta_cache, encoding="utf-8")) if os.path.exists(self.ruta_cache) else {}
        self.motor = None

    def lineas(self, carpeta, archivo):
        clave = f"{archivo}|{os.path.getsize(os.path.join(carpeta, archivo))}"
        if clave not in self.cache:
            if self.motor is None:
                from rapidocr_onnxruntime import RapidOCR
                self.motor = RapidOCR()
            img = leer_cv(os.path.join(carpeta, archivo), 2)
            res, _ = self.motor(img) if img is not None else (None, None)
            self.cache[clave] = [[[[float(x), float(y)] for x, y in b], t, float(s)] for b, t, s in (res or [])]
        return self.cache[clave]

    def guardar(self):
        json.dump(self.cache, open(self.ruta_cache, "w", encoding="utf-8"), ensure_ascii=False)


def buscar_item(lineas):
    t = " | ".join(l[1] for l in lineas)
    for s in (t, t.replace(" ", "")):
        m = RE_ITEM.search(s)
        if m:
            return _con_color(m.group(1).upper(), s[m.end():])
    m = RE_CODIGO.search(t.upper())
    if m:
        return m.group(1)
    solo = _codigo_solo(lineas)
    if solo:
        return solo
    if re.search(r"I?TEM\s*N|item|rodeo|collection", t, re.I):
        m = RE_NUMERO.search(t)
        if m:
            return m.group(1)
    return ""


def _codigo_solo(lineas):
    """Etiquetas que muestran el codigo sin la palabra ITEM, normalmente encima del codigo de barras."""
    centro = lambda b: np.mean(np.asarray(b, dtype=float).reshape(-1, 2), axis=0)
    codigos, barras = [], []
    for caja, texto, *_ in lineas:
        texto = re.sub(r"[\u2010-\u2015\u2212]", "-", re.sub(r"\s+", "", texto.upper()))
        if RE_BARRAS.fullmatch(texto):
            barras.append(caja)
        elif not RE_FECHA_TEL.fullmatch(texto):
            codigos.append((caja, texto))
    cercanos = []
    for barra in barras:
        if len(barra) < 4:
            continue
        ancho = max(np.linalg.norm(np.subtract(barra[i], barra[i + 1])) for i in range(3))
        for caja, texto in codigos:
            if len(caja) == 4 and RE_JUNTO.fullmatch(texto):
                distancia = np.linalg.norm(centro(caja) - centro(barra))
                if distancia <= ancho * 1.1:   # vale tambien con la etiqueta girada
                    cercanos.append((distancia / ancho, texto))
    if cercanos:
        return _con_color(min(cercanos)[1], "")
    hallados = {_con_color(texto, "") for _, texto in codigos if RE_SOLO.fullmatch(texto)}
    return hallados.pop() if len(hallados) == 1 else ""   # si hay varios distintos no se adivina


def _con_color(item, resto):
    """Cortinas: 'Item No.:173-029 TAUPE' -> '173-029 TAUPE' (el color distingue el item)."""
    norm = lambda c: re.sub(r"\s+", "", c.upper()).replace("NAVYBLUE", "NAVY-BLUE")
    m = re.match(r"\s*(" + COLORES + r")(?![A-Z])", resto, re.I)
    if m:
        return item + "-" + norm(m.group(1))
    m = re.search(r"(?<=\d)(" + COLORES + r")$", item)   # leido sin espacios: 173-029TAUPE
    if m:
        return item[:m.start()] + "-" + norm(m.group(1))
    return item


def es_etiqueta(lineas):
    return bool(RE_ETIQUETA.search(" | ".join(l[1] for l in lineas)))


# ------------------------------------------------------------------ ESCANEAR
def escanear(carpeta, trabajo, etiqueta_primero=False, progreso=lambda *a: None):
    os.makedirs(trabajo, exist_ok=True)
    fotos = listar_fotos(carpeta)
    lector = Lector(trabajo)
    filas = []
    for i, f in enumerate(fotos, 1):
        progreso(i, len(fotos), f"Leyendo etiqueta {i}/{len(fotos)}: {f}")
        lin = lector.lineas(carpeta, f)
        item = buscar_item(lin)
        filas.append({"archivo": f, "leido": item,
                      "tipo": "ETIQUETA" if item or es_etiqueta(lin) else "FOTO"})
        if i % 10 == 0:
            lector.guardar()
    lector.guardar()
    agrupar(filas, etiqueta_primero)
    return filas


def item_de(filas_grupo):
    """El item mas leido entre las fotos del grupo."""
    from collections import Counter
    c = Counter(r["leido"] for r in filas_grupo if r.get("leido"))
    return c.most_common(1)[0][0] if c else ""


def agrupar(filas, etiqueta_primero):
    """Arma productos: las fotos de etiqueta seguidas forman un bloque que cierra
    (o abre, si la etiqueta se fotografia primero) cada producto."""
    g, n = 0, len(filas)
    i = 0
    actual = []
    grupos = []
    while i < n:
        if filas[i]["tipo"] == "ETIQUETA":
            bloque = []
            leido = ""
            while i < n and filas[i]["tipo"] == "ETIQUETA":
                nuevo = filas[i].get("leido", "")
                if leido and nuevo and nuevo != leido:
                    break   # otro ITEM: es otro producto, no la misma etiqueta repetida
                leido = leido or nuevo
                bloque.append(filas[i])
                i += 1
            if etiqueta_primero:
                if actual:
                    grupos.append(actual)
                actual = bloque
            else:
                grupos.append(actual + bloque)
                actual = []
        else:
            actual.append(filas[i])
            i += 1
    if actual:
        grupos.append(actual)
    # productos seguidos con el mismo ITEM son el mismo producto (etiqueta fotografiada 2 veces)
    unidos = []
    for rs in grupos:
        if unidos and item_de(rs) and item_de(rs) == item_de(unidos[-1]):
            unidos[-1] = unidos[-1] + rs
        else:
            unidos.append(rs)
    grupos = unidos
    for g, rs in enumerate(grupos):
        item = item_de(rs)
        for r in rs:
            r["grupo"], r["item"] = g, item
            r["usar"] = "SI" if r["tipo"] == "FOTO" else "NO"


# ------------------------------------------------------------------ QUITAR FONDO (U2-Net)
def ruta_modelo():
    candidatos = [os.path.join(carpeta_app(), "modelos", "u2net.onnx"),
                  os.path.join(getattr(sys, "_MEIPASS", carpeta_app()), "modelos", "u2net.onnx"),
                  os.path.join(os.path.expanduser("~"), ".u2net", "u2net.onnx"),
                  os.path.join(os.path.expanduser("~"), ".rembg", "models", "u2net", "u2net.onnx")]
    return next((c for c in candidatos if os.path.exists(c)), None)


class QuitaFondo:
    def __init__(self):
        import onnxruntime as ort
        ruta = ruta_modelo()
        so = ort.SessionOptions()
        so.enable_cpu_mem_arena = False   # no acaparar memoria entre fotos
        self.s = ort.InferenceSession(ruta, so, providers=["CPUExecutionProvider"]) if ruta else None

    def __call__(self, im):
        """im: PIL RGB -> PIL RGBA recortado al producto."""
        if self.s is None:
            return im.convert("RGBA")
        x = np.asarray(im.resize((320, 320), Image.LANCZOS), dtype=np.float32)
        x = x / max(float(x.max()), 1e-6)
        x = (x - (0.485, 0.456, 0.406)) / (0.229, 0.224, 0.225)
        x = x.transpose(2, 0, 1)[None].astype(np.float32)
        p = self.s.run(None, {self.s.get_inputs()[0].name: x})[0][0, 0]
        p = (p - p.min()) / (p.max() - p.min() + 1e-8)
        mask = Image.fromarray((p * 255).astype(np.uint8)).resize(im.size, Image.LANCZOS)
        out = im.convert("RGBA")
        out.putalpha(mask)
        caja = mask.point(lambda v: 255 if v > 40 else 0).getbbox()
        return out.crop(caja) if caja else out


# ------------------------------------------------------------------ IMAGEN UNIDA
class Huella:
    """Forma y color de un recorte, para detectar fotos repetidas del mismo producto."""
    def __init__(self, pieza):
        arr = np.asarray(pieza.convert("RGBA").resize((96, 96), Image.BILINEAR))
        self.mask = arr[..., 3] > 128
        self.aspecto = pieza.width / max(pieza.height, 1)
        hsv = cv2.cvtColor(np.ascontiguousarray(arr[..., :3]), cv2.COLOR_RGB2HSV)
        self.hist = cv2.calcHist([hsv], [0, 1, 2], self.mask.astype(np.uint8) * 255,
                                 [12, 4, 4], [0, 180, 0, 256, 0, 256])
        cv2.normalize(self.hist, self.hist, 1, 0, cv2.NORM_L1)

    def comparar(self, otra):
        """Devuelve (forma 0..1, diferencia de color 0..1)."""
        if abs(np.log(self.aspecto / otra.aspecto)) > 0.25:
            return 0.0, 1.0
        u = (self.mask | otra.mask).sum()
        forma = (self.mask & otra.mask).sum() / u if u else 0.0
        return forma, cv2.compareHist(self.hist, otra.hist, cv2.HISTCMP_BHATTACHARYYA)


def es_repetida(h1, h2, forma_min=0.70, color_max=0.30):
    forma, color = h1.comparar(h2)
    return forma >= forma_min and color <= color_max


def distintas(piezas):
    """Indices de las piezas no repetidas: una foto por empaque/producto; colores distintos se conservan."""
    huellas, quedan = [], []
    for i, p in enumerate(piezas):
        h = Huella(p)
        if not any(es_repetida(h, o) for o in huellas):
            huellas.append(h)
            quedan.append(i)
    return quedan


def _pegar(lienzo, pieza, x, y, w, h):
    pieza = pieza.copy()
    pieza.thumbnail((w, h), Image.LANCZOS)
    pos = (x + (w - pieza.width) // 2, y + (h - pieza.height) // 2)
    lienzo.paste(pieza, pos, pieza if pieza.mode == "RGBA" else None)


def componer(piezas, S=2000, arriba=0):
    """Todas las piezas en una cuadricula sobre fondo blanco cuadrado; 'arriba' deja libre esa franja (logo)."""
    lienzo = Image.new("RGB", (S, S), "white")
    m = int(S * 0.03)
    n = len(piezas)
    cols = 1 if n == 1 else 2 if n <= 4 else 3
    filas = (n + cols - 1) // cols
    cw, ch = (S - m * (cols + 1)) // cols, (S - arriba - m * (filas + 1)) // filas
    for i, p in enumerate(piezas):
        f = i // cols
        en_fila = min(cols, n - f * cols)  # la ultima fila incompleta se centra
        dx = (cols - en_fila) * (cw + m) // 2
        _pegar(lienzo, p, m + dx + (i % cols) * (cw + m), arriba + m + f * (ch + m), cw, ch)
    return lienzo


# ------------------------------------------------------------------ PROCESAR
def nombre_archivo(item):
    """ITEM tal como queda en el nombre de los archivos: '173-029 TAUPE' -> '173-029-TAUPE'."""
    return re.sub(r"\s+", "-", re.sub(r'[\\/:*?"<>|]', "_", item).strip())


def _item_de_archivo(carpeta, archivo):
    nombre = os.path.splitext(archivo)[0]
    return nombre if carpeta == CARPETAS[2] else re.sub(r"_(?:ETIQUETA(?:_\d+)?|\d+)$", "", nombre)


def anteriores(salida, items):
    """Archivos de 2_POR_ITEM y 3_UNIDAS cuyo ITEM no es de esta revision (generaciones viejas)."""
    actuales = {nombre_archivo(i).casefold() for i in items}
    return [(c, f) for c in CARPETAS[1:] if os.path.isdir(os.path.join(salida, c))
            for f in listar_fotos(os.path.join(salida, c))
            if _item_de_archivo(c, f).casefold() not in actuales]


def apartar(salida, archivos):
    """Mueve (no borra) archivos viejos a _trabajo/anteriores para que no entren al lote."""
    for c, f in archivos:
        destino = os.path.join(salida, "_trabajo", "anteriores", c)
        os.makedirs(destino, exist_ok=True)
        os.replace(os.path.join(salida, c, f), os.path.join(destino, f))


def procesar(filas, carpeta, salida, max_union=6, tam=2000, sin_repetidas=True, solo_producto=False,
             recortar=True, progreso=lambda *a: None):
    """1_ORIGINALES: todo. 2_POR_ITEM: renombradas (todas, o solo producto sin repetidas).
    3_UNIDAS: una imagen por item con las fotos marcadas para usar."""
    d_orig, d_item, d_union = (os.path.join(salida, c) for c in CARPETAS)
    for d in (d_orig, d_item, d_union):
        os.makedirs(d, exist_ok=True)

    grupos = {}
    for r in filas:
        item = nombre_archivo(r.get("item", ""))
        if item:
            grupos.setdefault(item, []).append(r)
    total = len(filas) + len(grupos)
    paso = 0

    for r in filas:
        paso += 1
        progreso(paso, total, f"Copiando original {r['archivo']}")
        src, dst = os.path.join(carpeta, r["archivo"]), os.path.join(d_orig, r["archivo"])
        if not (os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src)):
            shutil.copy2(src, dst)

    qf = QuitaFondo() if (recortar or sin_repetidas) else None
    errores = []
    for item, rs in grupos.items():
        paso += 1
        progreso(paso, total, f"Procesando {item} ({len(rs)} fotos)")
        try:
            _procesar_item(item, rs, carpeta, d_item, d_union, qf, max_union, tam,
                           sin_repetidas, solo_producto, recortar)
        except Exception as ex:   # un producto con problema no detiene a los demas
            errores.append(f"{item}: {type(ex).__name__} {ex}")
        gc.collect()
    return errores


def _procesar_item(item, rs, carpeta, d_item, d_union, qf, max_union, tam,
                   sin_repetidas, solo_producto, recortar):
    if True:
        for f in os.listdir(d_item):  # limpiar una generacion anterior de este item
            if f.startswith(item + "_"):
                os.remove(os.path.join(d_item, f))
        fotos = [r for r in rs if r["tipo"] == "FOTO" and r.get("usar", "SI") == "SI"]
        ruta = lambda r, mx: abrir_pil(os.path.join(carpeta, r["archivo"]), mx)
        if sin_repetidas:   # comparar en version chica: ahorra mucha memoria
            elegidas = distintas([qf(ruta(r, 640)) for r in fotos])
        else:
            elegidas = list(range(len(fotos)))

        if solo_producto:
            copiar = [(fotos[k], f"{item}_{n:02d}") for n, k in enumerate(elegidas, 1)]
        else:
            copiar, nf, ne = [], 0, 0
            for r in rs:
                if r["tipo"] == "ETIQUETA":
                    ne += 1
                    copiar.append((r, f"{item}_ETIQUETA{'' if ne == 1 else '_' + str(ne)}"))
                else:
                    nf += 1
                    copiar.append((r, f"{item}_{nf:02d}"))
        for r, nombre in copiar:
            ext = os.path.splitext(r["archivo"])[1]
            shutil.copy2(os.path.join(carpeta, r["archivo"]), os.path.join(d_item, nombre + ext))

        if elegidas:
            piezas = []
            for k in elegidas[:max_union]:   # solo las que van en la imagen, una a una
                im = ruta(fotos[k], 1400)
                piezas.append(qf(im) if recortar else im)  # sin recortar: la foto completa
            componer(piezas, tam).save(os.path.join(d_union, f"{item}.jpg"), quality=92)
