"""Autenticación con Flask-Login (login privado de la pareja).

- Modelo `User` (UserMixin) sobre la tabla `users` (sqlite3 directo).
- `init_login(app)`: configura el LoginManager y el user_loader.
- Blueprint `auth` con /login (GET/POST) y /logout. SIN registro público.
"""
from __future__ import annotations

from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import (LoginManager, UserMixin, login_user, logout_user,
                         login_required, current_user)
from werkzeug.security import check_password_hash

from src import db

bp = Blueprint("auth", __name__)
login_manager = LoginManager()


class User(UserMixin):
    """Usuario autenticable. El `id` de Flask-Login es el id de la fila."""
    def __init__(self, row):
        self.id = str(row["id"])
        self.username = row["username"]
        self.nombre = row["nombre"] if "nombre" in row.keys() else row["username"]
        self.password_hash = row["password_hash"]


def _user_por_id(uid: str) -> User | None:
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
    return User(r) if r else None


def _user_por_username(username: str) -> User | None:
    with db.connect() as conn:
        r = conn.execute(
            "SELECT * FROM users WHERE username = ?", (username.strip().lower(),)
        ).fetchone()
    return User(r) if r else None


def init_login(app) -> None:
    """Engancha Flask-Login a la app. Llamar una vez en app.py."""
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Inicia sesión para acceder a ALFA."
    login_manager.login_message_category = "info"

    @login_manager.user_loader
    def _load_user(uid):
        return _user_por_id(uid)


@bp.route("/login", methods=["GET", "POST"])
def login():
    # Si ya está logueado, no tiene sentido ver el login.
    if current_user.is_authenticated:
        return redirect(url_for("core.inicio_view"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()
        password = request.form.get("password") or ""
        user = _user_por_username(username)
        if user and check_password_hash(user.password_hash, password):
            login_user(user, remember=True)   # cookie persistente (móvil cómodo)
            # Redirección segura al destino solicitado (evita open-redirect).
            destino = request.args.get("next") or ""
            if not destino.startswith("/") or destino.startswith("//"):
                destino = url_for("core.inicio_view")
            return redirect(destino)
        flash("Usuario o contraseña incorrectos.", "error")

    return render_template("login.html")


@bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash("Has cerrado sesión.", "info")
    return redirect(url_for("auth.login"))
