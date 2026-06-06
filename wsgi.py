"""Punto de entrada WSGI para producción (Gunicorn).

Gunicorn arranca con:  gunicorn --workers 3 --bind 127.0.0.1:8000 wsgi:app

Aplica las migraciones de esquema ANTES de servir la primera petición, para que
ningún worker sirva con una BD a medio migrar. `init_db()` es idempotente: crea
tablas que falten, aplica los ALTER TABLE pendientes y las migraciones de datos
marcadas en db_meta. Nunca borra datos.
"""
from __future__ import annotations

from app import app  # la instancia Flask ya registra blueprints y filtros
from src import db

# Garantizamos el esquema al importar el módulo (una vez por worker, idempotente).
db.init_db()

if __name__ == "__main__":
    app.run()
