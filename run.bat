@echo off
REM Arranque portable de ALFA-Tesoreria.
REM Crea un venv local si no existe, instala dependencias y arranca Flask.

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ALFA-Tesoreria] Creando entorno virtual...
    python -m venv .venv
)

call ".venv\Scripts\activate.bat"

pip install -q -r requirements.txt

set FLASK_APP=app.py
set FLASK_DEBUG=1
echo.
echo [ALFA-Tesoreria] App disponible en http://127.0.0.1:5000
echo.

python app.py
