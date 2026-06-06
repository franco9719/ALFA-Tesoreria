"""Configuración agnóstica del sistema operativo para ALFA-Tesorería.

Todas las rutas se calculan dinámicamente a partir de la carpeta donde vive
este archivo (la raíz del proyecto). Así funciona igual en macOS (Apple
Silicon M5), Linux o Windows, sin importar cómo se llame el usuario
('franco' en Windows o 'alba' en el Mac): la base de datos siempre se
encuentra sola.

No hay NINGUNA ruta absoluta de máquina aquí: todo cuelga de BASE_DIR.
"""
import os

# Raíz del proyecto = carpeta que contiene este config.py.
BASE_DIR = os.path.abspath(os.path.dirname(__file__))

# Datos persistentes (base de datos SQLite con tus finanzas).
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "tesoreria.db")

# Carpeta para archivos subidos / temporales (extractos, exportaciones).
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")

# Garantizamos que la carpeta de datos exista al importar la config.
os.makedirs(DATA_DIR, exist_ok=True)


class Config:
    """Config de Flask. Cargable con `app.config.from_object('config.Config')`."""
    SECRET_KEY = os.environ.get("SECRET_KEY", "alfa-tesoreria-dev-key")
    JSON_AS_ASCII = False           # permitir acentos en respuestas JSON

    BASE_DIR = BASE_DIR
    DATA_DIR = DATA_DIR
    DB_PATH = DB_PATH
    UPLOAD_DIR = UPLOAD_DIR

    # Por si algún día se migra a SQLAlchemy; hoy usamos sqlite3 directo.
    # Doble barra inicial + ruta absoluta => URI válida en Mac/Linux/Windows.
    SQLALCHEMY_DATABASE_URI = "sqlite:///" + DB_PATH.replace(os.sep, "/")
