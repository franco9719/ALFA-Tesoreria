# 🚚 Migración a MacBook Pro M5 (Apple Silicon · macOS)

Guía rápida para dejar ALFA-Tesorería funcionando en el Mac nuevo. El código ya
es 100% portátil: todas las rutas son relativas (ver `config.py`), así que sirve
igual en macOS y en Windows.

---

## 0. Qué copiar (y qué NO)

Copia la carpeta del proyecto **completa salvo**:

| Copiar ✅ | NO copiar ❌ |
|-----------|-------------|
| `app.py`, `src/`, `templates/`, `static/` | `.venv/` (es específico de cada SO/arquitectura) |
| `config.py`, `requirements.txt`, scripts | `__pycache__/` (se regenera solo) |
| **`data/` ← ¡tu base de datos con las finanzas!** | |

> El `.venv` de Windows **no funciona** en el Mac M5: lo recrea el script.
> `data/tesoreria.db` SÍ se conserva: ahí están tus cuentas, deudas y forecast.

---

## 1. Homebrew + Python (si el Mac no los trae)

Abre la app **Terminal** y pega:

```bash
# Instalar Homebrew (gestor de paquetes de macOS)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Añadir Homebrew al PATH (Apple Silicon usa /opt/homebrew)
echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
eval "$(/opt/homebrew/bin/brew shellenv)"

# Instalar Python 3
brew install python
python3 --version    # debe mostrar 3.11 o superior
```

## 2. Colocar el proyecto

Copia/pega la carpeta (por ejemplo a tu Escritorio) y entra en ella:

```bash
cd ~/Desktop/ALFA-Tesoreria
```

## 3. Lanzar el script de configuración

```bash
chmod +x setup_mac.sh   # darle permiso de ejecución (solo la 1ª vez)
./setup_mac.sh
```

El script, por sí solo:
1. Comprueba que existe Python 3.
2. Crea el entorno virtual `.venv`.
3. Instala las dependencias (`pip` baja wheels **arm64 nativos** del M5).
4. Arranca la app.

Abre el navegador en **http://127.0.0.1:5000** 🎉

---

## Arranques posteriores

Ya no hace falta reinstalar nada; basta con volver a ejecutar:

```bash
./setup_mac.sh
```

(Si las dependencias ya están, simplemente relanza la app.)

## Si algún día vuelves a Windows

Doble clic en **`setup_windows.bat`** (o ejecútalo en la terminal). Hace lo
mismo que el script de Mac pero en formato Windows.

---

## Notas técnicas

- **Base de datos:** SQLite con el módulo estándar `sqlite3` (no usa SQLAlchemy).
  No requiere servidor de BD ni instalación extra.
- **Rutas:** definidas en `config.py` con `os.path.abspath(os.path.dirname(__file__))`,
  por lo que no dependen del nombre de usuario ni del SO.
- **Versión de Python recomendada:** 3.11–3.13 (Homebrew instala una estable).
