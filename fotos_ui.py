"""Fotos por ITEM - ventana de Visualia que prepara las fotos antes de generar.
Galeria de fotos agrupadas por producto. Correcciones con un clic:
  N = nuevo producto desde la foto seleccionada      U = unir con el producto anterior
  E = es etiqueta / es producto                       Espacio = usar / no usar
  A = mover al producto anterior                      S = mover al producto siguiente
"""
import json, os, queue, threading, time, traceback
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk

import fotos_motor as motor
from product_sources import product_key
from ui_comun import Avisos

TW, TH = 150, 100          # tamano de miniatura
AZUL, NARANJA, GRIS = "#1e6fff", "#f0a000", "#9a9a9a"
CABECERAS = ("#dfe9f7", "#e6f4e1")


class VentanaFotos(tk.Toplevel):
    """items_excel(): conjunto de claves de la ficha, o None si no hay Excel configurado.
    al_usar(carpeta, por_separado, salida): carga el resultado en la pantalla principal."""

    def __init__(self, padre, items_excel=lambda: None, al_usar=lambda *a: None):
        super().__init__(padre)
        self._msg = Avisos(self)
        self.items_excel, self.al_usar = items_excel, al_usar
        self.conocidos = None
        self.title("Preparar fotos por ITEM")
        self.geometry("1280x800")
        self.minsize(1260, 660)
        self.filas, self.minis, self.cola = [], {}, queue.Queue()
        self.sel, self.ancla, self.tiles = set(), None, {}
        self.ocupado = False
        self.v_carpeta, self.v_salida = tk.StringVar(), tk.StringVar()
        self.v_primero = tk.BooleanVar(value=False)
        self.v_sinrep = tk.BooleanVar(value=True)
        self.v_solo = tk.BooleanVar(value=True)
        self.v_recortar = tk.BooleanVar(value=False)
        self.v_separadas = tk.BooleanVar(value=False)
        self.v_item = tk.StringVar()
        self.v_estado = tk.StringVar(value="Elija la carpeta donde estan las fotos y presione 1. Leer etiquetas.")
        self._columnas = 5
        self._armar()
        self._reloj = self.after(100, self._revisar_cola)
        self.protocol("WM_DELETE_WINDOW", self._cerrar)
        # Atajos solo en esta ventana: con bind_all bloquearian esas letras al escribir el prompt.
        for tecla, fn in (("<Key-n>", self._nuevo), ("<Key-u>", self._unir),
                          ("<Key-a>", self._mover_anterior), ("<Key-s>", self._mover_siguiente),
                          ("<Key-e>", self._etiqueta), ("<space>", self._usar)):
            self.bind(tecla, self._atajo(fn))

    def _cerrar(self):
        if self.ocupado and not messagebox.askyesno(
                "Trabajo en curso", "Todavia se estan procesando fotos. ¿Cerrar de todos modos?", parent=self):
            return
        self.after_cancel(self._reloj)
        self.destroy()

    # ============================================================ interfaz
    def _armar(self):
        st = ttk.Style(self)
        st.configure("Grande.TButton", font=("Segoe UI", 11, "bold"), padding=6)
        st.configure("Accion.TButton", padding=4)

        arriba = ttk.Frame(self, padding=(10, 8, 10, 4))
        arriba.pack(fill="x")
        ttk.Label(arriba, text="Carpeta de fotos:").grid(row=0, column=0, sticky="w")
        ttk.Entry(arriba, textvariable=self.v_carpeta).grid(row=0, column=1, sticky="we", padx=6)
        ttk.Button(arriba, text="Elegir...", command=self._elegir_carpeta).grid(row=0, column=2)
        ttk.Label(arriba, text="Guardar resultado en:").grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(arriba, textvariable=self.v_salida).grid(row=1, column=1, sticky="we", padx=6, pady=(4, 0))
        ttk.Button(arriba, text="Elegir...", command=self._elegir_salida).grid(row=1, column=2, pady=(4, 0))
        arriba.columnconfigure(1, weight=1)

        pasos = ttk.Frame(self, padding=(10, 4))
        pasos.pack(fill="x")
        self.b_leer = ttk.Button(pasos, text="1. Leer etiquetas", style="Grande.TButton", command=self._leer)
        self.b_leer.pack(side="left")
        ttk.Checkbutton(pasos, text="La etiqueta se fotografia ANTES del producto",
                        variable=self.v_primero, command=self._reagrupar).pack(side="left", padx=10)
        self.b_gen = ttk.Button(pasos, text="2. Generar carpetas", style="Grande.TButton",
                                command=self._generar, state="disabled")
        self.b_usar = ttk.Button(pasos, text="3. Usar en Visualia", style="Grande.TButton",
                                 command=self._usar_en_visualia, state="disabled")
        self.b_usar.pack(side="right", padx=(6, 0))
        self.b_gen.pack(side="right")
        opc = ttk.Frame(pasos)
        opc.pack(side="right", padx=10)
        ttk.Checkbutton(opc, text="Quitar fotos repetidas (mismo producto y color)",
                        variable=self.v_sinrep).pack(anchor="w")
        ttk.Checkbutton(opc, text="2_POR_ITEM: copiar solo fotos de producto (sin etiquetas ni descartadas)",
                        variable=self.v_solo).pack(anchor="w")
        ttk.Checkbutton(opc, text="3_UNIDAS: quitar el fondo (sin marcar = fotos completas, para IA)",
                        variable=self.v_recortar).pack(anchor="w")
        ttk.Checkbutton(opc, text="En Visualia: enviar cada foto por separado (mas detalle y mas costo)",
                        variable=self.v_separadas).pack(anchor="w")

        acc = ttk.LabelFrame(self, text="Corregir (haga clic en una foto; Ctrl+clic o Shift+clic para varias)",
                             padding=6)
        acc.pack(fill="x", padx=10)
        botones = ttk.Frame(acc)
        botones.pack(fill="x")
        asignar = ttk.Frame(acc)
        asignar.pack(fill="x", pady=(6, 0))
        for texto, fn in (("Mover al producto anterior  [A]", self._mover_anterior),
                          ("Mover al siguiente  [S]", self._mover_siguiente),
                          ("Mover a producto N\u00ba...", self._mover_numero),
                          ("Nuevo producto desde aqui  [N]", self._nuevo),
                          ("Unir con el anterior  [U]", self._unir),
                          ("Etiqueta / Producto  [E]", self._etiqueta),
                          ("Usar / No usar  [Espacio]", self._usar)):
            ttk.Button(botones, text=texto, style="Accion.TButton", command=fn).pack(side="left", padx=3)
        ttk.Label(asignar, text="ITEM del producto seleccionado:").pack(side="left", padx=(3, 0))
        e = ttk.Entry(asignar, textvariable=self.v_item, width=20)
        e.pack(side="left", padx=6)
        e.bind("<Return>", lambda ev: self._asignar())
        ttk.Button(asignar, text="Asignar", style="Accion.TButton", command=self._asignar).pack(side="left")

        abajo = ttk.Frame(self, padding=(10, 0, 10, 8))
        abajo.pack(side="bottom", fill="x")
        self.barra = ttk.Progressbar(abajo, mode="determinate")
        self.barra.pack(fill="x")
        ttk.Label(abajo, textvariable=self.v_estado, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(3, 0))

        centro = ttk.PanedWindow(self, orient="horizontal")
        centro.pack(fill="both", expand=True, padx=10, pady=6)
        izq = ttk.Frame(centro)
        self.lienzo = tk.Canvas(izq, bg="white", highlightthickness=0)
        sb = ttk.Scrollbar(izq, orient="vertical", command=self.lienzo.yview)
        self.lienzo.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.lienzo.pack(side="left", fill="both", expand=True)
        self.galeria = tk.Frame(self.lienzo, bg="white")
        self._win = self.lienzo.create_window((0, 0), window=self.galeria, anchor="nw")
        self.galeria.bind("<Configure>", lambda e: self.lienzo.configure(scrollregion=self.lienzo.bbox("all")))
        self.lienzo.bind("<Configure>", self._al_redimensionar)
        self.bind("<MouseWheel>", self._rueda)
        centro.add(izq, weight=4)

        der = ttk.Frame(centro, padding=(8, 0))
        self.vista = ttk.Label(der, text="(haga clic en una foto)", anchor="center")
        self.vista.pack(fill="x")
        self.v_info = tk.StringVar()
        ttk.Label(der, textvariable=self.v_info, justify="left", wraplength=340).pack(anchor="w", pady=6)
        ttk.Label(der, justify="left", foreground="#444", wraplength=340, text=(
            "Como corregir:\n"
            "- Fotos en el producto equivocado: seleccionelas y presione A (pasan al producto "
            "de arriba), S (al de abajo) o use Mover a producto N\u00ba.\n"
            "- Si un producto tiene fotos de OTRO producto: clic en la primera foto del otro "
            "producto y presione N.\n"
            "- Si un producto quedo partido en dos: clic en una foto del segundo y presione U.\n"
            "- Escriba o corrija el ITEM en la cabecera de cada producto.\n"
            "- Fotos con mano, etiqueta o tarjeta: E (borde naranja).\n"
            "- Fotos borrosas, con mucho fondo o que no quiere: Espacio (quedan grises, no se usan).\n\n"
            "Las correcciones se guardan solas.")).pack(anchor="w")
        centro.add(der, weight=1)

    def _rueda(self, ev):
        w = self.winfo_containing(ev.x_root, ev.y_root)
        while w is not None and w is not self.lienzo:
            w = w.master
        if w is self.lienzo:
            self.lienzo.yview_scroll(int(-ev.delta / 120) * 3, "units")

    def _al_redimensionar(self, ev):
        self.lienzo.itemconfigure(self._win, width=ev.width)
        cols = max(1, (ev.width - 10) // (TW + 16))
        if cols != self._columnas:
            self._columnas = cols
            if self.filas:
                self._dibujar()

    # ============================================================ carpetas
    def _elegir_carpeta(self):
        d = filedialog.askdirectory(parent=self, title="Carpeta donde estan las fotos")
        if d:
            d = os.path.normpath(d)
            self.v_carpeta.set(d)
            self.v_salida.set(d.rstrip("\\/") + "_PROCESADO")

    def _elegir_salida(self):
        d = filedialog.askdirectory(parent=self, title="Donde guardar las 3 carpetas")
        if d:
            self.v_salida.set(os.path.normpath(d))

    def _trabajo(self):
        return os.path.join(self.v_salida.get(), "_trabajo")

    # ============================================================ hilos y progreso
    def _en_hilo(self, fn):
        self.ocupado = True
        self.b_leer.configure(state="disabled")
        self.b_gen.configure(state="disabled")
        self.b_usar.configure(state="disabled")

        def correr():
            try:
                fn()
            except Exception as ex:
                self.cola.put(("error", f"{ex}\n\n{traceback.format_exc()}"))
        threading.Thread(target=correr, daemon=True).start()

    def _progreso(self, i, n, msg):
        ahora = time.time()
        if i <= 1 or getattr(self, "_t0", None) is None or n != getattr(self, "_n", None):
            self._t0, self._i0, self._n = ahora, i, n
        hechas, seg = i - self._i0, ahora - self._t0
        if hechas >= 3 and seg > 2:
            resta = int((n - i) * seg / hechas)
            msg += f"   -   faltan aprox. {resta // 60} min {resta % 60:02d} s" if resta >= 60 else f"   -   faltan {resta} s"
        self.cola.put(("prog", i, n, msg))

    def _revisar_cola(self):
        try:
            while True:
                m = self.cola.get_nowait()
                if m[0] == "prog":
                    self.barra.configure(maximum=m[2], value=m[1])
                    self.v_estado.set(m[3])
                elif m[0] == "leido":
                    self._fin_lectura(m[1])
                elif m[0] == "generado":
                    self._fin_generar(m[1])
                elif m[0] == "error":
                    self._libre()
                    self.v_estado.set("Ocurrio un error.")
                    self._msg.showerror("Error", m[1][:1500])
        except queue.Empty:
            pass
        self._reloj = self.after(100, self._revisar_cola)

    def _libre(self):
        self.ocupado = False
        self.b_leer.configure(state="normal")
        self.b_gen.configure(state="normal" if self.filas else "disabled")

    # ============================================================ paso 1
    def _leer(self):
        carpeta, salida = self.v_carpeta.get().strip(), self.v_salida.get().strip()
        if not os.path.isdir(carpeta):
            return self._msg.showwarning("Falta carpeta", "Elija la carpeta donde estan las fotos.")
        if not salida:
            return self._msg.showwarning("Falta carpeta", "Elija donde guardar el resultado.")
        if not motor.listar_fotos(carpeta):
            return self._msg.showwarning("Sin fotos", "Esa carpeta no tiene fotos JPG o PNG.")
        trabajo, primero = self._trabajo(), self.v_primero.get()

        def tarea():
            filas = motor.escanear(carpeta, trabajo, primero, self._progreso)
            dmini = os.path.join(trabajo, "miniaturas")
            os.makedirs(dmini, exist_ok=True)
            for i, r in enumerate(filas, 1):
                self._progreso(i, len(filas), f"Preparando miniaturas {i}/{len(filas)}")
                ruta = os.path.join(dmini, r["archivo"] + ".png")
                if os.path.exists(ruta):
                    with Image.open(ruta) as m:
                        if max(m.size) >= TW - 2:
                            continue
                im = motor.abrir_pil(os.path.join(carpeta, r["archivo"]), 400)
                im.thumbnail((TW, TH))
                im.save(ruta)
            self.cola.put(("leido", filas))
        self._en_hilo(tarea)

    def _fin_lectura(self, filas):
        guardado = os.path.join(self._trabajo(), "revision.json")
        if os.path.exists(guardado):
            try:
                with open(guardado, encoding="utf-8") as f:
                    previo = json.load(f)
                if (sorted(r["archivo"] for r in previo) == sorted(r["archivo"] for r in filas)
                        and all("grupo" in r for r in previo)
                        and self._msg.askyesno("Correcciones guardadas",
                                                "Hay correcciones de una revision anterior de estas fotos.\n"
                                                "¿Desea recuperarlas?")):
                    filas = previo
            except Exception:
                pass
        try:
            self.conocidos = self.items_excel()
        except Exception as ex:
            self.conocidos = None
            messagebox.showwarning("Excel", f"No se pudo leer el Excel para comparar los ITEM:\n{ex}", parent=self)
        if self.conocidos is not None:
            self.conocidos = {motor.nombre_archivo(c).casefold() for c in self.conocidos}
        self.minis = {}
        self.filas, self.sel, self.ancla = filas, set(), None
        self._dibujar()
        self._libre()
        self._resumen()

    def _fuera_del_excel(self, item):
        return bool(item) and self.conocidos is not None \
            and motor.nombre_archivo(product_key(item)).casefold() not in self.conocidos

    def _faltan_en_excel(self):
        return sorted({self.filas[g[0]]["item"] for g in self._grupos()
                       if self._fuera_del_excel(self.filas[g[0]]["item"])})

    def _resumen(self):
        grupos = self._grupos()
        sin = sum(1 for g in grupos if not self.filas[g[0]]["item"])
        txt = f"{len(self.filas)} fotos en {len(grupos)} productos."
        if sin:
            txt += f"  {sin} producto(s) SIN ITEM (cabecera roja): escriba el item."
        fuera = self._faltan_en_excel()
        if fuera:
            txt += f"  {len(fuera)} ITEM no esta(n) en el Excel (cabecera amarilla)."
        self.v_estado.set(txt + "  Revise y presione 2. Generar carpetas.")

    def _reagrupar(self):
        if self.filas and not self.ocupado:
            if self._msg.askyesno("Reagrupar",
                                   "Se rearman los productos y se pierden las correcciones hechas. ¿Continuar?"):
                motor.agrupar(self.filas, self.v_primero.get())
                self._cambio()
            else:
                self.v_primero.set(not self.v_primero.get())

    # ============================================================ galeria
    def _grupos(self):
        """Lista de listas de indices: fotos seguidas con el mismo grupo."""
        out = []
        for i, r in enumerate(self.filas):
            if out and self.filas[out[-1][-1]]["grupo"] == r["grupo"]:
                out[-1].append(i)
            else:
                out.append([i])
        return out

    def _mini(self, archivo):
        if archivo not in self.minis:
            ruta = os.path.join(self._trabajo(), "miniaturas", archivo + ".png")
            try:
                self.minis[archivo] = ImageTk.PhotoImage(Image.open(ruta))
            except Exception:
                self.minis[archivo] = None
        return self.minis[archivo]

    def _dibujar(self):
        y = self.lienzo.yview()[0]
        for w in self.galeria.winfo_children():
            w.destroy()
        self.tiles = {}
        cols, fila = self._columnas, 0
        for c in range(cols):
            self.galeria.columnconfigure(c, weight=0)
        for n, idxs in enumerate(self._grupos()):
            r0 = self.filas[idxs[0]]
            item = r0["item"]
            usar = sum(1 for i in idxs if self.filas[i]["usar"] == "SI")
            fuera = self._fuera_del_excel(item)
            color = "#ffd0d0" if not item else "#fff0b3" if fuera else CABECERAS[n % 2]
            cab = tk.Frame(self.galeria, bg=color, padx=8, pady=4)
            cab.grid(row=fila, column=0, columnspan=cols, sticky="we", pady=(12, 2), padx=4)
            tk.Label(cab, text=f"Producto {n + 1}", bg=color, font=("Segoe UI", 11, "bold")).pack(side="left")
            tk.Label(cab, text="   ITEM:", bg=color).pack(side="left")
            var = tk.StringVar(value=item)
            ent = ttk.Entry(cab, textvariable=var, width=16, font=("Segoe UI", 11))
            ent.pack(side="left", padx=4)
            fn = lambda ev=None, g=r0["grupo"], v=var: self._item_grupo(g, v.get())
            ent.bind("<Return>", fn)
            ent.bind("<FocusOut>", fn)
            tk.Label(cab, bg=color, text=f"{len(idxs)} fotos, {usar} de producto para usar"
                     + ("     <-- FALTA EL ITEM" if not item else
                        "     <-- NO ESTA EN EL EXCEL" if fuera else "")).pack(side="left", padx=8)
            fila += 1
            for k, i in enumerate(idxs):
                t = self._tile(i)
                t.grid(row=fila + k // cols, column=k % cols, padx=4, pady=4, sticky="n")
            fila += (len(idxs) + cols - 1) // cols
        self.update_idletasks()
        self.lienzo.configure(scrollregion=self.lienzo.bbox("all"))
        self.lienzo.yview_moveto(y)

    def _tile(self, i):
        r = self.filas[i]
        f = tk.Frame(self.galeria, bg="white", highlightthickness=4)
        img = self._mini(r["archivo"])
        if img:
            lb = tk.Label(f, image=img, bg="white", width=TW, height=TH)
        else:
            lb = tk.Label(f, text="?", bg="white", width=20, height=6)
        lb.pack()
        cap = tk.Label(f, bg="white", font=("Segoe UI", 8))
        cap.pack(fill="x")
        for w in (f, lb, cap):
            w.bind("<Button-1>", lambda ev, i=i: self._clic(i, ev))
            w.bind("<Double-Button-1>", lambda ev, i=i: self._grande(i))
        self.tiles[i] = (f, lb, cap)
        self._pintar(i)
        return f

    def _pintar(self, i):
        f, lb, cap = self.tiles[i]
        r = self.filas[i]
        if i in self.sel:
            borde = AZUL
        elif r["tipo"] == "ETIQUETA":
            borde = NARANJA
        elif r["usar"] != "SI":
            borde = GRIS
        else:
            borde = "white"
        f.configure(highlightbackground=borde, highlightcolor=borde)
        estado = "ETIQUETA" if r["tipo"] == "ETIQUETA" else ("NO USAR" if r["usar"] != "SI" else "")
        bg = "#e0e0e0" if estado == "NO USAR" else "white"
        f.configure(bg=bg)
        cap.configure(text=f"{r['archivo']}  {estado}", bg=bg,
                      fg="#c06000" if estado == "ETIQUETA" else ("#777" if estado else "black"))

    # ============================================================ seleccion
    def _clic(self, i, ev):
        ctrl, shift = ev.state & 0x4, ev.state & 0x1
        if shift and self.ancla is not None:
            a, b = sorted((self.ancla, i))
            rango = set(range(a, b + 1))
            self.sel = (self.sel | rango) if ctrl else rango
        elif ctrl:
            self.sel ^= {i}
            self.ancla = i
        else:
            self.sel, self.ancla = {i}, i
        for k in self.tiles:
            self._pintar(k)
        self.v_item.set(self.filas[i]["item"])
        self._vista(i)
        self.focus_set()

    def _vista(self, i):
        r = self.filas[i]
        try:
            im = motor.abrir_pil(os.path.join(self.v_carpeta.get(), r["archivo"]), 900)
            im.thumbnail((340, 260))
            self._img_vista = ImageTk.PhotoImage(im)
            self.vista.configure(image=self._img_vista, text="")
        except Exception:
            self.vista.configure(image="", text="(no se pudo abrir)")
        tipo = "Etiqueta" if r["tipo"] == "ETIQUETA" else ("Producto" if r["usar"] == "SI" else "Producto (NO se usa)")
        self.v_info.set(f"{r['archivo']}\nITEM: {r['item'] or '(sin item)'}\nTipo: {tipo}\n"
                        f"Seleccionadas: {len(self.sel)}   (doble clic = ver grande)")

    def _grande(self, i):
        top = tk.Toplevel(self)
        top.title(self.filas[i]["archivo"] + "  (clic o Esc para cerrar)")
        im = motor.abrir_pil(os.path.join(self.v_carpeta.get(), self.filas[i]["archivo"]), 1600)
        im.thumbnail((self.winfo_screenwidth() - 100, self.winfo_screenheight() - 150))
        top._img = ImageTk.PhotoImage(im)
        tk.Label(top, image=top._img).pack()
        top.bind("<Escape>", lambda e: top.destroy())
        top.bind("<Button-1>", lambda e: top.destroy())
        top.focus_set()

    # ============================================================ acciones
    def _atajo(self, fn):
        def h(ev):
            if isinstance(self.focus_get(), (tk.Entry, ttk.Entry)) or self.ocupado or not self.filas:
                return None
            fn()
            return "break"
        return h

    def _necesita_sel(self):
        if not self.sel:
            self._msg.showinfo("Seleccione", "Primero haga clic en una foto.")
            return False
        return True

    def _cambio(self):
        self.b_usar.configure(state="disabled")  # lo generado ya no refleja esta revision
        self._dibujar()
        self._resumen()
        try:
            with open(os.path.join(self._trabajo(), "revision.json"), "w", encoding="utf-8") as f:
                json.dump(self.filas, f)
        except Exception:
            pass
        if self.sel:
            self._vista(max(self.sel))

    def _mover_a(self, gdestino, al_final=True):
        """Mueve las fotos seleccionadas al producto gdestino (toman su ITEM)."""
        movidas = [self.filas[i] for i in sorted(self.sel)]
        resto = [r for k, r in enumerate(self.filas) if k not in self.sel]
        pos_dest = [k for k, r in enumerate(resto) if r["grupo"] == gdestino]
        if not pos_dest:
            return self.v_estado.set("No hay producto destino.")
        item = resto[pos_dest[0]]["item"]
        for r in movidas:
            r["grupo"], r["item"] = gdestino, item
        pos = pos_dest[-1] + 1 if al_final else pos_dest[0]
        self.filas = resto[:pos] + movidas + resto[pos:]
        self.sel = set(range(pos, pos + len(movidas)))
        self.ancla = pos
        self._cambio()
        self.v_estado.set(f"{len(movidas)} foto(s) movidas al producto con ITEM {item or '(sin item)'}.")

    def _num_grupo(self, i):
        for n, idxs in enumerate(self._grupos()):
            if i in idxs:
                return n
        return 0

    def _mover_anterior(self):
        if not self._necesita_sel():
            return
        grupos = self._grupos()
        n = self._num_grupo(min(self.sel))
        if n == 0:
            return self.v_estado.set("Es el primer producto: no hay producto anterior.")
        self._mover_a(self.filas[grupos[n - 1][0]]["grupo"], al_final=True)

    def _mover_siguiente(self):
        if not self._necesita_sel():
            return
        grupos = self._grupos()
        n = self._num_grupo(max(self.sel))
        if n >= len(grupos) - 1:
            return self.v_estado.set("Es el ultimo producto: no hay producto siguiente.")
        self._mover_a(self.filas[grupos[n + 1][0]]["grupo"], al_final=False)

    def _mover_numero(self):
        if not self._necesita_sel():
            return
        grupos = self._grupos()
        n = simpledialog.askinteger("Mover fotos", f"¿A que producto mover las {len(self.sel)} foto(s)?\n"
                                    f"Escriba el numero (1 a {len(grupos)}):", parent=self,
                                    minvalue=1, maxvalue=len(grupos))
        if n:
            self._mover_a(self.filas[grupos[n - 1][0]]["grupo"], al_final=True)

    def _nuevo(self):
        """La foto seleccionada y las que le siguen (del mismo producto) pasan a ser un producto nuevo."""
        if not self._necesita_sel():
            return
        i = min(self.sel)
        g = self.filas[i]["grupo"]
        if i == 0 or self.filas[i - 1]["grupo"] != g:
            return self.v_estado.set("Esa foto ya es la primera de su producto. Para pasarla al producto "
                                     "de arriba use A (Mover al producto anterior).")
        nuevo = max(r["grupo"] for r in self.filas) + 1
        antes = [r for r in self.filas[:i] if r["grupo"] == g]
        despues = []
        for r in self.filas[i:]:
            if r["grupo"] != g:
                break
            despues.append(r)
        item_antes, item_despues = motor.item_de(antes), motor.item_de(despues)
        for r in despues:
            r["grupo"], r["item"] = nuevo, item_despues
        if item_antes or item_despues:  # el item leido manda; si no hay lectura, se conserva el escrito
            for r in antes:
                r["item"] = item_antes
        self._cambio()

    def _unir(self):
        """El producto de la foto seleccionada se une al producto anterior."""
        if not self._necesita_sel():
            return
        i = min(self.sel)
        g = self.filas[i]["grupo"]
        ini = i
        while ini > 0 and self.filas[ini - 1]["grupo"] == g:
            ini -= 1
        if ini == 0:
            return self.v_estado.set("Es el primer producto: no hay anterior.")
        previo = self.filas[ini - 1]
        gp, item = previo["grupo"], previo["item"] or self.filas[i]["item"]
        for r in self.filas:
            if r["grupo"] in (g, gp):
                r["grupo"], r["item"] = gp, item
        self._cambio()

    def _etiqueta(self):
        if not self._necesita_sel():
            return
        todas = all(self.filas[i]["tipo"] == "ETIQUETA" for i in self.sel)
        for i in self.sel:
            r = self.filas[i]
            r["tipo"], r["usar"] = ("FOTO", "SI") if todas else ("ETIQUETA", "NO")
        self._cambio()

    def _usar(self):
        if not self._necesita_sel():
            return
        fotos = [i for i in self.sel if self.filas[i]["tipo"] == "FOTO"]
        nuevo = "NO" if all(self.filas[i]["usar"] == "SI" for i in fotos) else "SI"
        for i in fotos:
            self.filas[i]["usar"] = nuevo
        self._cambio()

    def _item_grupo(self, g, item):
        item = item.strip().upper()
        cambia = [r for r in self.filas if r["grupo"] == g and r["item"] != item]
        if cambia:
            for r in cambia:
                r["item"] = item
            self.after(10, self._cambio)

    def _asignar(self):
        if not self._necesita_sel():
            return
        item = self.v_item.get().strip().upper()
        for g in {self.filas[i]["grupo"] for i in self.sel}:
            for r in self.filas:
                if r["grupo"] == g:
                    r["item"] = item
        self._cambio()

    # ============================================================ paso 2
    def _generar(self):
        carpeta, salida = self.v_carpeta.get(), self.v_salida.get()
        if os.path.normcase(os.path.abspath(salida)) == os.path.normcase(os.path.abspath(carpeta)):
            return self._msg.showwarning("Carpeta", "La carpeta de resultado debe ser distinta a la de las fotos.")
        self.focus_set()  # guarda un ITEM que se este escribiendo
        self.update()
        sin = [n + 1 for n, g in enumerate(self._grupos()) if not self.filas[g[0]]["item"]]
        if sin and not self._msg.askyesno(
                "Productos sin ITEM", f"Los productos {', '.join(map(str, sin[:15]))} no tienen ITEM y no se "
                                      "copiaran a 2_POR_ITEM ni a 3_UNIDAS.\n\n¿Generar de todos modos?"):
            return
        fuera = self._faltan_en_excel()
        if fuera and not self._msg.askyesno(
                "ITEM que no estan en el Excel", "Estos ITEM no aparecen en el Excel. Puede ser una etiqueta mal "
                "leida; en Visualia saldrian sin ficha ni logo:\n\n" + ", ".join(fuera[:30])
                + "\n\n¿Generar de todos modos?"):
            return
        filas = [dict(r) for r in self.filas]
        op = dict(sin_repetidas=self.v_sinrep.get(), solo_producto=self.v_solo.get(),
                  recortar=self.v_recortar.get())

        def tarea():
            self.errores = motor.procesar(filas, carpeta, salida, max_union=6, progreso=self._progreso, **op)
            self.cola.put(("generado", salida))
        self._en_hilo(tarea)

    def _fin_generar(self, salida):
        self._libre()
        self.generado = salida
        self.b_usar.configure(state="normal")
        self.barra.configure(value=self.barra["maximum"])
        self.v_estado.set(f"Listo: {salida}   -   Presione 3. Usar en Visualia.")
        if getattr(self, "errores", None):
            self._msg.showwarning("Algunos productos no se pudieron unir",
                "Estos productos fallaron (lo demas quedo bien). Cierre otros programas "
                "y genere de nuevo:\n\n" + "\n".join(self.errores[:20]))
        if self._msg.askyesno("Listo", "Se crearon las carpetas:\n\n" + "\n".join(motor.CARPETAS) +
                               f"\n\nen {salida}\n\n¿Usar estas fotos en Visualia ahora?"):
            self._usar_en_visualia()

    # ============================================================ paso 3
    def _usar_en_visualia(self):
        viejos = motor.anteriores(self.generado, {r["item"] for r in self.filas if r["item"]})
        if viejos:
            r = self._msg.askyesnocancel(
                "Fotos de una generacion anterior", f"En el resultado hay {len(viejos)} archivo(s) de ITEM que no son "
                "de esta revision:\n\n" + "\n".join(f for _, f in viejos[:12]) + "\n\n¿Apartarlos para no pagar por "
                "ellos? (se mueven a _trabajo\\anteriores, no se borran)")
            if r is None:
                return
            if r:
                motor.apartar(self.generado, viejos)
        por_separado = self.v_separadas.get()
        carpeta = os.path.join(self.generado, motor.CARPETAS[1 if por_separado else 2])
        if not motor.listar_fotos(carpeta):
            return self._msg.showwarning("Sin fotos", "No hay fotos de productos con ITEM para usar.")
        self.al_usar(carpeta, por_separado, self.generado)
        self._cerrar()
