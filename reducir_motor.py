"""Baja el peso de fotos por lote sin deformarlas (sustituye a ImageOptimizer Pro).

El nombre (ITEM) nunca cambia, los originales nunca se pierden y una foto que ya cumple no se recomprime.
"""
from __future__ import annotations

import io
import os
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageCms, ImageOps

from catalog_core import SUPPORTED_EXTENSIONS

PESO, MITAD, CALIDAD = "Peso máximo por foto", "Reducir a la mitad del peso", "Calidad fija"
AUTO, IGUAL, JPG, WEBP = "Automático (recomendado)", "Igual que el original", "JPG", "WEBP"
REDUCIDA, CUMPLE, SIN_MEJORA, ERROR = "REDUCIDA", "YA CUMPLE", "SIN MEJORA", "ERROR"
CALIDAD_INICIAL, LADO_MINIMO = 92, 200
EXTENSION = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}


@dataclass(frozen=True)
class Ajustes:
    modo: str = PESO
    max_mb: float = 2.0
    calidad: int = 85
    lado_max: int = 0            # 0 = conservar dimensiones
    formato: str = AUTO          # AUTO: fotos a JPG; conserva PNG/WEBP y la transparencia
    metadatos: bool = False
    achicar_si_falta: bool = True  # si la calidad mínima no alcanza el peso, baja dimensiones
    calidad_min: int = 60


@dataclass
class Resultado:
    origen: Path
    salida: Path
    antes: int
    despues: int
    dim_antes: tuple[int, int] = (0, 0)
    dim_despues: tuple[int, int] = (0, 0)
    calidad: int | None = None
    estado: str = REDUCIDA
    aviso: str = ""


def peso(tamano: int) -> str:
    return f"{tamano / 1024 / 1024:.2f} MB" if tamano >= 1024 * 1024 else f"{tamano / 1024:.0f} KB"


def listar(carpeta: Path, subcarpetas: bool = False) -> list[Path]:
    rutas = carpeta.rglob("*") if subcarpetas else carpeta.iterdir()
    return sorted(r for r in rutas if r.is_file() and r.suffix.lower() in SUPPORTED_EXTENSIONS)


def _tiene_alfa(im: Image.Image) -> bool:
    if im.mode == "P":
        return "transparency" in im.info
    return "A" in im.getbands() and im.getchannel("A").getextrema()[0] < 255


def _a_srgb(im: Image.Image, alfa: bool) -> Image.Image:
    """Pasa a RGB; con otro perfil (Adobe RGB, CMYK) convierte los colores para que no se vean apagados."""
    perfil = im.info.get("icc_profile")
    canal = im.convert("RGBA").getchannel("A") if alfa else None
    rgb = None
    if perfil and im.mode in ("RGB", "RGBA", "CMYK"):
        try:
            origen = ImageCms.ImageCmsProfile(io.BytesIO(perfil))
            if "srgb" not in ImageCms.getProfileDescription(origen).lower():
                base = im if im.mode == "CMYK" else im.convert("RGB")
                rgb = ImageCms.profileToProfile(base, origen, ImageCms.createProfile("sRGB"), outputMode="RGB")
        except (ImageCms.PyCMSError, OSError, ValueError):
            rgb = None
    rgb = rgb or im.convert("RGB")
    if canal is not None:
        rgb = rgb.convert("RGBA")
        rgb.putalpha(canal)
    rgb.info.pop("icc_profile", None)
    return rgb


def _formato(origen: str, ajustes: Ajustes, alfa: bool) -> str:
    if ajustes.formato in (JPG, WEBP):
        return "JPEG" if ajustes.formato == JPG else "WEBP"
    if origen in ("JPEG", "MPO"):
        return "JPEG"
    if origen == "WEBP" or (origen == "PNG" and ajustes.formato == IGUAL):
        return origen
    return "PNG" if alfa else "JPEG"


def _codificar(im: Image.Image, formato: str, calidad: int, exif: bytes) -> bytes:
    opciones = {"JPEG": dict(quality=calidad, optimize=True, progressive=True),
                "WEBP": dict(quality=calidad, method=4), "PNG": dict(optimize=True)}[formato]
    buffer = io.BytesIO()
    im.save(buffer, formato, **opciones, **({"exif": exif} if exif else {}))
    return buffer.getvalue()


def _mejor_calidad(im, formato, objetivo, inicial, minima, exif) -> tuple[bytes, int | None]:
    """La mayor calidad que entra en el objetivo; si ninguna entra, la mínima."""
    datos = _codificar(im, formato, inicial, exif)
    if formato == "PNG":
        return datos, None
    if objetivo is None or len(datos) <= objetivo:
        return datos, inicial
    mejor, bajo, alto = None, minima, inicial - 1
    while bajo <= alto:
        medio = (bajo + alto) // 2
        datos = _codificar(im, formato, medio, exif)
        if len(datos) <= objetivo:
            mejor, bajo = (datos, medio), medio + 1
            if len(datos) >= objetivo * 0.93:  # ya aprovecha el peso: otra vuelta no se notaría
                break
        else:
            alto = medio - 1
    return mejor or (_codificar(im, formato, minima, exif), minima)


def comprimir(origen: Path, ajustes: Ajustes) -> tuple[bytes | None, str, Resultado]:
    """Devuelve (datos, extensión, resultado). datos=None significa: conservar el archivo original."""
    antes = origen.stat().st_size
    objetivo = {PESO: int(ajustes.max_mb * 1024 * 1024), MITAD: antes // 2}.get(ajustes.modo)
    with Image.open(origen) as abierta:
        res = Resultado(origen, origen, antes, antes)
        formato_origen = abierta.format or ""
        if formato_origen in ("PNG", "WEBP") and getattr(abierta, "is_animated", False):
            res.dim_antes = res.dim_despues = abierta.size
            res.estado, res.aviso = SIN_MEJORA, "Es una animación: se conserva igual."
            return None, origen.suffix, res
        im = ImageOps.exif_transpose(abierta)
        res.dim_antes = res.dim_despues = im.size
        alfa = _tiene_alfa(im)
        formato = _formato(formato_origen, ajustes, alfa)
        pedido = ajustes.formato in (JPG, WEBP) and formato != formato_origen.replace("MPO", "JPEG")
        achicar = 0 < ajustes.lado_max < max(im.size)
        if ajustes.modo == PESO and antes <= objetivo and not achicar and not pedido:
            res.estado = CUMPLE
            return None, origen.suffix, res

        exif = im.getexif().tobytes() if ajustes.metadatos else b""
        if len(exif) > 65000:  # límite del formato JPEG
            exif, res.aviso = b"", "Los metadatos eran demasiado grandes y no se copiaron."
        im = _a_srgb(im, alfa)
    if alfa and formato == "JPEG":
        fondo = Image.new("RGB", im.size, "white")
        fondo.paste(im, mask=im.getchannel("A"))
        im, res.aviso = fondo, "La transparencia pasó a fondo blanco."
    if achicar:
        im.thumbnail((ajustes.lado_max, ajustes.lado_max), Image.Resampling.LANCZOS)

    inicial = ajustes.calidad if ajustes.modo == CALIDAD else CALIDAD_INICIAL
    minima = min(ajustes.calidad_min, inicial)
    datos, res.calidad = _mejor_calidad(im, formato, objetivo, inicial, minima, exif)
    completa = im
    while objetivo and len(datos) > objetivo and ajustes.achicar_si_falta and min(im.size) > LADO_MINIMO:
        escala = min(0.9, (objetivo / len(datos)) ** 0.5)
        escala = max(escala, LADO_MINIMO / min(im.size))
        tamano = tuple(max(1, round(im.size[i] * escala)) for i in (0, 1))
        im = completa.resize(tamano, Image.Resampling.LANCZOS)
        datos, res.calidad = _mejor_calidad(im, formato, objetivo, inicial, minima, exif)

    if len(datos) >= antes and not achicar and not pedido:
        res.estado, res.calidad = SIN_MEJORA, None
        res.aviso = "Comprimirla la haría más pesada: se conserva igual."
        return None, origen.suffix, res
    res.despues, res.dim_despues = len(datos), im.size
    if objetivo and len(datos) > objetivo:
        res.aviso = "No alcanzó el peso pedido" + (
            ": un PNG no baja de calidad, prueba con formato JPG." if formato == "PNG" else " sin dañar la foto.")
    extension = EXTENSION[formato]
    mismo = {".jpeg": ".jpg"}.get(origen.suffix.lower(), origen.suffix.lower()) == extension
    return datos, origen.suffix if mismo else extension, res


def _libre(ruta: Path) -> Path:
    n, candidata = 2, ruta
    while candidata.exists():
        candidata, n = ruta.with_name(f"{ruta.stem}_{n}{ruta.suffix}"), n + 1
    return candidata


def carpeta_respaldo(base: Path) -> Path:
    return base.with_name(base.name + "_originales")


def existentes(archivos: list[Path], base: Path, salida: Path) -> int:
    """Cuántas fotos ya tienen un resultado con ese nombre en la carpeta de salida."""
    return sum(any((salida / a.relative_to(base)).with_suffix(e).exists()
                   for e in {a.suffix, *EXTENSION.values()}) for a in archivos)


def _procesar_uno(origen: Path, base: Path, salida: Path | None, ajustes: Ajustes, ocupados: set) -> Resultado:
    datos, extension, res = comprimir(origen, ajustes)
    if salida is None and datos is None:
        return res
    destino = (origen if salida is None else salida / origen.relative_to(base)).with_suffix(extension)
    if extension.lower() != origen.suffix.lower() and str(destino).casefold() in ocupados:
        # A1.png y A1.jpg en la misma carpeta: ninguna debe pisar a la otra.
        destino = destino.with_name(f"{origen.stem}_{origen.suffix[1:].lower()}{extension}")
        if salida is None:
            destino = _libre(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporal = destino.with_name(destino.name + ".tmp")
    try:
        if datos is None:
            shutil.copy2(origen, temporal)
        else:
            temporal.write_bytes(datos)
        if salida is None:  # reemplazar: el original se mueve al respaldo, nunca se borra
            copia = _libre(carpeta_respaldo(base) / origen.relative_to(base))
            copia.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(origen, copia)
            try:
                os.replace(temporal, destino)
            except OSError:
                shutil.move(copia, origen)
                raise
            res.origen = copia
        else:
            os.replace(temporal, destino)
    finally:
        temporal.unlink(missing_ok=True)
    res.salida = destino
    return res


def procesar(archivos: list[Path], base: Path, salida: Path | None, ajustes: Ajustes,
             avance=lambda i, r: None, cancelado=lambda: False) -> list[Resultado]:
    """salida=None reemplaza en su sitio (con respaldo). avance(posición, resultado) por cada foto."""
    if salida is not None and salida.resolve() == base.resolve():
        raise ValueError("La carpeta de salida debe ser distinta a la de las fotos.")
    # Nombres que ya pertenecen a otra foto de la lista.
    ocupados = {str(a if salida is None else salida / a.relative_to(base)).casefold() for a in archivos}
    if salida is None:
        ocupados |= {str(r).casefold() for c in {a.parent for a in archivos} for r in c.iterdir()}
    vistos: set[str] = set()
    for a in archivos:  # A1.png y A1.bmp terminarían ambas en A1.jpg
        clave = str((a if salida is None else salida / a.relative_to(base)).with_suffix("")).casefold()
        if clave in vistos:
            ocupados.add(clave + ".jpg"), ocupados.add(clave + ".webp"), ocupados.add(clave + ".png")
        vistos.add(clave)

    def tarea(i: int, origen: Path):
        if cancelado():
            return i, None
        try:
            return i, _procesar_uno(origen, base, salida, ajustes, ocupados)
        except Exception as ex:  # una foto dañada no detiene el lote
            tamano = origen.stat().st_size if origen.exists() else 0
            return i, Resultado(origen, origen, tamano, tamano, estado=ERROR, aviso=str(ex) or type(ex).__name__)

    resultados: dict[int, Resultado] = {}
    # Pillow libera el GIL al comprimir; 3 hilos aceleran sin agotar la memoria con fotos de 45 MP.
    with ThreadPoolExecutor(max_workers=min(3, max(1, (os.cpu_count() or 2) - 1))) as hilos:
        for futuro in as_completed([hilos.submit(tarea, i, a) for i, a in enumerate(archivos)]):
            i, resultado = futuro.result()
            if resultado is not None:
                resultados[i] = resultado
                avance(i, resultado)
    return [resultados[i] for i in sorted(resultados)]
