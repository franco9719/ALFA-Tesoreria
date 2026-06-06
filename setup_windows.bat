@echo off
REM ============================================================
REM  ALFA-Tesoreria - arranque automatico en Windows.
REM  Crea el entorno virtual, instala dependencias y arranca la app.
REM  Uso: doble clic en este archivo, o  setup_windows.bat  en la terminal.
REM ============================================================
cd /d "%~dp0"

echo Comprobando Python...
where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] No se encuentra Python en el PATH.
    echo Instalalo desde https://www.python.org/downloads/ (marca "Add to PATH").
    pause
    exit /b 1
)

REM Entorno virtual local (se recrea en cada maquina; no copiar entre SO).
if not exist ".venv\Scripts\python.exe" (
    echo [ALFA] Creando entorno virtual .venv ...
    python -m venv .venv
)

call ".venv\Scripts\activate.bat"

echo [ALFA] Instalando dependencias...
python -m pip install --upgrade pip
pip install -r requirements.txt

set FLASK_APP=app.py
set FLASK_DEBUG=1
echo.
echo [ALFA] App disponible en http://127.0.0.1:5000   (Ctrl+C para parar)
echo.
python app.py
