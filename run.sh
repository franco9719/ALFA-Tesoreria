#!/bin/bash
# Arranque portable de ALFA-Tesoreria para macOS y Linux.
# Crea un venv local si no existe, instala dependencias y arranca Flask.
#
# Uso:  ./run.sh
# Si no tienes permisos de ejecución:  chmod +x run.sh && ./run.sh

set -e

# Ir al directorio donde está este script
cd "$(dirname "$0")"

# Detectar binario de python (mac y linux pueden tener uno u otro)
if command -v python3 >/dev/null 2>&1; then
    PYTHON=python3
elif command -v python >/dev/null 2>&1; then
    PYTHON=python
else
    echo "[ALFA-Tesoreria] ERROR: no se encuentra Python."
    echo "   Instálalo desde https://www.python.org/downloads/ y vuelve a intentarlo."
    echo "   En macOS: brew install python3"
    exit 1
fi

# Crear venv si no existe
if [ ! -f ".venv/bin/python" ]; then
    echo "[ALFA-Tesoreria] Creando entorno virtual..."
    $PYTHON -m venv .venv
fi

# Activar venv
# shellcheck disable=SC1091
source .venv/bin/activate

# Instalar dependencias (silencioso)
pip install -q -r requirements.txt

echo ""
echo "[ALFA-Tesoreria] App disponible en http://127.0.0.1:5000"
echo "   Pulsa Ctrl+C para detener."
echo ""

# Arrancar Flask
python app.py
