"""Piezas de imagen de Captura D3400: visor con zoom, tira de miniaturas, datos de la foto y cargador en hilo."""
import io, itertools, queue, threading
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageOps, ImageTk

FONDO, PANEL, TEXTO, SUAVE, ACENTO = "#17181b", "#26272b", "#ececee", "#a0a3ab", "#f5c518"
NARANJA, AZUL = "#f59e0b", "#60a5fa"
ZOOM_MAX = 8.0


def datos_camara(im):
    """'1/160 s   f/3.5   ISO 800   18 mm' desde el EXIF ('' si no trae)."""
    ex = im.getexif().get_ifd(0x8769)
    partes = []
    try:
        t = float(ex.get(33434) or 0)
        if t:
            partes.append(f"{t:g} s" if t >= 0.3 else f"1/{round(1 / t)} s")
        if ex.get(33437):
            partes.append(f"f/{float(ex[33437]):g}")
        iso = ex.get(34855)
        if iso:
            partes.append(f"ISO {iso[0] if isinstance(iso, tuple) else iso}")
        if ex.get(37386):
            partes.append(f"{float(ex[37386]):g} mm")
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    return "   ".join(partes)


class Cargador:
    """Lee fotos en un hilo para no congelar la ventana. leer(clave) -> bytes; entrega por entregar(...)."""

    def __init__(self, entregar):
        self.entregar, self.cola, self.orden = entregar, queue.PriorityQueue(), itertools.count()
        self.pedida = None   # solo interesa la ultima foto grande pedida
        threading.Thread(target=self._trabajar, daemon=True).start()

    def cerrar(self):
        self.cola.put((-1, next(self.orden), "fin", None, None))

    def grande(self, clave, leer):
        self.pedida = clave
        self.cola.put((0, next(self.orden), "grande", clave, leer))

    def mini(self, clave, leer):
        self.cola.put((1, next(self.orden), "mini", clave, leer))

    def _trabajar(self):
        while True:
            _, _, tipo, clave, leer = self.cola.get()
            if tipo == "fin":
                return
            if tipo == "grande" and clave != self.pedida:
                continue
            try:
                im = Image.open(io.BytesIO(leer()))
                info = datos_camara(im)
                if tipo == "mini":
                    im.draft("RGB", (300, 200))
                im = ImageOps.exif_transpose(im).convert("RGB")
                if tipo == "mini":
                    im.thumbnail((Tira.TW, Tira.TH))
                self.entregar(tipo, clave, im, info)
            except Exception:   # movida, borrada o sin red
                self.entregar(tipo, clave, None, "")


class Visor(tk.Canvas):
    """Rueda = zoom donde esta el raton, arrastrar = mover, doble clic = ajustar / 100 %."""

    def __init__(self, padre, al_zoom=lambda z: None):
        super().__init__(padre, bg=FONDO, highlightthickness=0, cursor="crosshair")
        self.al_zoom, self.im, self.foto = al_zoom, None, None
        self.zoom, self.ajustado, self.cx, self.cy = 1.0, True, 0.0, 0.0
        self.mensaje, self.aviso, self._fino, self._previo = "", "", None, None
        self.bind("<Configure>", lambda e: self.ajustar() if self.ajustado else self.pintar())
        self.bind("<MouseWheel>", lambda e: self.acercar(1.25 if e.delta > 0 else 0.8, e.x, e.y))
        self.bind("<ButtonPress-1>", self._tomar)
        self.bind("<B1-Motion>", self._mover)
        self.bind("<Double-Button-1>", lambda e: self.ajustar() if not self.ajustado else self.real(e.x, e.y))

    def destroy(self):
        if self._fino:
            self.after_cancel(self._fino)
        super().destroy()

    def _tam(self):
        return max(self.winfo_width(), 1), max(self.winfo_height(), 1)

    def mostrar(self, im, mensaje=""):
        self.im, self.mensaje = im, mensaje
        self.ajustar()

    def avisar(self, texto):
        self.aviso = texto
        self.pintar()

    def zoom_ajuste(self):
        w, h = self._tam()
        return min(w / self.im.width, h / self.im.height, ZOOM_MAX)

    def ajustar(self):
        self.ajustado = True
        if self.im:
            self.zoom, self.cx, self.cy = self.zoom_ajuste(), self.im.width / 2, self.im.height / 2
        self.pintar()

    def real(self, x=None, y=None):
        if self.im:
            self.acercar(1 / self.zoom, x, y)

    def acercar(self, factor, x=None, y=None):
        """Cambia el zoom dejando quieto el punto (x, y) de la pantalla."""
        if not self.im:
            return
        w, h = self._tam()
        x, y = w / 2 if x is None else x, h / 2 if y is None else y
        nuevo = min(self.zoom * factor, ZOOM_MAX)
        if nuevo <= self.zoom_ajuste():
            return self.ajustar()
        self.cx += (x - w / 2) * (1 / self.zoom - 1 / nuevo)
        self.cy += (y - h / 2) * (1 / self.zoom - 1 / nuevo)
        self.zoom, self.ajustado = nuevo, False
        self.pintar()

    def _tomar(self, e):
        self._previo = (e.x, e.y)

    def _mover(self, e):
        if self.im and self._previo:
            self.cx -= (e.x - self._previo[0]) / self.zoom
            self.cy -= (e.y - self._previo[1]) / self.zoom
            self._previo = (e.x, e.y)
            self.pintar()

    def pintar(self, fino=False):
        """Rapido mientras se mueve; al detenerse se repinta con calidad."""
        if self._fino:
            self.after_cancel(self._fino)
            self._fino = None
        self.delete("all")
        w, h = self._tam()
        if self.im:
            z, (iw, ih) = self.zoom, self.im.size
            mx, my = w / 2 / z, h / 2 / z   # media pantalla en pixeles de la foto
            self.cx = iw / 2 if 2 * mx >= iw else min(max(self.cx, mx), iw - mx)
            self.cy = ih / 2 if 2 * my >= ih else min(max(self.cy, my), ih - my)
            caja = (max(self.cx - mx, 0), max(self.cy - my, 0), min(self.cx + mx, iw), min(self.cy + my, ih))
            tam = (max(round((caja[2] - caja[0]) * z), 1), max(round((caja[3] - caja[1]) * z), 1))
            modo = Image.Resampling.LANCZOS if fino else Image.Resampling.NEAREST if z >= 1 else Image.Resampling.BILINEAR
            self.foto = ImageTk.PhotoImage(self.im.resize(tam, modo, box=caja, reducing_gap=2.0), master=self)
            self.create_image(w // 2, h // 2, image=self.foto)
            self.al_zoom(z)
            if not fino:
                self._fino = self.after(120, lambda: self.pintar(True))
        elif self.mensaje:
            self.create_text(w // 2, h // 2, text=self.mensaje, fill=SUAVE, font=("Segoe UI", 15), justify="center")
        if self.aviso:
            t = self.create_text(w // 2, h - 26, text=self.aviso, fill="#111", font=("Segoe UI", 12, "bold"))
            x0, y0, x1, y1 = self.bbox(t)
            self.tag_lower(self.create_rectangle(x0 - 14, y0 - 6, x1 + 14, y1 + 6, fill=ACENTO, width=0), t)


class Tira(tk.Frame):
    """Miniaturas en orden de toma. Solo dibuja y carga las que se ven, aunque haya miles."""
    TW, TH, PASO, ALTO = 144, 96, 156, 132

    def __init__(self, padre, al_elegir, pedir):
        super().__init__(padre, bg=PANEL)
        self.al_elegir, self.pedir = al_elegir, pedir
        self.filas, self.minis, self.pedidas, self.sel, self.actual = [], {}, set(), set(), None
        self.c = tk.Canvas(self, bg=PANEL, height=self.ALTO, highlightthickness=0)
        self.sb = ttk.Scrollbar(self, orient="horizontal", style="Cap.Horizontal.TScrollbar", command=self.c.xview)
        self.c.configure(xscrollcommand=self._al_mover)
        self.c.pack(fill="x")
        self.sb.pack(fill="x")
        self._pendiente = None
        self.c.bind("<Button-1>", self._clic)
        self.c.bind("<MouseWheel>", lambda e: self.c.xview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.c.configure(xscrollincrement=self.PASO)
        self.c.bind("<Configure>", lambda e: self.dibujar())

    def destroy(self):
        if self._pendiente:
            self.after_cancel(self._pendiente)
        super().destroy()

    def _al_mover(self, a, b):
        self.sb.set(a, b)
        self.dibujar()

    def dibujar(self):
        if not self._pendiente:
            self._pendiente = self.after_idle(self._dibujar)

    def poner(self, filas):
        """filas: lista de (clave, nombre, tipo, item, fuera de la unida)."""
        self.filas = filas
        claves = {f[0] for f in filas}
        self.sel &= claves
        self.c.configure(scrollregion=(0, 0, max(len(filas) * self.PASO, 1), self.ALTO))
        self.dibujar()

    def recibir(self, clave, im):
        self.pedidas.discard(clave)
        self.minis[clave] = ImageTk.PhotoImage(im, master=self) if im else None
        while len(self.minis) > 400:
            self.minis.pop(next(iter(self.minis)))
        self.dibujar()

    def _dibujar(self):
        self._pendiente = None
        c = self.c
        c.delete("all")
        x0 = c.canvasx(0)
        ini = max(int(x0 // self.PASO), 0)
        fin = min(int((x0 + c.winfo_width()) // self.PASO) + 1, len(self.filas))
        for i in range(ini, fin):
            clave, nombre, tipo, item, fuera = self.filas[i]
            x = i * self.PASO + 6
            borde = ACENTO if clave == self.actual else "#ffffff" if clave in self.sel else "#3a3b41"
            c.create_rectangle(x - 3, 3, x + self.TW + 3, self.TH + 9, outline=borde, width=3, fill="#1c1d20")
            if self.minis.get(clave):
                c.create_image(x + self.TW // 2, 6 + self.TH // 2, image=self.minis[clave])
            elif clave not in self.minis and clave not in self.pedidas:
                self.pedidas.add(clave)
                self.pedir(clave)
            if fuera:
                c.create_rectangle(x, 6, x + self.TW, 24, fill="#1c1d20", width=0)
                c.create_text(x + self.TW // 2, 15, text="fuera de la unida", fill=NARANJA, font=("Segoe UI", 8))
            color = NARANJA if not item else AZUL if tipo == "ETIQUETA" else TEXTO
            corto = nombre if len(nombre) <= 23 else nombre[:10] + "…" + nombre[-12:]
            c.create_text(x + self.TW // 2, self.TH + 20, text=corto, fill=color, font=("Segoe UI", 8))

    def indice(self, clave):
        return next((i for i, f in enumerate(self.filas) if f[0] == clave), None)

    def ver(self, clave):
        """Desplaza la tira para que la foto quede visible."""
        i, n = self.indice(clave), len(self.filas)
        if i is None:
            return
        ancho = self.c.winfo_width()
        izq = self.c.canvasx(0)
        if i * self.PASO < izq or (i + 1) * self.PASO > izq + ancho:
            self.c.xview_moveto(max((i + 1) * self.PASO - ancho + self.PASO, 0) / (n * self.PASO)
                                if i * self.PASO >= izq else i / n)
        self.dibujar()

    def _clic(self, e):
        i = int(self.c.canvasx(e.x) // self.PASO)
        if not 0 <= i < len(self.filas):
            return
        clave = self.filas[i][0]
        previo = self.indice(self.actual)
        if e.state & 0x4:      # Ctrl
            self.sel ^= {clave}
        elif e.state & 0x1 and previo is not None:   # Mayus
            a, b = sorted((previo, i))
            self.sel |= {f[0] for f in self.filas[a:b + 1]}
        else:
            self.sel = {clave}
            self.al_elegir(clave)
        self.dibujar()


class Histograma(tk.Canvas):
    def __init__(self, padre):
        super().__init__(padre, bg="#1c1d20", height=92, highlightthickness=0)
        self.im = None
        self.bind("<Configure>", lambda e: self._pintar())

    def poner(self, im):
        self.im = im.resize((256, 170)) if im else None
        self._pintar()

    def _pintar(self):
        self.delete("all")
        if not self.im:
            return
        w, h, datos = self.winfo_width(), 92, self.im.histogram()
        for canal, color in enumerate(("#ef5350", "#66bb6a", "#5c9dff")):
            valores = datos[canal * 256:(canal + 1) * 256]
            tope = max(sorted(valores)[-4], 1)   # un pico de blanco puro no aplasta el resto
            puntos = [n for i, v in enumerate(valores)
                      for n in (i * w / 255, h - 3 - min(v / tope, 1) * (h - 10))]
            self.create_line(*puntos, fill=color)
