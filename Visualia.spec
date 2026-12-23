# -*- mode: python ; coding: utf-8 -*-
# Carpeta (no un solo .exe): con el lector de etiquetas, un .exe unico tardaria mucho en abrir.
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs

VERSION = "1.8.1"
MODEL = Path("modelos/u2net.onnx")
if not MODEL.is_file():
    raise SystemExit("Falta modelos\\u2net.onnx (168 MB). No esta en git: copialo de una instalacion de Visualia "
                     "(_internal\\modelos) o de FotosPorItem\\modelos.")

datas, binaries, hiddenimports = collect_all("rapidocr_onnxruntime")
datas += [("assets", "assets"), (str(MODEL), "modelos")]
binaries += collect_dynamic_libs("onnxruntime")

a = Analysis(
    ["main.py"], datas=datas, binaries=binaries, hiddenimports=hiddenimports + ["captura_ui", "captura_visor", "captura_motor", "captura_logos", "fotos_motor", "extraer_ui", "extraer_motor", "xlrd", "reducir_ui", "reducir_motor"],
    excludes=["onnxruntime.transformers", "onnxruntime.tools", "onnxruntime.quantization", "matplotlib", "scipy", "pandas"],
)
# Solo se leen fotos: el componente de video de OpenCV (28 MB) no se usa.
a.binaries = [item for item in a.binaries if "opencv_videoio_ffmpeg" not in item[0]]
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name="VISUALIA - Nelson Sanchez Dillon",
          console=False, icon="assets/visualia.ico", upx=False)
COLLECT(exe, a.binaries, a.datas, upx=False, name=f"VISUALIA {VERSION}")
