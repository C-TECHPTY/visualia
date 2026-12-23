@echo off
setlocal

if not exist ".venv\Scripts\python.exe" (
    echo No se encontro el entorno virtual .venv.
    exit /b 1
)

.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

.venv\Scripts\python.exe -m PyInstaller --noconfirm --distpath "dist\1.8.0" --workpath "build\1.8.0" Visualia.spec
if errorlevel 1 exit /b 1

echo.
echo EXE generado en dist\1.8.0.
echo Usa Configurar API dentro del programa para agregar tu clave.
pause
