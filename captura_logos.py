"""Reconoce la marca en el texto leido de las fotos y pega el logo original arriba a la izquierda."""
import difflib, functools, os, re, shutil, time, unicodedata

from PIL import Image

# archivos cuyo nombre no dice la marca
NOMBRES = {"recurso17png": "SUNFLAME BBQ", "recurso18png": "RODEO IMPORT", "recurso21png": "FINECASA VERDE"}
# solo a mano: 'Rodeo' sale en todas las etiquetas y el verde es otra version de Finecasa
SOLO_A_MANO = {"RODEO IMPORT", "FINECASA VERDE"}
# otros textos que acompanan a cada logo
FRASES = {"FINECASA": ("siempreentuhogar",), "ACENOX": ("homeprocooking",), "RCR": ("cristalleriaitaliana",),
          "RIALTO": ("crystalart",), "DISCOVERY EXPEDITION": ("discovery",), "SUNFLAME BBQ": ("sunflame",),
          "LUXURY HOME LINENS": ("homelinens",), "MARANELO": ("maranello",)}
CADA_SEG = 60


def _plano(texto):
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]", "", t).replace("0", "o").replace("1", "l")


def _parecido(linea, frase):
    """Mejor parecido de la frase dentro de la linea (el OCR suele fallar en una letra)."""
    n = len(frase)
    return max((difflib.SequenceMatcher(None, linea[i:i + n], frase).ratio()
                for i in range(max(len(linea) - n, 0) + 1)), default=0)


@functools.lru_cache(maxsize=20000)
def reconocer(textos, marcas):
    """Marca que aparece en las lineas leidas, o ''. textos y marcas: tuplas."""
    lineas = [p for p in map(_plano, textos) if p]
    junto = "".join(lineas)
    palabras = {_plano(w) for t in textos if len(t.split()) <= 3 for w in t.split()}
    mejor, puntos = "", 0.0
    for marca in marcas:
        base = re.sub(r"\s*\d+$", "", marca)
        if marca in SOLO_A_MANO or base != marca and base in marcas:   # 'MARCA2' es otra version de MARCA
            continue
        for frase in (_plano(marca), *FRASES.get(marca, ())):
            if len(frase) < 6:   # LAV, RAF, RCR: solo como palabra suelta, para no hallarlas dentro de otra
                p = 0.95 if frase in palabras else 0
            elif frase in junto:
                p = 1 + len(frase) / 100
            else:
                p = max((_parecido(x, frase) for x in lineas), default=0) if len(frase) >= 8 else 0
                p = p if p >= 0.87 else 0
            if p > puntos:
                mejor, puntos = marca, p
    return mejor


class Logos:
    """Logos de una carpeta (normalmente de red), con copia local por si la red no responde."""

    def __init__(self, carpeta, copia):
        self.carpeta, self.copia, self.mapa, self._leido, self.listos = carpeta, copia, {}, None, False

    def refrescar(self):
        if self._leido is not None and time.monotonic() - self._leido < CADA_SEG:
            return
        self._leido = time.monotonic()
        try:
            os.makedirs(self.copia, exist_ok=True)
            vigentes = {f for f in os.listdir(self.carpeta) if f.lower().endswith((".png", ".webp", ".jpg", ".jpeg"))}
            for f in vigentes:
                a, b = os.path.join(self.carpeta, f), os.path.join(self.copia, f)
                sa = os.stat(a)
                if not os.path.exists(b) or (os.path.getsize(b), int(os.path.getmtime(b))) != (sa.st_size, int(sa.st_mtime)):
                    shutil.copy2(a, b)
            for f in set(os.listdir(self.copia)) - vigentes:
                os.remove(os.path.join(self.copia, f))
        except OSError:
            pass   # sin red: se usan los de la copia
        try:
            archivos = sorted(os.listdir(self.copia))
        except OSError:
            archivos = []
        mapa = {}   # se cambia de una vez: la ventana lo lee desde otro hilo
        for f in archivos:
            base = os.path.splitext(f)[0]
            nombre = NOMBRES.get(re.sub(r"[\s_-]+", "", base).lower()) or re.sub(r"[\s_-]+", " ", base).strip().upper()
            if nombre in mapa:   # dos archivos de la misma marca: el segundo se elige a mano por su nombre
                nombre = base.strip().upper()
            mapa.setdefault(nombre, os.path.join(self.copia, f))
        self.mapa, self.listos = mapa, True

    def firma(self, marca):
        """Cambia si cambia el archivo del logo: asi se rehacen las unidas."""
        ruta = self.mapa.get(marca)
        return f"{marca}|{os.path.getsize(ruta)}|{int(os.path.getmtime(ruta))}" if ruta else ""

    def imagen(self, marca, ancho, alto):
        with Image.open(self.mapa[marca]) as im:
            im = im.convert("RGBA")
        caja = im.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox()
        im = im.crop(caja) if caja else im
        escala = min(ancho / im.width, alto / im.height, 3)
        return im.resize((max(round(im.width * escala), 1), max(round(im.height * escala), 1)), Image.Resampling.LANCZOS)
