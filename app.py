"""ALFA-Tesorería — entry point Flask (app factory + registro de blueprints).

Las rutas viven troceadas por dominio en routes/*.py (Blueprints). Este módulo
solo crea la app, carga la config, registra los filtros de Jinja, garantiza el
esquema de la BD y monta los blueprints.

Arrancar con `python app.py`, `./setup_mac.sh` o `run.bat`.
"""
from __future__ import annotations

from flask import Flask

from src import db

app = Flask(__name__)
# Config agnóstica del SO (rutas relativas, SECRET_KEY, etc.), con fallback por
# si se ejecutara sin config.py en el path.
try:
    app.config.from_object("config.Config")
except Exception:
    pass
app.config["JSON_AS_ASCII"] = False


@app.before_request
def _bootstrap() -> None:
    """Garantiza el esquema de la BD en el primer request (idempotente, barato)."""
    if not getattr(app, "_db_ready", False):
        db.init_db()
        app._db_ready = True


def _format_eur(value: float) -> str:
    """Formato '1.227.579,84 €' (estilo español)."""
    if value is None:
        value = 0
    s = f"{value:,.2f}"
    s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €"


def _jinja_finalize(value):
    """None → '' en cualquier {{ ... }} (inputs opcionales vacíos). No afecta a
    0, False ni '' — solo a None."""
    return "" if value is None else value


app.jinja_env.filters["eur"] = _format_eur
app.jinja_env.finalize = _jinja_finalize


# ---------------------------------------------------------------------------
# Registro de blueprints (rutas en routes/*.py)
# ---------------------------------------------------------------------------
from routes.core import bp as core_bp
from routes.cuentas import bp as cuentas_bp
from routes.forecast import bp as forecast_bp
from routes.tags import bp as tags_bp
from routes.retos import bp as retos_bp
from routes.deudas import bp as deudas_bp
from routes.traspasos import bp as traspasos_bp
from src.auth import bp as auth_bp, init_login

for _bp in (auth_bp, core_bp, cuentas_bp, forecast_bp, tags_bp, retos_bp, deudas_bp, traspasos_bp):
    app.register_blueprint(_bp)

# ---------------------------------------------------------------------------
# Autenticación (Flask-Login) — login privado de la pareja.
# ---------------------------------------------------------------------------
init_login(app)

# Endpoints accesibles SIN login (login + estáticos). Todo lo demás queda
# protegido por el guard global de abajo: imposible entrar tecleando la URL.
_PUBLIC_ENDPOINTS = {"auth.login", "static"}


@app.before_request
def _require_login() -> None:
    """Guard global: bloquea TODA la app salvo el login y los estáticos. Más
    seguro que decorar ruta por ruta (no se puede olvidar ninguna)."""
    from flask import request, redirect, url_for
    from flask_login import current_user
    if current_user.is_authenticated:
        return None
    if request.endpoint in _PUBLIC_ENDPOINTS:
        return None
    return redirect(url_for("auth.login", next=request.full_path
                            if request.method == "GET" else None))


if __name__ == "__main__":
    # Puerto 5001: en macOS el 5000 lo ocupa el Receptor AirPlay (Control Center).
    app.run(host="127.0.0.1", port=5001, debug=True)
