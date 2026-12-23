"""Ventana de Visualia para traer del servidor las fotos de los ITEM de un Excel."""
import json
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import extraer_motor as motor
from ui_comun import Avisos


class VentanaExtraer(tk.Toplevel):
    """al_usar(carpeta_fotos, excel, por_carpeta) las carga en Visualia."""

    def __init__(self, padre, config: Path, excel="", al_usar=lambda *a: None):
        super().__init__(padre)
        self.title("Extraer fotos por Excel")
        self.geometry("1040x700")
        self.minsize(900, 560)
        self._msg, self.config_ruta, self.al_usar = Avisos(self), config, al_usar
        self.cola: queue.Queue = queue.Queue()
        self.cancelar, self.ocupado = threading.Event(), False
        self.resultados, self.salida = [], None
        previo = {}
        try:
            previo = json.loads(config.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        self.v_excel = tk.StringVar(value=excel or previo.get("excel", ""))
        self.v_origen = tk.StringVar(value=previo.get("origen", ""))
        self.v_destino = tk.StringVar(value=previo.get("destino", ""))
        self.v_todas = tk.BooleanVar(value=previo.get("todas", False))
        self.v_carpeta = tk.BooleanVar(value=previo.get("por_carpeta", False))
        self.v_filtro = tk.BooleanVar(value=False)
        self.v_estado = tk.StringVar(value="Elija el Excel, la carpeta donde están las fotos y dónde copiarlas.")
        self._armar()
        self._reloj = self.after(100, self._revisar)
        self.protocol("WM_DELETE_WINDOW", self._cerrar)

    def _armar(self):
        arriba = ttk.Frame(self, padding=(12, 10, 12, 4))
        arriba.pack(fill="x")
        for i, (texto, var, fn) in enumerate((
                ("Excel o CSV con los ITEM:", self.v_excel, self._elegir_excel),
                ("Buscar fotos en:", self.v_origen, lambda: self._elegir(self.v_origen, "Carpeta donde están las fotos")),
                ("Copiar a:", self.v_destino, lambda: self._elegir(self.v_destino, "Dónde copiar las fotos")))):
            ttk.Label(arriba, text=texto).grid(row=i, column=0, sticky="w", pady=3)
            ttk.Entry(arriba, textvariable=var).grid(row=i, column=1, sticky="we", padx=6)
            ttk.Button(arriba, text="Elegir...", command=fn).grid(row=i, column=2)
        arriba.columnconfigure(1, weight=1)
        opciones = ttk.Frame(self, padding=(12, 2))
        opciones.pack(fill="x")
        ttk.Checkbutton(opciones, text="Traer todas las fotos de cada ITEM (_01, _02, frente, detalle...)",
                        variable=self.v_todas).pack(side="left")
        ttk.Checkbutton(opciones, text="Una carpeta por cada ITEM", variable=self.v_carpeta).pack(side="left", padx=16)
        ttk.Checkbutton(opciones, text="Mostrar solo las que faltan", variable=self.v_filtro,
                        command=self._pintar).pack(side="right")

        abajo = ttk.Frame(self, padding=(12, 0, 12, 10))
        abajo.pack(side="bottom", fill="x")
        self.barra = ttk.Progressbar(abajo)
        self.barra.pack(fill="x")
        ttk.Label(abajo, textvariable=self.v_estado, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=6)
        ttk.Style(self).configure("Extraer.TButton", font=("Segoe UI", 11, "bold"))
        self.b_extraer = ttk.Button(abajo, text="Extraer fotos", style="Extraer.TButton", command=self._extraer)
        self.b_extraer.pack(side="left")
        self.b_cancelar = ttk.Button(abajo, text="Cancelar", command=self._cancelar, state="disabled")
        self.b_cancelar.pack(side="left", padx=6)
        self.b_usar = ttk.Button(abajo, text="Usar en Visualia", command=self._usar, state="disabled")
        self.b_usar.pack(side="right")
        self.b_abrir = ttk.Button(abajo, text="Abrir carpeta", command=lambda: os.startfile(self.salida), state="disabled")
        self.b_abrir.pack(side="right", padx=6)
        self.b_reporte = ttk.Button(abajo, text="Ver las que faltan (Excel)", state="disabled",
                                    command=lambda: os.startfile(self.salida / motor.REPORTE))
        self.b_reporte.pack(side="right")

        centro = ttk.Frame(self, padding=(12, 6))
        centro.pack(fill="both", expand=True)
        self.tabla = ttk.Treeview(centro, columns=("item", "estado", "detalle"), show="headings")
        for nombre, titulo, ancho in (("item", "ITEM", 170), ("estado", "Resultado", 130), ("detalle", "Detalle", 680)):
            self.tabla.heading(nombre, text=titulo)
            self.tabla.column(nombre, width=ancho, stretch=nombre == "detalle")
        for etiqueta, color in (("falta", "#ffd0d0"), ("aviso", "#fff0b3"), ("bien", "#e6f4e1")):
            self.tabla.tag_configure(etiqueta, background=color)
        sb = ttk.Scrollbar(centro, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tabla.pack(side="left", fill="both", expand=True)

    def _elegir_excel(self):
        f = filedialog.askopenfilename(parent=self, title="Excel o CSV con los ITEM",
                                       filetypes=(("Excel o CSV", "*.xlsx *.xlsm *.xls *.csv"),))
        if f:
            self.v_excel.set(str(Path(f)))

    def _elegir(self, var, titulo):
        d = filedialog.askdirectory(parent=self, title=titulo)
        if d:
            var.set(str(Path(d)))

    # ============================================================ trabajo
    def _extraer(self):
        excel, origen, destino = (v.get().strip().strip('"') for v in (self.v_excel, self.v_origen, self.v_destino))
        if not excel or not origen or not destino:
            return self._msg.showwarning("Faltan datos", "Elija el Excel, la carpeta de las fotos y dónde copiarlas.")
        excel, origen, destino = Path(excel), Path(origen), Path(destino)
        salida, todas, por_carpeta = destino / excel.stem, self.v_todas.get(), self.v_carpeta.get()
        if os.path.normcase(os.path.abspath(salida)) == os.path.normcase(os.path.abspath(origen)):
            return self._msg.showwarning("Carpeta", "Las fotos no se pueden copiar sobre la misma carpeta de origen.")
        try:
            self.config_ruta.parent.mkdir(parents=True, exist_ok=True)
            self.config_ruta.write_text(json.dumps(
                {"excel": str(excel), "origen": str(origen), "destino": str(destino), "todas": todas,
                 "por_carpeta": por_carpeta}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        self.resultados, self.salida = [], salida
        self.por_carpeta, self.excel = por_carpeta, excel
        self.tabla.delete(*self.tabla.get_children())
        self.ocupado = True
        self.cancelar.clear()
        for b in (self.b_extraer, self.b_usar, self.b_abrir, self.b_reporte):
            b.configure(state="disabled")
        self.b_cancelar.configure(state="normal")
        self.v_estado.set("Leyendo el Excel...")
        self.barra.configure(mode="indeterminate")
        self.barra.start(12)

        def correr():
            try:
                items, donde = motor.leer_items(excel)
                self.cola.put(("estado", f"{len(items)} ITEM ({donde}). Buscando fotos..."))
                fotos = motor.indexar(origen, lambda n: self.cola.put(
                    ("estado", f"{len(items)} ITEM. Revisando la carpeta: {n} fotos...")), self.cancelar.is_set, salida)
                rs = motor.buscar(items, fotos, todas)
                self.cola.put(("total", len(rs)))
                motor.copiar(rs, salida, por_carpeta, lambda i, r: self.cola.put(("item", r)), self.cancelar.is_set)
                self.cola.put(("fin", motor.sobrantes(rs, salida)))
            except motor.Cancelado:
                self.cola.put(("cancelado", None))
            except Exception as ex:
                self.cola.put(("error", str(ex) or type(ex).__name__))
        threading.Thread(target=correr, daemon=True).start()

    def _cancelar(self):
        self.cancelar.set()
        self.v_estado.set("Cancelando...")

    def _revisar(self):
        try:
            for _ in range(300):   # por tandas, para no congelar la ventana con miles de ITEM
                tipo, dato = self.cola.get_nowait()
                if tipo == "item":
                    self.resultados.append(dato)
                    self._fila(dato)
                    self.barra.configure(value=len(self.resultados))
                    if not self.cancelar.is_set():
                        self.v_estado.set(f"Copiando {len(self.resultados)} de {self.total}...")
                elif tipo == "total":
                    self.total = dato
                    self.barra.stop()
                    self.barra.configure(mode="determinate", maximum=max(1, dato), value=0)
                elif tipo == "estado":
                    if not self.cancelar.is_set():
                        self.v_estado.set(dato)
                else:
                    self._fin(tipo, dato)
        except queue.Empty:
            pass
        self._reloj = self.after(60, self._revisar)

    def _fila(self, r):
        if r.error:
            fila = "falta", "ERROR AL COPIAR", r.error
        elif not r.copiadas:
            fila = "falta", "NO ENCONTRADA", "Parecidas: " + ", ".join(r.parecidas) if r.parecidas else ""
        else:
            fila = ("aviso" if r.aviso else "bien", f"{len(r.copiadas)} foto(s)",
                    r.aviso or ", ".join(f.name for f in r.fotos))
        if self.v_filtro.get() and fila[0] != "falta":
            return
        self.tabla.insert("", "end", values=(r.item, *fila[1:]), tags=(fila[0],))

    def _pintar(self):
        self.tabla.delete(*self.tabla.get_children())
        for r in self.resultados:
            self._fila(r)

    def _fin(self, tipo, dato):
        self.ocupado = False
        self.barra.stop()
        self.barra.configure(mode="determinate")
        self.b_cancelar.configure(state="disabled")
        self.b_extraer.configure(state="normal")
        if tipo == "error":
            self.v_estado.set("No se pudo completar la extracción.")
            return self._msg.showerror("Error", dato)
        copiadas = sum(len(r.copiadas) for r in self.resultados)
        if copiadas:
            self.b_abrir.configure(state="normal")
        if tipo == "cancelado":
            return self.v_estado.set(f"Cancelado. {copiadas} foto(s) alcanzaron a copiarse.")
        bien = sum(bool(r.copiadas) for r in self.resultados)
        faltan = sum(not r.copiadas or bool(r.error) for r in self.resultados)
        self.v_estado.set(f"Listo: {bien} ITEM con foto ({copiadas} fotos)  ·  {faltan} sin foto o con error.")
        if faltan:
            self.b_reporte.configure(state="normal")
        if copiadas:
            self.b_usar.configure(state="normal")
        if dato and self._msg.askyesno(
                "Fotos de una extracción anterior",
                f"En la carpeta hay {len(dato)} foto(s) que no son de esta extracción:\n\n"
                + "\n".join(f.name for f in dato[:8]) + ("\n..." if len(dato) > 8 else "")
                + "\n\n¿Apartarlas para no pagar por ellas? (se mueven a otra carpeta, no se borran)"):
            motor.apartar(dato, self.salida)

    def _usar(self):
        self.al_usar(self.salida, self.excel, self.por_carpeta)
        self._cerrar()

    def _cerrar(self):
        if self.ocupado:
            if not self._msg.askyesno("Trabajo en curso", "Todavía se están copiando fotos. ¿Cancelar y cerrar?"):
                return
            self.cancelar.set()
        self.after_cancel(self._reloj)
        self.destroy()
