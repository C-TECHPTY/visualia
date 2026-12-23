"""Captura D3400: recibe las fotos de la camara por My Cloud y/o Google Drive, las muestra en grande y las renombra."""
import json, os, queue, shutil, threading
import tkinter as tk
from tkinter import filedialog, ttk

import captura_motor as motor
from captura_logos import Logos
from captura_visor import (ACENTO, FONDO, PANEL, SUAVE, TEXTO, Cargador, Histograma, Tira, Visor)
from product_sources import product_key
from ui_comun import Avisos

TITULO = "Capturar y preparar fotos por ITEM"
CONFIG = os.path.join(os.path.expanduser("~"), ".captura_d3400.json")
VERDE, ROJO = "#4ade80", "#f87171"
INICIAL = {
    "origenes": {"My Cloud": {"usar": True, "carpeta": r"X:\CAMARA_D3400"},
                 "Google Drive": {"usar": True, "carpeta": r"G:\Mi unidad\CAMARA_D3400"}},
    "destino": os.path.join(os.path.expanduser("~"), "Pictures", "FOTOS_D3400"),
    "etiqueta_primero": False,
    "logos": r"X:\MARCAS  + ARTES\MARCA COMPLETAS RODEO 2025\1x", "poner_logo": True,
    "recortar": False, "sin_repetidas": False, "separadas": False,
    "unidas_aparte": False, "unidas": "",
}
COPIA_LOGOS = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Visualia", "logos_captura")
AUTOMATICA, SIN_LOGO = "Automático", "Sin logo"


def leer_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return {**INICIAL, **json.load(f)}
    except (OSError, ValueError):
        return INICIAL


def leer_bytes(ruta):
    with open(ruta, "rb") as f:
        return f.read()


def _propio(clase, estilo):
    """Widget ttk con estilo propio: los estilos son globales y no deben cambiar los colores de Visualia."""
    class Propio(clase):
        def __init__(self, padre, variante="", **k):
            super().__init__(padre, style=f"{variante}Cap.{estilo}", **k)
    return Propio


Boton, Casilla, Opcion, Texto, Marco, Campo, Lista = (_propio(getattr(ttk, n), f"T{n}") for n in (
    "Button", "Checkbutton", "Radiobutton", "Label", "Frame", "Entry", "Combobox"))
_cierre = None   # hilo que termina la ultima foto y suelta la carpeta


class Ventana:
    """al_usar(carpeta, por_separado, destino): carga el resultado en Visualia; None = ventana suelta.
    items_excel(): claves de la ficha configurada en Visualia, o None si no hay."""

    def __init__(self, raiz, al_usar=None, items_excel=lambda: None):
        self.items_excel = items_excel
        self.al_usar, self.unidor, self.bloqueo, self.reloj = al_usar, None, None, None
        self.unida = None       # ITEM cuya imagen unida esta en el visor
        self.raiz, self.msg = raiz, Avisos(raiz)
        self.cola, self.vigilante, self.sesion = queue.Queue(), None, None
        self.actual = None      # huella de la foto en el visor
        self.previa = None      # ruta de la foto que se muestra mientras se lee su etiqueta
        self.completa = False
        cola = self.cola        # los hilos no tocan la ventana, solo dejan mensajes
        self.cargador = Cargador(lambda *a: cola.put(("imagen", *a)))
        cfg = leer_config()
        configurado = os.path.exists(CONFIG)
        raiz.title(TITULO)
        raiz.geometry("1280x780")
        raiz.minsize(1040, 660)
        raiz.configure(bg=FONDO)
        self.v_destino = tk.StringVar(value=cfg["destino"])
        self.v_primero = tk.BooleanVar(value=cfg["etiqueta_primero"])
        self.v_existentes = tk.BooleanVar(value=False)
        self.v_seguir = tk.BooleanVar(value=True)
        self.v_logos, self.v_poner_logo = tk.StringVar(value=cfg["logos"]), tk.BooleanVar(value=cfg["poner_logo"])
        self.v_recortar = tk.BooleanVar(value=cfg["recortar"])
        self.v_sinrep = tk.BooleanVar(value=cfg["sin_repetidas"])
        self.v_separadas = tk.BooleanVar(value=cfg["separadas"])
        self.v_aparte = tk.BooleanVar(value=cfg["unidas_aparte"])
        self.v_unidas = tk.StringVar(value=cfg["unidas"])
        self.v_marca = tk.StringVar(value=AUTOMATICA)
        self.v_item, self.v_zoom = tk.StringVar(), tk.StringVar()
        self.v_estado = tk.StringVar(value="Presione Iniciar y tome fotos.")
        self.v_nombre, self.v_datos, self.v_camara = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.origenes = {}
        self._estilo()
        self._armar(cfg)
        self._teclas()
        if configurado:
            self.p_config.grid_remove()
        raiz.protocol("WM_DELETE_WINDOW", self._cerrar)
        raiz.bind("<Destroy>", lambda e: self._terminar() if e.widget is raiz else None, add="+")
        self._revisar_cola()
        # si la ultima vez quedo vigilando, sigue sola al abrir
        if cfg.get("vigilando", configurado):
            raiz.after(300, self._iniciar)

    # ============================================================ interfaz
    def _estilo(self):
        st = ttk.Style(self.raiz)
        campo, apagado = "#1c1d20", "#6b6d75"
        for n in ("TFrame", "TLabel", "TButton", "TEntry", "TCheckbutton", "TRadiobutton", "TCombobox",
                  "Horizontal.TScrollbar"):
            st.configure(f"Cap.{n}", background=PANEL, foreground=TEXTO, bordercolor="#44464d", lightcolor=PANEL,
                         darkcolor=PANEL, font=("Segoe UI", 9))
        st.configure("Cap.TButton", background="#3a3b41", padding=5, focuscolor="#3a3b41", relief="raised")
        st.map("Cap.TButton", background=[("disabled", PANEL), ("active", "#4b4d55")],
               foreground=[("disabled", apagado), ("active", TEXTO)])
        st.configure("Grande.Cap.TButton", background=ACENTO, foreground="#111", font=("Segoe UI", 10, "bold"),
                     padding=7, focuscolor=ACENTO)
        st.map("Grande.Cap.TButton", background=[("active", "#ffd84d")], foreground=[("active", "#111")])
        for w in ("Cap.TCheckbutton", "Cap.TRadiobutton"):
            st.configure(w, indicatorbackground=campo, indicatorforeground=ACENTO, focuscolor=PANEL)
            st.map(w, background=[("active", PANEL)], foreground=[("disabled", apagado), ("active", TEXTO)],
                   indicatorbackground=[("selected", campo)])
        st.configure("Cap.TEntry", fieldbackground=campo, insertcolor=TEXTO)
        st.map("Cap.TEntry", fieldbackground=[("disabled", PANEL)], foreground=[("disabled", SUAVE)])
        st.configure("Cap.TCombobox", fieldbackground=campo, background="#3a3b41", arrowcolor=TEXTO, padding=4)
        st.map("Cap.TCombobox", fieldbackground=[("readonly", campo)], foreground=[("disabled", SUAVE)],
               selectbackground=[("readonly", campo)], selectforeground=[("readonly", TEXTO)],
               background=[("active", "#4b4d55")])
        st.configure("Cap.Horizontal.TScrollbar", background="#4b4d55", troughcolor=FONDO, arrowcolor=TEXTO)
        st.map("Cap.Horizontal.TScrollbar", background=[("disabled", PANEL)])
        st.configure("Suave.Cap.TLabel", foreground=SUAVE)

    def _armar(self, cfg):
        r = self.raiz
        r.columnconfigure(0, weight=1)
        r.rowconfigure(2, weight=1)

        self.p_barra = Marco(r, padding=(10, 8))
        self.p_barra.grid(row=0, column=0, columnspan=2, sticky="we")
        self.b_iniciar = Boton(self.p_barra, text="Iniciar", variante="Grande.", width=10,
                                    command=self._alternar)
        self.b_iniciar.pack(side="left")
        Texto(self.p_barra, textvariable=self.v_estado, font=("Segoe UI", 11, "bold")).pack(side="left", padx=14)
        Boton(self.p_barra, text="Configuración", command=self._ver_config).pack(side="right")
        Boton(self.p_barra, text="Abrir carpeta de fotos", command=self._importar).pack(side="right", padx=(8, 0))
        if self.al_usar:
            Boton(self.p_barra, text="Usar en Visualia", variante="Grande.", command=self._usar
                  ).pack(side="right", padx=(8, 8))
        Boton(self.p_barra, text="Ver resultados", command=self._abrir).pack(side="right", padx=8)

        self.p_config = self._armar_config(cfg)
        self.p_config.grid(row=1, column=0, columnspan=2, sticky="we")
        for nombre, datos in self.origenes.items():
            Texto(self.p_barra, textvariable=datos[3], variante="Suave.").pack(side="right", padx=8)

        centro = Marco(r)
        centro.grid(row=2, column=0, sticky="nsew")
        self.visor = Visor(centro, lambda z: self.v_zoom.set(f"{z * 100:.0f} %"))
        self.visor.pack(fill="both", expand=True)
        self.visor.mostrar(None, "Aquí aparecerá cada foto que tome")
        self.p_zoom = Marco(centro, padding=(8, 5))
        self.p_zoom.pack(fill="x")
        for texto, fn, ancho in (("◀", lambda: self._pasar(-1), 4), ("▶", lambda: self._pasar(1), 4),
                                 ("Ajustar", self.visor.ajustar, 8), ("100 %", self.visor.real, 7),
                                 ("−", lambda: self.visor.acercar(0.8), 4), ("+", lambda: self.visor.acercar(1.25), 4)):
            Boton(self.p_zoom, text=texto, width=ancho, command=fn).pack(side="left", padx=2)
        Texto(self.p_zoom, textvariable=self.v_zoom, width=7, anchor="center").pack(side="left", padx=4)
        Casilla(self.p_zoom, text="Mostrar cada foto nueva al llegar", variable=self.v_seguir
                        ).pack(side="left", padx=10)
        Boton(self.p_zoom, text="Pantalla completa (F11)", command=self._pantalla).pack(side="right")

        self.p_lado = Marco(r, padding=12, width=290)
        self.p_lado.grid(row=2, column=1, sticky="ns")
        self.p_lado.pack_propagate(False)
        self.histograma = Histograma(self.p_lado)
        self.histograma.pack(fill="x")
        Texto(self.p_lado, textvariable=self.v_camara, anchor="center").pack(fill="x", pady=(6, 14))
        Texto(self.p_lado, textvariable=self.v_nombre, font=("Segoe UI", 12, "bold"), wraplength=262
                  ).pack(anchor="w")
        Texto(self.p_lado, textvariable=self.v_datos, variante="Suave.", wraplength=262, justify="left"
                  ).pack(anchor="w", pady=(4, 18))
        Texto(self.p_lado, text="ITEM de las fotos seleccionadas").pack(anchor="w")
        self.e_item = Campo(self.p_lado, textvariable=self.v_item, font=("Segoe UI", 13))
        self.e_item.pack(fill="x", pady=5)
        self.e_item.bind("<Return>", lambda ev: self._asignar())
        Boton(self.p_lado, text="Asignar ITEM", command=self._asignar).pack(fill="x")
        Boton(self.p_lado, text="Es etiqueta / Es producto", command=self._tipo).pack(fill="x", pady=6)
        Texto(self.p_lado, text="Logo de la imagen unida").pack(anchor="w", pady=(10, 4))
        self.c_marca = Lista(self.p_lado, textvariable=self.v_marca, state="readonly", height=26,
                             postcommand=self._listar_marcas)
        self.c_marca.pack(fill="x")
        self.c_marca.bind("<<ComboboxSelected>>", lambda e: self._elegir_marca())
        self.c_marca.bind("<MouseWheel>", lambda e: "break")   # la rueda no debe cambiar el logo sin querer
        Boton(self.p_lado, text="Ver imagen unida", command=self._ver_unida).pack(fill="x", pady=(12, 0))
        Boton(self.p_lado, text="Quitar / poner en la unida", command=self._fuera).pack(fill="x", pady=6)
        Texto(self.p_lado, variante="Suave.", wraplength=262, justify="left", text=(
            "Si es una etiqueta, el ITEM cambia todas las fotos de su producto.\n\n"
            "Ctrl+clic o Mayús+clic en las miniaturas para elegir varias.")).pack(anchor="w", pady=(4, 0))

        self.tira = Tira(r, self._ver, self._pedir_mini)
        self.tira.grid(row=3, column=0, columnspan=2, sticky="we")

    def _armar_config(self, cfg):
        p = Marco(self.raiz, padding=(12, 4, 12, 12))
        p.columnconfigure(1, weight=1)
        self.fijos = []
        for i, (nombre, o) in enumerate(cfg["origenes"].items()):
            usar, carpeta = tk.BooleanVar(value=o["usar"]), tk.StringVar(value=o["carpeta"])
            c = Casilla(p, text=f"Recibir por {nombre}", variable=usar)
            c.grid(row=i, column=0, sticky="w", pady=2)
            e = Campo(p, textvariable=carpeta)
            e.grid(row=i, column=1, sticky="we", padx=6)
            b = Boton(p, text="Elegir...", command=lambda v=carpeta: self._elegir(v))
            b.grid(row=i, column=2)
            luz = Texto(p, text="Detenida", variante="Suave.", width=44)
            luz.grid(row=i, column=3, sticky="w", padx=8)
            self.origenes[nombre] = (usar, carpeta, luz, tk.StringVar(value=f"○ {nombre}"))
            self.fijos += [c, e, b]
        Texto(p, text="Guardar renombradas en").grid(row=2, column=0, sticky="w", pady=2)
        e = Campo(p, textvariable=self.v_destino)
        e.grid(row=2, column=1, sticky="we", padx=6)
        b = Boton(p, text="Elegir...", command=lambda: self._elegir(self.v_destino))
        b.grid(row=2, column=2)
        self.fijos += [e, b]
        c = Casilla(p, text="Guardar UNIDAS en otro lugar", variable=self.v_aparte)
        c.grid(row=3, column=0, sticky="w", pady=2)
        e = Campo(p, textvariable=self.v_unidas)
        e.grid(row=3, column=1, sticky="we", padx=6)
        b = Boton(p, text="Elegir...", command=lambda: self._elegir(self.v_unidas) and self.v_aparte.set(True))
        b.grid(row=3, column=2)
        Texto(p, text="Sin marcar: dentro de la carpeta de arriba", variante="Suave.").grid(
            row=3, column=3, sticky="w", padx=8)
        self.fijos += [c, e, b]
        c = Casilla(p, text="Poner el logo de la marca", variable=self.v_poner_logo)
        c.grid(row=4, column=0, sticky="w", pady=2)
        e = Campo(p, textvariable=self.v_logos)
        e.grid(row=4, column=1, sticky="we", padx=6)
        b = Boton(p, text="Elegir...", command=lambda: self._elegir(self.v_logos))
        b.grid(row=4, column=2)
        self.fijos += [c, e, b]
        opc, mas = Marco(p), Marco(p)
        opc.grid(row=5, column=0, columnspan=4, sticky="w", pady=(8, 0))
        mas.grid(row=6, column=0, columnspan=4, sticky="w", pady=(6, 0))
        for texto, valor in (("Fotografío la etiqueta DESPUÉS del producto", False),
                             ("Fotografío la etiqueta ANTES del producto", True)):
            w = Opcion(opc, text=texto, variable=self.v_primero, value=valor)
            w.pack(side="left", padx=(0, 16))
            self.fijos.append(w)
        for marco, texto, var in (
                (opc, "Procesar también las fotos que ya están en las carpetas", self.v_existentes),
                (mas, "Unida: quitar el fondo", self.v_recortar),
                (mas, "Unida: no repetir fotos iguales", self.v_sinrep),
                (mas, "Usar en Visualia: enviar cada foto por separado (más detalle y más costo)", self.v_separadas)):
            w = Casilla(marco, text=texto, variable=var)
            w.pack(side="left", padx=(0, 16))
            self.fijos.append(w)
        Texto(p, variante="Suave.", text="Para cambiar algo, presione Detener primero."
                  ).grid(row=7, column=0, columnspan=4, sticky="w", pady=(6, 0))
        return p

    def _teclas(self):
        def atajo(fn):
            # mientras se escribe el ITEM, las teclas son texto
            return lambda e: None if isinstance(self.raiz.focus_get(), (tk.Entry, ttk.Entry)) else fn()
        for tecla, fn in (("<Left>", lambda: self._pasar(-1)), ("<Right>", lambda: self._pasar(1)),
                          ("<plus>", lambda: self.visor.acercar(1.25)), ("<KP_Add>", lambda: self.visor.acercar(1.25)),
                          ("<minus>", lambda: self.visor.acercar(0.8)),
                          ("<KP_Subtract>", lambda: self.visor.acercar(0.8)),
                          ("<Key-0>", self.visor.ajustar), ("<Key-1>", self.visor.real)):
            self.raiz.bind(tecla, atajo(fn))
        self.raiz.bind("<F11>", lambda e: self._pantalla())
        self.raiz.bind("<Escape>", lambda e: self._pantalla() if self.completa else None)
        self.visor.bind("<ButtonPress-1>", lambda e: self.visor.focus_set(), add="+")
        self.tira.c.bind("<Button-1>", lambda e: self.visor.focus_set(), add="+")

    def _ver_config(self):
        self.p_config.grid_remove() if self.p_config.winfo_ismapped() else self.p_config.grid()

    def _pantalla(self):
        self.completa = not self.completa
        self.raiz.attributes("-fullscreen", self.completa)
        for p in (self.p_barra, self.p_lado, self.tira):
            p.grid_remove() if self.completa else p.grid()
        if self.completa:
            self.p_config.grid_remove()
            self.p_zoom.pack_forget()
        else:
            self.p_zoom.pack(fill="x")

    # ============================================================ vigilar
    def _elegir(self, var):
        d = filedialog.askdirectory(parent=self.raiz, title="Elija la carpeta")
        if d:
            var.set(os.path.normpath(d))
        return bool(d)

    def _abrir(self):
        if os.path.isdir(self.v_destino.get()):
            os.startfile(self.v_destino.get())
        else:
            self.msg.showinfo(TITULO, "La carpeta se crea al presionar Iniciar.")

    def _importar(self):
        """Fotos que ya existen: la tarjeta SD, una carpeta de antes..."""
        if not self.vigilante:
            return self.msg.showinfo(TITULO, "Presione Iniciar primero.")
        d = filedialog.askdirectory(parent=self.raiz, title="Carpeta o tarjeta con las fotos")
        if d:
            self.v_estado.set("Buscando fotos...")
            self.vigilante.buscar_en(os.path.normpath(d))

    def _confirmar_importar(self, carpeta, nuevos):
        if not nuevos:
            self.v_estado.set("No hay fotos nuevas en esa carpeta.")
            return
        ocupan = sum(int(clave.rsplit("|", 2)[1]) for _, clave in nuevos)
        libre = shutil.disk_usage(self.sesion.destino).free
        if ocupan + 500_000_000 > libre:
            return self.msg.showwarning(TITULO, f"Son {len(nuevos)} fotos ({ocupan / 1e9:.1f} GB) y donde se guardan "
                                                f"solo quedan {libre / 1e9:.1f} GB libres.")
        if self.msg.askyesno(TITULO, f"Hay {len(nuevos)} foto(s) nuevas ({ocupan / 1e6:.0f} MB) en:\n{carpeta}\n\n"
                                     "Se copian, se leen sus etiquetas y se renombran. Las originales no se tocan."
                                     "\n\n¿Procesarlas?"):
            self.vigilante.procesar_lista(nuevos)
        else:
            self.v_estado.set("Vigilando. Tome fotos con la cámara.")

    def _alternar(self):
        self._detener() if self.vigilante else self._iniciar()

    def _iniciar(self):
        if self.vigilante:
            return
        if _cierre and _cierre.is_alive():   # aun termina la foto que estaba leyendo
            self.v_estado.set("Un momento, terminando la foto anterior...")
            self.raiz.after(300, self._iniciar)
            return
        destino = self.v_destino.get().strip()
        usados = {n: o[1].get().strip() for n, o in self.origenes.items() if o[0].get() and o[1].get().strip()}
        if not usados or not destino:
            return self.msg.showwarning(TITULO, "Marque al menos un origen y elija dónde guardar.")
        unidas = self._unidas_aparte()
        if self.v_aparte.get() and not unidas:
            return self.msg.showwarning(TITULO, "Elija la carpeta para las unidas o desmarque esa opción.")
        if unidas and (not os.path.isabs(unidas) or motor.dentro_de(destino, unidas) and motor.dentro_de(unidas, destino)
                       or any(motor.dentro_de(unidas, c) for c in usados.values())):
            return self.msg.showwarning(TITULO, "La carpeta de las unidas debe ser distinta a la de las fotos "
                                                "renombradas y estar fuera de las que se vigilan. Elija otra.")
        for carpeta in usados.values():
            problema = motor.problema_origen(carpeta)
            if problema:
                return self.msg.showwarning(TITULO, problema)
            if motor.dentro_de(destino, carpeta) or motor.dentro_de(carpeta, destino):
                return self.msg.showwarning(TITULO, "La carpeta donde se guarda debe estar separada de las que "
                                                    "se vigilan. Elija otra.")
            if not os.path.isdir(carpeta) and os.path.isdir(os.path.dirname(carpeta)):
                if self.msg.askyesno(TITULO, f"No existe la carpeta:\n{carpeta}\n\n¿Crearla?"):
                    try:
                        os.mkdir(carpeta)
                    except OSError as ex:
                        self.msg.showwarning(TITULO, f"No se pudo crear {carpeta}:\n{ex}")
        try:
            self.bloqueo = motor.Bloqueo(destino)
            self.sesion = motor.Sesion(destino, self.v_primero.get(), unidas_en=unidas)
            self.sesion.recortar, self.sesion.sin_repetidas = self.v_recortar.get(), self.v_sinrep.get()
            if self.v_poner_logo.get() and self.v_logos.get().strip():
                self.sesion.logos = Logos(self.v_logos.get().strip(), COPIA_LOGOS)
            self.sesion.recalcular()
        except (OSError, ValueError, KeyError) as ex:
            self.sesion = None
            if self.bloqueo:
                self.bloqueo.soltar()
                self.bloqueo = None
            return self.msg.showerror(TITULO, f"No se pudo usar la carpeta donde se guarda:\n{ex}")
        cola = self.cola
        self.vigilante = motor.Vigilante(self.sesion, usados, self.v_existentes.get(),
                                         lambda *a: cola.put(a))
        self.vigilante.iniciar()
        self.unidor = motor.Unidor(self.sesion, self.vigilante.ocupado, lambda *a: cola.put(a))
        self.unidor.start()
        self._guardar_config()
        for n in usados:
            self._luz(n, None, "Conectando...")
        for w in self.fijos:
            w.configure(state="disabled")
        self.b_iniciar.configure(text="Detener")
        self.v_estado.set("Vigilando. Tome fotos con la cámara.")
        self._refrescar()
        if self.tira.filas and self.actual is None:
            self._ver(self.tira.filas[-1][0])

    def _soltar(self):
        """Detiene los hilos y libera la carpeta cuando terminen lo que estaban guardando."""
        global _cierre
        if not self.vigilante:
            return
        vigilante, unidor, bloqueo = self.vigilante, self.unidor, self.bloqueo
        self.vigilante = self.unidor = self.bloqueo = None
        vigilante.detener()
        unidor.fin.set()

        def esperar():
            vigilante.hilos[-1].join()
            unidor.join()
            bloqueo.soltar()
        _cierre = threading.Thread(target=esperar)   # no daemon: al salir no se corta un guardado
        _cierre.start()

    def _detener(self):
        self._soltar()
        self.previa = None
        self.visor.avisar("")
        self._guardar_config()
        for w in self.fijos:
            w.configure(state="normal")
        for n in self.origenes:
            self._luz(n, None, "Detenida")
        self.b_iniciar.configure(text="Iniciar")
        self.v_estado.set("Detenido.")

    def _luz(self, nombre, bien, texto):
        _, _, etiqueta, corta = self.origenes[nombre]
        etiqueta.configure(text=texto[:60], foreground=SUAVE if bien is None else VERDE if bien else ROJO)
        corta.set(f"{'○' if bien is None else '●' if bien else '✕'} {nombre}{'' if bien in (None, True) else ' sin conexión'}")

    def _unidas_aparte(self):
        """Carpeta elegida para las unidas, o '' si van dentro de la general."""
        ruta = self.v_unidas.get().strip()
        return os.path.normpath(ruta) if self.v_aparte.get() and ruta else ""

    def _guardar_config(self):
        cfg = {"origenes": {n: {"usar": o[0].get(), "carpeta": o[1].get().strip()} for n, o in self.origenes.items()},
               "destino": self.v_destino.get().strip(), "etiqueta_primero": self.v_primero.get(),
               "vigilando": self.vigilante is not None, "logos": self.v_logos.get().strip(),
               "poner_logo": self.v_poner_logo.get(), "recortar": self.v_recortar.get(),
               "sin_repetidas": self.v_sinrep.get(), "separadas": self.v_separadas.get(),
               "unidas_aparte": self.v_aparte.get(), "unidas": self.v_unidas.get().strip()}
        try:
            with open(CONFIG, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=1)
        except OSError:
            pass   # sin configuracion guardada el programa funciona igual

    # ============================================================ corregir
    def _corregir(self, fn, *datos):
        if not self.vigilante:
            return self.msg.showinfo(TITULO, "Presione Iniciar para poder corregir.")
        if not self.tira.sel:
            return self.msg.showinfo(TITULO, "Seleccione una o varias fotos en las miniaturas.")
        try:
            fn(set(self.tira.sel), *datos)
        except OSError as ex:
            self.msg.showerror(TITULO, f"No se pudo renombrar:\n{ex}")
        self.visor.focus_set()
        self._refrescar()
        self._mostrar_datos()

    def _asignar(self):
        self._corregir(self.sesion.asignar if self.sesion else None, self.v_item.get())

    def _tipo(self):
        self._corregir(self.sesion.cambiar_tipo if self.sesion else None)

    def _fuera(self):
        self._corregir(self.sesion.dejar_fuera if self.sesion else None)

    # ============================================================ imagen unida
    def _listar_marcas(self):
        logos = self.sesion.logos if self.sesion else None
        self.c_marca.configure(values=[AUTOMATICA, SIN_LOGO, *sorted(logos.mapa if logos else ())])

    def _elegir_marca(self):
        r, valor = self._registro(self.actual), self.v_marca.get()
        self.visor.focus_set()
        if not self.vigilante or not r or not r["item"]:
            self._mostrar_datos()
            return self.msg.showinfo(TITULO, "Seleccione una foto que ya tenga ITEM.")
        self.sesion.elegir_marca(r["item"], None if valor.startswith(AUTOMATICA) else "" if valor == SIN_LOGO else valor)
        self._mostrar_datos()

    def _mostrar_marca(self, r):
        if not self.sesion.logos:
            return self.v_marca.set("Logos desactivados")
        if self.sesion.logos.listos is False:
            return self.v_marca.set("Leyendo los logos...")
        with self.sesion.candado:
            elegida = self.sesion.marcas.get(motor.nombre_item(r["item"])) if r["item"] else None
            marca = self.sesion.marca_automatica(r["item"]) if r["item"] and elegida is None else elegida
        self.v_marca.set(marca or SIN_LOGO if elegida is not None else f"{AUTOMATICA}: {marca or 'no reconocida'}")

    def _ver_unida(self):
        """Alterna entre la foto y la imagen unida de su ITEM."""
        r = self._registro(self.actual)
        if self.unida:
            return self._ver(self.actual)
        if not r or not r["item"]:
            return self.msg.showinfo(TITULO, "Seleccione una foto que ya tenga ITEM.")
        self.unida = motor.nombre_item(r["item"])
        if os.path.exists(self.sesion.ruta_unida(self.unida)):
            self._mostrar_unida()
        elif self.unidor:
            self.visor.avisar("Armando la imagen unida...")
            self.unidor.rehacer(self.unida)

    def _mostrar_unida(self):
        ruta = self.sesion.ruta_unida(self.unida)
        self.visor.aviso = f"Imagen unida · {self.unida}"
        self.cargador.grande("unida:" + self.unida, lambda: leer_bytes(ruta))

    def _usar(self):
        destino, separadas = self.v_destino.get().strip(), self.v_separadas.get()
        carpeta = destino if separadas else self._unidas_aparte() or os.path.join(destino, motor.UNIDAS)
        if not os.path.isdir(carpeta) or not motor.fotos_motor.listar_fotos(carpeta):
            return self.msg.showinfo(TITULO, "Todavía no hay fotos con ITEM para usar.")
        if not separadas and self._unidas_aparte() and self.sesion:   # carpeta compartida: puede tener de todo
            propias = {n.casefold() + ".jpg" for n in self.sesion.unidas}
            ajenas = [f for f in map(os.path.basename, motor.fotos_motor.listar_fotos(carpeta))
                      if f.casefold() not in propias]
            if ajenas and not self.msg.askyesno(TITULO, f"En la carpeta de las unidas hay {len(ajenas)} imagen(es) que "
                                                "no hizo este programa y también se cargarían:\n\n"
                                                + "\n".join(ajenas[:12]) + "\n\n¿Cargar todas?"):
                return
        faltan = self._faltan_en_excel()
        if faltan and not self.msg.askyesno(TITULO, "Estos ITEM no aparecen en el Excel. Puede ser una etiqueta mal "
                                            "leída; saldrían sin ficha:\n\n" + ", ".join(faltan[:30])
                                            + "\n\n¿Usarlas de todos modos?"):
            return
        self.al_usar(carpeta, separadas, destino)

    def _faltan_en_excel(self):
        try:
            conocidos = self.items_excel()
        except Exception:   # un Excel con problemas se informa en Visualia; no impide usar las fotos
            conocidos = None
        if not conocidos or not self.sesion:
            return []
        return sorted({r["item"] for r in self.sesion.fotos if r["item"] and product_key(r["item"]) not in conocidos})

    # ============================================================ fotos
    def _registro(self, huella):
        return next((r for r in self.sesion.fotos if r["huella"] == huella), None) if self.sesion else None

    def _lector(self, huella):
        sesion = self.sesion

        def leer():
            # con el candado: si la foto estuviera abierta, Windows no dejaria renombrarla
            with sesion.candado:
                r = next(r for r in sesion.fotos if r["huella"] == huella)
                return leer_bytes(os.path.join(sesion.destino, r["archivo"]))
        return leer

    def _pedir_mini(self, huella):
        self.cargador.mini(huella, self._lector(huella))

    def _ver(self, huella):
        """Muestra una foto ya guardada."""
        self.actual, self.previa, self.unida = huella, None, None
        self.tira.actual, self.tira.sel = huella, {huella}
        self.visor.aviso = ""
        self.tira.ver(huella)
        self._mostrar_datos()
        self.cargador.grande(huella, self._lector(huella))

    def _pasar(self, paso):
        i = self.tira.indice(self.actual)
        if i is not None and 0 <= i + paso < len(self.tira.filas):
            self._ver(self.tira.filas[i + paso][0])

    def _mostrar_datos(self):
        r = self._registro(self.actual)
        if r:
            self.v_nombre.set(os.path.basename(r["archivo"]))
            self.v_item.set(r["item"])
            fecha, hora = r["hora"][:10].split(":"), r["hora"][11:19]
            self.v_datos.set(f"{'Etiqueta' if r['tipo'] == 'ETIQUETA' else 'Producto'}"
                             f"{'' if r['item'] else ' · falta el ITEM'}\n"
                             f"Tomada: {fecha[2]}/{fecha[1]}/{fecha[0]} {hora}\n"
                             f"Original: {r['original']}\nLlegó por: {r['origen']}")
            self._mostrar_marca(r)

    def _escribiendo(self):
        """No cambiar de foto mientras se escribe un ITEM: se asignaria a la foto equivocada."""
        r = self._registro(self.actual)
        return self.raiz.focus_get() is self.e_item and self.v_item.get().strip().upper() != (r["item"] if r else "")

    def _seguir(self):
        return self.v_seguir.get() and not self._escribiendo()

    def _refrescar(self):
        with self.sesion.candado:
            fotos = sorted(self.sesion.fotos, key=lambda r: (r["hora"], r["original"]))
            filas = [(r["huella"], os.path.basename(r["archivo"]), r["tipo"], r["item"],
                      r.get("fuera", False)) for r in fotos
                     if os.path.exists(os.path.join(self.sesion.destino, r["archivo"]))]   # sin las borradas
        self.tira.poner(filas)

    def _revisar_cola(self):
        try:
            while True:
                self._atender(*self.cola.get_nowait())
        except queue.Empty:
            pass
        self.reloj = self.raiz.after(60, self._revisar_cola)

    def _atender(self, evento, *d):
        if evento == "imagen":
            tipo, clave, im, info = d
            if tipo == "mini":
                self.tira.recibir(clave, im)
            elif clave == self.cargador.pedida:
                self.v_camara.set(info)
                self.histograma.poner(im)
                self.visor.mostrar(im, "" if im else "La foto ya no está en la carpeta")
        elif evento == "foto":
            r = d[0]
            self._refrescar()
            if self.previa and os.path.basename(self.previa) == r["original"]:
                # ya esta en pantalla: se conserva el zoom que se haya hecho mientras tanto
                self.actual, self.previa = r["huella"], None
                self.tira.actual, self.tira.sel = r["huella"], {r["huella"]}
                self.tira.ver(r["huella"])
                self.visor.avisar("")
            elif self._seguir() or not self._registro(self.actual):   # la actual pudo cambiarse por la completa
                self._ver(r["huella"])
            if not self._escribiendo():
                self._mostrar_datos()
            self.v_estado.set(f"Etiqueta leída: {r['item']}" if r["tipo"] == "ETIQUETA" and r["item"]
                              else "Etiqueta sin ITEM legible: escríbalo a la derecha" if r["tipo"] == "ETIQUETA"
                              else f"Foto recibida: {r['original']}")
        elif not self.vigilante:
            return
        elif evento == "llegando":
            quedan = len(self.vigilante.en_cola) - 1
            self.v_estado.set(f"Leyendo {os.path.basename(d[0])}..." + (f" Quedan {quedan}." if quedan > 0 else ""))
            if self._seguir():
                self.previa, self.unida = d[0], None
                self.visor.aviso = "Foto nueva · buscando etiqueta..."
                self.v_nombre.set(os.path.basename(d[0]))
                self.v_datos.set("")
                self.cargador.grande(d[0], lambda: leer_bytes(d[0]))
        elif evento == "origen":
            self._luz(*d)
        elif evento == "unida":
            sin = " · sin logo: marca no reconocida" if self.sesion.logos and not d[1] else ""
            self.v_estado.set(f"Imagen unida lista: {d[0]}.jpg{f' · logo {d[1]}' if d[1] else sin}")
            self._mostrar_datos()
            self._refrescar()
            if self.unida and self.unida.casefold() == d[0].casefold():
                self._mostrar_unida()
        elif evento == "marcas":
            r = self._registro(self.actual)
            if r:
                self._mostrar_marca(r)
        elif evento == "halladas":
            self._confirmar_importar(*d)
        elif evento == "error":
            self.v_estado.set(d[0][:100])
            if self.previa:
                self.previa = None
                self.visor.avisar("")

    def _cerrar(self):
        self._guardar_config()
        self.raiz.destroy()

    def _terminar(self):
        """Tambien al cerrar Visualia con esta ventana abierta."""
        if self.reloj:
            self.raiz.after_cancel(self.reloj)
            self.reloj = None
        self._soltar()
        self.cargador.cerrar()


def abrir(padre, al_usar, items_excel):
    """Ventana dentro de Visualia."""
    ventana = tk.Toplevel(padre)
    Ventana(ventana, al_usar, items_excel)
    ventana.state("zoomed")
    return ventana


def main():
    raiz = tk.Tk()
    ttk.Style(raiz).theme_use("clam")
    Ventana(raiz)
    raiz.state("zoomed")
    raiz.mainloop()


if __name__ == "__main__":
    main()
