from tkinter import messagebox


class Avisos:
    """messagebox siempre delante de su propia ventana."""
    def __init__(self, ventana):
        self.ventana = ventana

    def __getattr__(self, nombre):
        return lambda *a, **k: getattr(messagebox, nombre)(*a, parent=self.ventana, **k)
