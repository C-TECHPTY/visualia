"""Ventana de Visualia para bajar el peso de las fotos."""
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from PIL import Image, ImageOps, ImageTk

import reducir_motor as motor
from catalog_core import SUPPORTED_EXTENSIONS
from ui_comun import Avisos

LADOS = {"Sin cambiar": 0, "1080 px (redes, Amazon)": 1080, "1600 px (web)": 1600, "2048 px": 2048,
         "3000 px": 3000, "4000 px (impresión)": 4000}
VISTA = (330, 165)


class VentanaReducir(tk.Toplevel):
    """atajos: {texto: función que devuelve una carpeta}. al_usar(carpeta) la carga en Visualia."""

    def __init__(self, padre, atajos=None, al_usar=lambda carpeta: None):
        super().__init__(padre)
        self.title("Reducir tamaño de fotos")
        self.geometry("1180x760")
        self.minsize(1080, 720)
        self._msg, self.al_usar = Avisos(self), al_usar
        self.archivos: list[Path] = []
        self.base: Path | None = None
        self.resultados: dict[int, motor.Resultado] = {}
        self.cola: queue.Queue = queue.Queue()
        self.cancelar, self.ocupado, self.lista = threading.Event(), False, None
        self.v_carpeta, self.v_salida = tk.StringVar(), tk.StringVar()
        self.v_sub = tk.BooleanVar(value=False)
        self.v_modo, self.v_mb = tk.StringVar(value=motor.PESO), tk.StringVar(value="2")
        self.v_calidad = tk.IntVar(value=85)
        self.v_lado, self.v_formato = tk.StringVar(value="Sin cambiar"), tk.StringVar(value=motor.AUTO)
        self.v_achicar, self.v_meta = tk.BooleanVar(value=True), tk.BooleanVar(value=False)
        self.v_reemplazar = tk.BooleanVar(value=False)
        self.v_estado = tk.StringVar(value="Elija una carpeta o fotos sueltas.")
        self._armar(atajos or {})
        self._modo()
        self._reloj = self.after(100, self._revisar)
        self.protocol("WM_DELETE_WINDOW", self._cerrar)

    # ============================================================ interfaz
    def _armar(self, atajos):
        arriba = ttk.Frame(self, padding=(12, 10, 12, 4))
        arriba.pack(fill="x")
        ttk.Label(arriba, text="Fotos:").grid(row=0, column=0, sticky="w")
        ttk.Entry(arriba, textvariable=self.v_carpeta, state="readonly").grid(row=0, column=1, sticky="we", padx=6)
        ttk.Button(arriba, text="Elegir carpeta...", command=self._elegir_carpeta).grid(row=0, column=2)
        ttk.Button(arriba, text="Elegir fotos...", command=self._elegir_fotos).grid(row=0, column=3, padx=(6, 0))
        rapidos = ttk.Frame(arriba)
        rapidos.grid(row=1, column=1, columnspan=3, sticky="w", padx=6, pady=(6, 0))
        for texto, fn in atajos.items():
            ttk.Button(rapidos, text=texto, command=lambda f=fn: self._atajo(f)).pack(side="left", padx=(0, 6))
        ttk.Checkbutton(rapidos, text="Incluir subcarpetas", variable=self.v_sub,
                        command=self._recargar).pack(side="left", padx=6)
        ttk.Label(arriba, text="Guardar en:").grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.e_salida = ttk.Entry(arriba, textvariable=self.v_salida)
        self.e_salida.grid(row=2, column=1, sticky="we", padx=6, pady=(6, 0))
        self.b_salida = ttk.Button(arriba, text="Elegir...", command=self._elegir_salida)
        self.b_salida.grid(row=2, column=2, sticky="we", pady=(6, 0))
        arriba.columnconfigure(1, weight=1)

        op = ttk.LabelFrame(self, text="Cómo reducir", padding=8)
        op.pack(fill="x", padx=12, pady=6)
        fila = ttk.Frame(op)
        fila.pack(fill="x")
        c = ttk.Combobox(fila, textvariable=self.v_modo, values=(motor.PESO, motor.MITAD, motor.CALIDAD),
                         state="readonly", width=27)
        c.pack(side="left")
        c.bind("<<ComboboxSelected>>", lambda e: self._modo())
        self.valor = ttk.Frame(fila, width=120, height=34)
        self.valor.pack(side="left", padx=8)
        self.valor.pack_propagate(False)
        self.f_mb = ttk.Frame(self.valor)
        ttk.Entry(self.f_mb, textvariable=self.v_mb, width=6).pack(side="left")
        ttk.Label(self.f_mb, text="MB").pack(side="left", padx=4)
        self.f_calidad = ttk.Frame(self.valor)
        ttk.Spinbox(self.f_calidad, from_=40, to=95, textvariable=self.v_calidad, width=5).pack(side="left")
        ttk.Label(self.f_calidad, text="de 100").pack(side="left", padx=4)
        ttk.Label(fila, text="Lado más largo:").pack(side="left", padx=(8, 4))
        ttk.Combobox(fila, textvariable=self.v_lado, values=tuple(LADOS), state="readonly", width=24).pack(side="left")
        ttk.Label(fila, text="Formato:").pack(side="left", padx=(16, 4))
        ttk.Combobox(fila, textvariable=self.v_formato, values=(motor.AUTO, motor.IGUAL, motor.JPG, motor.WEBP),
                     state="readonly", width=26).pack(side="left")
        fila2 = ttk.Frame(op)
        fila2.pack(fill="x", pady=(6, 0))
        self.c_achicar = ttk.Checkbutton(fila2, text="Si no alcanza el peso, bajar también las dimensiones",
                                         variable=self.v_achicar)
        self.c_achicar.pack(side="left")
        ttk.Checkbutton(fila2, text="Conservar datos de la cámara", variable=self.v_meta).pack(side="left", padx=14)
        ttk.Checkbutton(fila2, text="Reemplazar las fotos (los originales se mueven a una carpeta de respaldo)",
                        variable=self.v_reemplazar, command=self._destino).pack(side="left")

        abajo = ttk.Frame(self, padding=(12, 0, 12, 10))
        abajo.pack(side="bottom", fill="x")
        self.barra = ttk.Progressbar(abajo)
        self.barra.pack(fill="x")
        ttk.Label(abajo, textvariable=self.v_estado, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=6)
        botones = ttk.Frame(abajo)
        botones.pack(fill="x")
        st = ttk.Style(self)
        st.configure("Reducir.TButton", font=("Segoe UI", 11, "bold"))
        self.b_reducir = ttk.Button(botones, text="Reducir fotos", style="Reducir.TButton", command=self._reducir)
        self.b_reducir.pack(side="left")
        self.b_cancelar = ttk.Button(botones, text="Cancelar", command=self._cancelar, state="disabled")
        self.b_cancelar.pack(side="left", padx=6)
        self.b_quitar = ttk.Button(botones, text="Quitar de la lista", command=self._quitar)
        self.b_quitar.pack(side="left")
        self.b_usar = ttk.Button(botones, text="Usar en Visualia", command=self._usar, state="disabled")
        self.b_usar.pack(side="right")
        self.b_abrir = ttk.Button(botones, text="Abrir carpeta", command=self._abrir, state="disabled")
        self.b_abrir.pack(side="right", padx=6)

        centro = ttk.Frame(self, padding=(12, 0))
        centro.pack(fill="both", expand=True, pady=(0, 6))
        der = ttk.Frame(centro, width=VISTA[0] + 10)
        der.pack(side="right", fill="y", padx=(10, 0))
        der.pack_propagate(False)
        self.vistas = []
        for _ in range(2):
            titulo, imagen = ttk.Label(der), ttk.Label(der, anchor="center")
            titulo.pack(anchor="w")
            imagen.pack(fill="x", pady=(0, 6))
            self.vistas.append((titulo, imagen))
        cols = (("foto", "Foto", 210), ("antes", "Antes", 75), ("despues", "Después", 75), ("ahorro", "Ahorro", 60),
                ("dim", "Dimensiones", 105), ("estado", "Resultado", 230))
        self.tabla = ttk.Treeview(centro, columns=[x[0] for x in cols], show="headings")
        for nombre, titulo, ancho in cols:
            self.tabla.heading(nombre, text=titulo)
            self.tabla.column(nombre, width=ancho, anchor="e" if nombre in ("antes", "despues", "ahorro") else "w")
        self.tabla.tag_configure(motor.ERROR, background="#ffd0d0")
        self.tabla.tag_configure("aviso", background="#fff0b3")
        self.tabla.tag_configure(motor.REDUCIDA, background="#e6f4e1")
        sb = ttk.Scrollbar(centro, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tabla.pack(side="left", fill="both", expand=True)
        self.tabla.bind("<<TreeviewSelect>>", lambda e: self._ver())
        self.tabla.bind("<Delete>", lambda e: self._quitar())

    def _modo(self):
        for f in (self.f_mb, self.f_calidad):
            f.pack_forget()
        modo = self.v_modo.get()
        if modo != motor.MITAD:
            (self.f_mb if modo == motor.PESO else self.f_calidad).pack(anchor="w", pady=4)
        self.c_achicar.configure(state="disabled" if modo == motor.CALIDAD else "normal")

    def _destino(self):
        estado = "disabled" if self.v_reemplazar.get() else "normal"
        self.e_salida.configure(state=estado)
        self.b_salida.configure(state=estado)

    # ============================================================ fotos
    def _elegir_carpeta(self):
        d = filedialog.askdirectory(parent=self, title="Carpeta de fotos")
        if d:
            self.cargar_carpeta(Path(d))

    def _elegir_fotos(self):
        rutas = filedialog.askopenfilenames(
            parent=self, title="Elegir fotos",
            filetypes=(("Imágenes", " ".join("*" + e for e in sorted(SUPPORTED_EXTENSIONS))),))
        if rutas:
            self._cargar([Path(r) for r in rutas], Path(rutas[0]).parent, sueltas=True)

    def _atajo(self, fn):
        carpeta = fn()
        if not carpeta or not Path(carpeta).is_dir():
            return self._msg.showinfo("Carpeta", "Esa carpeta todavía no está elegida o no existe.")
        self.cargar_carpeta(Path(carpeta))

    def _recargar(self):
        if self.base and self.lista == "carpeta" and not self.ocupado:
            self.cargar_carpeta(self.base)

    def cargar_carpeta(self, carpeta: Path):
        self._cargar(motor.listar(carpeta, self.v_sub.get()), carpeta)

    def _cargar(self, archivos, base, sueltas=False):
        if self.ocupado:
            return
        self.archivos, self.base, self.resultados = archivos, base, {}
        self.lista = "sueltas" if sueltas else "carpeta"
        self.v_carpeta.set(str(base) + (f"   ({len(archivos)} fotos elegidas)" if sueltas else ""))
        self.v_salida.set(str(base.with_name(base.name + "_REDUCIDAS")) if base.name else "")
        self.barra.configure(value=0)
        for b in (self.b_usar, self.b_abrir):
            b.configure(state="disabled")
        self._pintar()

    def _pintar(self):
        self.tabla.delete(*self.tabla.get_children())
        total = 0
        for i, a in enumerate(self.archivos):
            tam = a.stat().st_size
            total += tam
            self.tabla.insert("", "end", iid=str(i), values=(a.relative_to(self.base), motor.peso(tam), "", "", "", ""))
        self.v_estado.set(f"{len(self.archivos)} fotos, {motor.peso(total)} en total." if self.archivos
                          else "No hay fotos en esa carpeta.")
        self._ver()

    def _quitar(self):
        fuera = {int(i) for i in self.tabla.selection()}
        if self.ocupado or not fuera or self.resultados:
            return
        self.archivos = [a for i, a in enumerate(self.archivos) if i not in fuera]
        self._pintar()

    def _elegir_salida(self):
        d = filedialog.askdirectory(parent=self, title="Dónde guardar las fotos reducidas")
        if d:
            self.v_salida.set(str(Path(d)))

    # ============================================================ trabajo
    def _ajustes(self):
        try:
            mb = float(self.v_mb.get().replace(",", "."))
            calidad = int(self.v_calidad.get())
        except (ValueError, tk.TclError):
            raise ValueError("Escriba un número válido en el peso o la calidad.") from None
        if not 0.02 <= mb <= 500:
            raise ValueError("El peso máximo debe estar entre 0.02 y 500 MB.")
        if not 40 <= calidad <= 95:
            raise ValueError("La calidad debe estar entre 40 y 95.")
        return motor.Ajustes(self.v_modo.get(), mb, calidad, LADOS[self.v_lado.get()], self.v_formato.get(),
                             self.v_meta.get(), self.v_achicar.get())

    def _reducir(self):
        if not self.archivos:
            return self._msg.showinfo("Fotos", "Primero elija una carpeta o fotos.")
        if self.resultados:  # repetir con otros ajustes parte siempre de los archivos actuales
            self.archivos = [a for a in self.archivos if a.exists()] if self.lista == "sueltas" \
                else motor.listar(self.base, self.v_sub.get())
            self.resultados = {}
            self._pintar()
        try:
            ajustes = self._ajustes()
        except ValueError as ex:
            return self._msg.showwarning("Revise los datos", str(ex))
        base, archivos = self.base, list(self.archivos)
        if self.v_reemplazar.get():
            salida = None
            if not self._msg.askyesno("Reemplazar fotos", f"Se reemplazarán {len(archivos)} fotos en:\n{base}\n\nLos "
                                      f"originales se moverán a:\n{motor.carpeta_respaldo(base)}\n\n¿Continuar?"):
                return
        else:
            if not self.v_salida.get().strip():
                return self._msg.showwarning("Falta carpeta", "Elija dónde guardar las fotos reducidas.")
            salida = Path(self.v_salida.get().strip())
            if salida.resolve() == base.resolve():
                return self._msg.showwarning("Carpeta", "La carpeta de salida debe ser distinta a la de las fotos.")
            ya = motor.existentes(archivos, base, salida)
            if ya and not self._msg.askyesno("Ya hay resultados", f"En la carpeta de salida ya existen {ya} de estas "
                                             "fotos.\n\n¿Sobrescribirlas?"):
                return
        self.hecho_en = base if salida is None else salida
        self.ocupado = True
        self.cancelar.clear()
        self.barra.configure(maximum=len(archivos), value=0)
        for b in (self.b_reducir, self.b_quitar, self.b_usar, self.b_abrir):
            b.configure(state="disabled")
        self.b_cancelar.configure(state="normal")

        def correr():
            try:
                motor.procesar(archivos, base, salida, ajustes,
                               lambda i, r: self.cola.put((i, r)), self.cancelar.is_set)
                self.cola.put(("fin", None))
            except Exception as ex:
                self.cola.put(("fin", str(ex)))
        threading.Thread(target=correr, daemon=True).start()

    def _cancelar(self):
        self.cancelar.set()
        self.v_estado.set("Cancelando: termina las fotos en curso...")

    def _revisar(self):
        try:
            while True:
                i, r = self.cola.get_nowait()
                if i == "fin":
                    self._fin(r)
                else:
                    self._anotar(i, r)
        except queue.Empty:
            pass
        self._reloj = self.after(100, self._revisar)

    def _anotar(self, i, r):
        self.resultados[i] = r
        ahorro = f"{100 * (1 - r.despues / r.antes):.0f}%" if r.antes and r.despues != r.antes else ""
        texto = r.estado + (f" · calidad {r.calidad}" if r.calidad else "") + (f" · {r.aviso}" if r.aviso else "")
        etiqueta = r.estado if r.estado == motor.ERROR or not r.aviso.startswith("No alcanzó") else "aviso"
        self.tabla.item(str(i), tags=(etiqueta,), values=(
            self.archivos[i].relative_to(self.base), motor.peso(r.antes),
            "" if r.estado == motor.ERROR else motor.peso(r.despues), ahorro,
            f"{r.dim_despues[0]} × {r.dim_despues[1]}" if r.dim_despues[0] else "", texto))
        self.barra.configure(value=len(self.resultados))
        if not self.cancelar.is_set():
            self.v_estado.set(f"Reduciendo {len(self.resultados)} de {len(self.archivos)}...")
        if self.tabla.selection() == (str(i),):
            self._ver()

    def _fin(self, error):
        self.ocupado = False
        self.b_cancelar.configure(state="disabled")
        self.b_reducir.configure(state="normal")
        self.b_quitar.configure(state="normal")
        if error:
            self.v_estado.set("Ocurrió un error.")
            return self._msg.showerror("Error", error)
        rs = list(self.resultados.values())
        bien = [r for r in rs if r.estado != motor.ERROR]
        antes, despues = sum(r.antes for r in bien), sum(r.despues for r in bien)
        cuenta = lambda e: sum(r.estado == e for r in rs)
        texto = f"{cuenta(motor.REDUCIDA)} reducidas: {motor.peso(antes)} → {motor.peso(despues)}"
        if cuenta(motor.CUMPLE) + cuenta(motor.SIN_MEJORA):
            texto += f"  ·  {cuenta(motor.CUMPLE) + cuenta(motor.SIN_MEJORA)} ya estaban bien"
        if cuenta(motor.ERROR):
            texto += f"  ·  {cuenta(motor.ERROR)} con error"
        if len(rs) < len(self.archivos):
            texto = f"Cancelado ({len(self.archivos) - len(rs)} sin procesar).  " + texto
        self.v_estado.set(texto)
        if bien:
            self.b_abrir.configure(state="normal")
            self.b_usar.configure(state="normal")

    # ============================================================ antes / después
    def _ver(self):
        sel = self.tabla.selection()
        r = self.resultados.get(int(sel[0])) if sel else None
        origen = (r.origen if r else self.archivos[int(sel[0])]) if sel else None
        for (titulo, imagen), nombre, ruta in zip(self.vistas, ("Antes", "Después"),
                                                  (origen, r.salida if r and r.estado != motor.ERROR else None)):
            titulo.configure(text=f"{nombre}  {motor.peso(ruta.stat().st_size)}" if ruta and ruta.exists() else "")
            imagen.foto = None
            if ruta:
                try:
                    with Image.open(ruta) as im:
                        im.draft("RGB", (VISTA[0] * 2, VISTA[1] * 2))
                        im = ImageOps.exif_transpose(im)
                        im.thumbnail(VISTA)
                        imagen.foto = ImageTk.PhotoImage(im)
                except Exception:
                    titulo.configure(text=f"{nombre}  (no se pudo abrir)")
            imagen.configure(image=imagen.foto or "")
        if not sel and self.archivos:
            self.vistas[0][0].configure(text="Haga clic en una foto para compararla.")

    def _abrir(self):
        os.startfile(self.hecho_en)

    def _usar(self):
        self.al_usar(self.hecho_en)
        self._cerrar()

    def _cerrar(self):
        if self.ocupado:
            if not self._msg.askyesno("Trabajo en curso", "Todavía se están reduciendo fotos. ¿Cancelar y cerrar?"):
                return
            self.cancelar.set()
        self.after_cancel(self._reloj)
        self.destroy()
