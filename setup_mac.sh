#!/usr/bin/env bash
#
# ALFA-Tesorería · arranque automático en macOS (Apple Silicon M5) y Linux.
# Crea el entorno virtual, instala dependencias y levanta la app.
#
#   chmod +x setup_mac.sh      # solo la primera vez
#   ./setup_mac.sh
#
set -e
cd "$(dirname "$0")"

echo "🔎 Comprobando Python 3..."
if ! command -v python3 >/dev/null 2>&1; then
  echo "❌ No se encuentra python3."
  echo "   Instálalo con Homebrew:  brew install python"
  exit 1
fi
echo "✅ $(python3 --version)"

# Entorno virtual local (no se comparte entre Mac y Windows: se recrea aquí).
# Comprobamos que el venv esté COMPLETO (no solo que exista la carpeta): si una
# creación previa se interrumpió y falta bin/activate, lo recreamos desde cero.
if [ ! -f ".venv/bin/activate" ]; then
  echo "📦 Creando entorno virtual .venv ..."
  rm -rf .venv
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "⬆️  Actualizando pip e instalando dependencias (wheels arm64 nativos)..."
python -m pip install --upgrade pip
pip install -r requirements.txt

export FLASK_APP=app.py
export FLASK_DEBUG=1
echo ""
echo "🚀 ALFA-Tesorería disponible en  http://127.0.0.1:5001   (Ctrl+C para parar)"
echo "   (puerto 5001 para evitar el Receptor AirPlay de macOS, que ocupa el 5000)"
echo ""
flask run --host=127.0.0.1 --port=5001
