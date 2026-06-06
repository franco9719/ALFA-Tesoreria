#!/usr/bin/env bash
# ============================================================================
# ALFA-Tesorería · Script de despliegue EN EL SERVIDOR de producción.
# Uso:  ./deploy.sh
# Hace, en este orden y de forma segura:
#   1) Copia de seguridad de la BD real (antes de tocar nada).
#   2) Baja el código nuevo de GitHub (git pull).
#   3) Instala dependencias nuevas si las hay.
#   4) Aplica las migraciones de esquema (init_db, idempotente, NO borra datos).
#   5) Reinicia Gunicorn (la web).
#   6) Conserva solo las 30 últimas copias.
# Si cualquier paso falla, se detiene (set -e) y la versión anterior sigue viva.
# ============================================================================
set -euo pipefail

cd "$(dirname "$0")"                      # situarse en la raíz del proyecto

DB="data/tesoreria.db"
BACKUP_DIR="backups"
TS="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP_DIR"

echo "==> 1/5  Copia de seguridad de la base de datos…"
if [ -f "$DB" ]; then
  # .backup de sqlite3 = copia consistente aunque haya escrituras en curso.
  sqlite3 "$DB" ".backup '$BACKUP_DIR/tesoreria-$TS.db'"
  echo "    Guardada en $BACKUP_DIR/tesoreria-$TS.db"
else
  echo "    (todavía no hay BD; se creará en el paso de migración)"
fi

echo "==> 2/5  Descargando código nuevo (git pull)…"
git pull --ff-only origin main

echo "==> 3/5  Instalando dependencias…"
./.venv/bin/pip install -q -r requirements.txt

echo "==> 4/5  Aplicando migraciones de esquema (idempotente, no borra datos)…"
./.venv/bin/python -c "from src import db; db.init_db(); print('    Esquema al día.')"

echo "==> 5/5  Reiniciando la web (Gunicorn)…"
sudo systemctl restart alfa
sleep 1
systemctl is-active --quiet alfa && echo "    ✅ alfa activo." || { echo "    ❌ alfa NO arrancó — revisa: journalctl -u alfa -n 50"; exit 1; }

# Conservar solo las 30 copias más recientes.
ls -1t "$BACKUP_DIR"/tesoreria-*.db 2>/dev/null | tail -n +31 | xargs -r rm -f

echo "==> ✅ Despliegue completado ($TS)."
