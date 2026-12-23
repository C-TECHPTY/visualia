"""Busca en una carpeta (o servidor) las fotos de los ITEM de un Excel y las copia listas para Visualia.

Sustituye a Rodeo Image Extractor. Los originales solo se leen, nunca se mueven ni se modifican.
"""
from __future__ import annotations

import csv
import io
import os
import re
import shutil
from bisect import bisect_left
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

from catalog_core import SUPPORTED_EXTENSIONS
from product_sources import header, sheets

COLUMNAS = ("item", "referencia", "sku", "codigo")
PRIORIDAD = (".jpg", ".jpeg", ".png", ".webp")
VISTAS = "frente|frontal|atras|reverso|lateral|detalle|empaque|caja|uso|vista|front|back|side|detail|package"
# Otras fotos del mismo ITEM: ITEM_01, ITEM (2), ITEM-frente. "ITEM-1" NO: suele ser otro ITEM (DX191-1).
RE_VARIANTE = re.compile(rf"(?:_\d{{1,2}}|\s*\(\d{{1,2}}\)|[ _-](?:{VISTAS})(?:[ _-]?\d{{1,2}})?)$", re.I)
RE_ETIQUETA = re.compile(r"_ETIQUETA(?:_\d+)?$", re.I)
REPORTE = "imagenes_no_encontradas.xlsx"


class Cancelado(Exception):
    pass


@dataclass
class Resultado:
    item: str
    fotos: list[Path] = field(default_factory=list)      # origen
    copiadas: list[Path] = field(default_factory=list)
    parecidas: list[str] = field(default_factory=list)
    aviso: str = ""
    error: str = ""


def clave(texto: str) -> str:
    """Mismo ITEM aunque cambien mayúsculas, espacios, barras o guiones: '173/029 Taupe' = '173-029-TAUPE'."""
    return re.sub(r"[^\w]+|_+", "-", texto.casefold()).strip("-")


def nombre(item: str) -> str:
    """Nombre de archivo del ITEM. '_' queda reservado para el número de foto."""
    limpio = re.sub(r"\s+", "-", re.sub(r'[\\/:*?"<>|]+', "-", item)).strip(" .-")
    return re.sub(r"_(?=\d+$)", "-", limpio) or "SIN-NOMBRE"


# ------------------------------------------------------------------ Excel
class _Tablas(HTMLParser):
    """Muchos sistemas exportan '.xls' que en realidad son tablas HTML."""
    def __init__(self):
        super().__init__()
        self.tablas, self.celda = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tablas.append([])
        elif tag == "tr" and self.tablas:
            self.tablas[-1].append([])
        elif tag in ("td", "th") and self.tablas and self.tablas[-1]:
            self.celda = []

    def handle_data(self, data):
        if self.celda is not None:
            self.celda.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.celda is not None:
            self.tablas[-1][-1].append("".join(self.celda).strip())
            self.celda = None


def _texto(datos: bytes) -> str:
    if datos[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return datos.decode("utf-16")
    try:
        return datos.decode("utf-8-sig")
    except UnicodeDecodeError:
        return datos.decode("cp1252", errors="replace")


def _hojas(ruta: Path):
    extension = ruta.suffix.lower()
    if extension in (".xlsx", ".xlsm"):
        return sheets(ruta)
    datos = ruta.read_bytes()
    if datos[:4] == b"PK\x03\x04":
        raise ValueError("El archivo es un Excel moderno con extensión .xls: renómbralo a .xlsx.")
    if datos[:4] == b"\xd0\xcf\x11\xe0":
        import xlrd
        libro = xlrd.open_workbook(file_contents=datos)

        def valor(c):  # Excel guarda 465733 como 465733.0
            return str(int(c.value)) if c.ctype == xlrd.XL_CELL_NUMBER and c.value == int(c.value) else str(c.value).strip()
        return [(h.name, [[valor(c) for c in h.row(i)] for i in range(h.nrows)]) for h in libro.sheets()]
    texto = _texto(datos)
    if "<table" in texto.lower():
        lector = _Tablas()
        lector.feed(texto)
        return [(f"Tabla {i}", t) for i, t in enumerate(lector.tablas, 1)]
    primera = next((linea for linea in texto.splitlines() if linea.strip()), "")
    separador = max("\t;,", key=primera.count)
    return [("Texto", list(csv.reader(io.StringIO(texto, newline=""), delimiter=separador)))]


def leer_items(ruta: Path, columna: str = "") -> tuple[list[str], str]:
    """ITEM únicos y una descripción de dónde se leyeron."""
    if ruta.suffix.lower() not in (".xlsx", ".xlsm", ".xls", ".csv"):
        raise ValueError("Usa un archivo XLSX, XLSM, XLS o CSV.")
    hojas = _hojas(ruta)
    for buscada in ([header(columna)] if columna else COLUMNAS):
        for hoja, filas in hojas:
            for i, fila in enumerate(filas[:30]):   # el encabezado puede ir debajo de un título
                nombres = [header(str(c).replace("\x00", "")) for c in fila]
                if buscada not in nombres:
                    continue
                k, items = nombres.index(buscada), {}
                for otra in filas[i + 1:]:
                    item = str(otra[k]).replace("\x00", "").strip() if k < len(otra) else ""
                    if clave(item):
                        items.setdefault(clave(item), item)
                if items:
                    return list(items.values()), f"hoja {hoja}, columna {str(fila[k]).strip()}"
    raise ValueError("No encontré una columna ITEM, Referencia, SKU o Código con datos.")


# ------------------------------------------------------------------ buscar
def derivadas(salida: Path) -> tuple[Path, Path]:
    """Carpetas hermanas: fotos apartadas y resultados de Visualia. Nunca son fotos de origen."""
    return salida.with_name(salida.name + "_anteriores"), salida.with_name(salida.name + "_VISUALIA")


def indexar(carpeta: Path, avance=lambda n: None, cancelado=lambda: False, excluir: Path | None = None) -> list[str]:
    """Todas las fotos de la carpeta y sus subcarpetas (se recorre una sola vez).

    Son textos y no Path: el servidor tiene más de 700,000 fotos."""
    if not carpeta.is_dir():
        raise FileNotFoundError(f"No se puede abrir la carpeta de fotos:\n{carpeta}\n\n"
                                "Si está en el servidor, revisa la conexión de red.")
    fuera = {os.path.normcase(os.path.abspath(p)) for p in ((excluir, *derivadas(excluir)) if excluir else ())}
    fotos, pendientes, fallo, vistos = [], [str(carpeta)], None, 0
    while pendientes:
        try:
            with os.scandir(pendientes.pop()) as entradas:
                for e in entradas:   # una sola carpeta del servidor puede tener decenas de miles de fotos
                    vistos += 1
                    if vistos % 200 == 0:
                        if cancelado():
                            raise Cancelado
                        avance(len(fotos))
                    if e.is_dir(follow_symlinks=False):
                        # ".AppleDouble" y similares guardan archivos .jpg que no son fotos.
                        if not e.name.startswith(".") and os.path.normcase(os.path.abspath(e.path)) not in fuera:
                            pendientes.append(e.path)
                    elif os.path.splitext(e.name)[1].lower() in SUPPORTED_EXTENSIONS and not e.name.startswith("._"):
                        fotos.append(e.path)
        except OSError as ex:   # subcarpeta sin permiso: se sigue con las demás
            fallo = fallo or ex
        if cancelado():
            raise Cancelado
    if fallo and not fotos:
        raise OSError(f"No se pudo leer la carpeta: {fallo}")
    avance(len(fotos))
    return fotos


def buscar(items: list[str], fotos: list[str], todas: bool) -> list[Resultado]:
    """todas=False: una foto por ITEM. todas=True: también ITEM_01, ITEM (2), ITEM-frente..."""
    propios = {clave(i) for i in items}
    exactas: dict[str, list[Path]] = {}
    variantes: dict[str, list[Path]] = {}
    nombres: dict[str, str] = {}
    for ruta in fotos:
        archivo = os.path.basename(ruta)
        tronco = os.path.splitext(archivo)[0]
        k = clave(tronco)
        nombres.setdefault(k, archivo)
        if k in propios:
            exactas.setdefault(k, []).append(Path(ruta))
            continue
        if RE_ETIQUETA.search(tronco):
            continue
        base = RE_VARIANTE.sub("", tronco)
        if base != tronco and clave(base) in propios:
            variantes.setdefault(clave(base), []).append(Path(ruta))

    def orden(foto: Path):
        extension = foto.suffix.lower()
        return PRIORIDAD.index(extension) if extension in PRIORIDAD else 99, len(foto.parts), str(foto).casefold()

    resultados, claves_fotos = [], sorted(nombres)
    for item in items:
        k, r = clave(item), Resultado(item)
        iguales = sorted(exactas.get(k, []), key=orden)
        vistas: dict[str, Path] = {}
        for f in sorted(variantes.get(k, []), key=orden):       # la misma foto repetida en otra subcarpeta no se envía dos veces
            vistas.setdefault(clave(f.stem), f)
        r.fotos = iguales[:1] + [vistas[v] for v in sorted(vistas)]
        if not todas:
            r.fotos = r.fotos[:1]
        if len(iguales) > 1:
            r.aviso = f"Hay {len(iguales)} fotos con ese nombre; se usó la de {iguales[0].parent}"
        if not r.fotos:
            desde = bisect_left(claves_fotos, k + "-")
            r.parecidas = [nombres[c] for c in claves_fotos[desde:desde + 5] if c.startswith(k + "-")]
        resultados.append(r)
    return resultados


# ------------------------------------------------------------------ copiar
def _copiar(origen: Path, destino: Path) -> None:
    datos = origen.stat()
    if destino.exists():
        ya = destino.stat()
        if ya.st_size == datos.st_size and abs(ya.st_mtime - datos.st_mtime) < 3:
            return   # ya estaba de una extracción anterior
    temporal = destino.with_name(destino.name + ".tmp")
    try:
        shutil.copy2(origen, temporal)
        if temporal.stat().st_size != datos.st_size:
            raise OSError("la copia quedó incompleta")
        os.replace(temporal, destino)
    finally:
        temporal.unlink(missing_ok=True)


def sobrantes(resultados: list[Resultado], salida: Path) -> list[Path]:
    """Fotos de una extracción anterior que no pertenecen a esta."""
    actuales = {os.path.normcase(c) for r in resultados for c in r.copiadas}
    return sorted(f for f in salida.rglob("*") if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
                  and os.path.normcase(f) not in actuales)


def apartar(archivos: list[Path], salida: Path) -> None:
    for f in archivos:
        destino = derivadas(salida)[0] / f.relative_to(salida)
        n, final = 2, destino
        while final.exists():
            final, n = destino.with_name(f"{destino.stem}_{n}{destino.suffix}"), n + 1
        final.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(f, final)


def copiar(resultados: list[Resultado], salida: Path, por_carpeta: bool = False,
           avance=lambda i, r: None, cancelado=lambda: False) -> None:
    """ITEM.jpg, o ITEM_01.jpg, ITEM_02.jpg cuando hay varias."""
    salida.mkdir(parents=True, exist_ok=True)
    for i, r in enumerate(resultados):
        if cancelado():
            raise Cancelado
        base = nombre(r.item)
        carpeta = salida / base if por_carpeta else salida
        for n, foto in enumerate(r.fotos, 1):
            final = carpeta / (f"{base}_{n:02d}" if len(r.fotos) > 1 else base)
            final = final.with_name(final.name + foto.suffix.lower())
            try:
                carpeta.mkdir(exist_ok=True)
                _copiar(foto, final)
                r.copiadas.append(final)
            except OSError as ex:   # una foto bloqueada no detiene el resto
                r.error = f"No se pudo copiar {foto.name}: {ex}"
        avance(i, r)
    _reporte(resultados, salida / REPORTE)


def _reporte(resultados: list[Resultado], ruta: Path) -> None:
    faltan = [r for r in resultados if not r.copiadas or r.error]
    if not faltan:
        ruta.unlink(missing_ok=True)   # el reporte de una extracción anterior ya no vale
        return
    from openpyxl import Workbook
    libro = Workbook()
    hoja = libro.active
    hoja.title = "No encontradas"
    hoja.append(["item_original", "nombre_buscado", "fotos_parecidas", "error"])
    for r in faltan:
        hoja.append([r.item, nombre(r.item), ", ".join(r.parecidas), r.error])
    for fila in hoja.iter_rows(min_row=2):
        for c in fila:
            c.data_type = "s"   # nunca como fórmula
    for letra, ancho in zip("ABCD", (24, 24, 60, 50)):
        hoja.column_dimensions[letra].width = ancho
    libro.save(ruta)
