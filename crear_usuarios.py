#!/usr/bin/env python3
"""Crea/actualiza los usuarios de acceso de ALFA (login privado de la pareja).

Sin registro público: este script es la ÚNICA forma de dar de alta usuarios.
Las contraseñas se guardan SIEMPRE hasheadas con Werkzeug (nunca en texto plano).

Uso:
    # Interactivo (te pide la contraseña sin mostrarla en pantalla):
    .venv/bin/python crear_usuarios.py

    # O directo para un usuario:
    .venv/bin/python crear_usuarios.py alba "MiClaveSegura123"

Ejecútalo en LOCAL (tu Mac) contra la BD de pruebas, y en el SERVIDOR contra la
BD real. Si el usuario ya existe, le actualiza la contraseña (útil para cambiarla).
"""
from __future__ import annotations

import sys
from getpass import getpass

from werkzeug.security import generate_password_hash

from src import db


def crear_o_actualizar(username: str, password: str, nombre: str | None = None) -> str:
    username = username.strip().lower()
    if not username or not password:
        raise ValueError("Usuario y contraseña no pueden estar vacíos.")
    if len(password) < 6:
        raise ValueError("La contraseña debe tener al menos 6 caracteres.")
    # pbkdf2:sha256 explícito: portable en cualquier Python/OpenSSL (el default
    # 'scrypt' de Werkzeug 3 falla en builds sin soporte scrypt).
    pwd_hash = generate_password_hash(password, method="pbkdf2:sha256")
    with db.connect() as conn:
        existe = conn.execute(
            "SELECT id FROM users WHERE username = ?", (username,)
        ).fetchone()
        if existe:
            conn.execute(
                "UPDATE users SET password_hash = ?, nombre = COALESCE(?, nombre) "
                "WHERE username = ?", (pwd_hash, nombre, username))
            accion = "actualizado"
        else:
            conn.execute(
                "INSERT INTO users (username, password_hash, nombre) VALUES (?, ?, ?)",
                (username, pwd_hash, nombre or username.capitalize()))
            accion = "creado"
        conn.commit()
    return accion


def main() -> None:
    db.init_db()   # garantiza que la tabla users existe

    # Modo directo: python crear_usuarios.py <usuario> <contraseña>
    if len(sys.argv) >= 3:
        usuario, clave = sys.argv[1], sys.argv[2]
        accion = crear_o_actualizar(usuario, clave)
        print(f"✅ Usuario '{usuario.lower()}' {accion}.")
        return

    # Modo interactivo: da de alta a los dos miembros de la pareja.
    print("=== Alta de usuarios ALFA (la contraseña no se mostrará al teclearla) ===")
    for usuario in ("alba", "franco"):
        clave = getpass(f"Contraseña para '{usuario}': ")
        clave2 = getpass(f"Repite la contraseña para '{usuario}': ")
        if clave != clave2:
            print(f"❌ Las contraseñas de '{usuario}' no coinciden. Sáltalo y reejecuta.")
            continue
        try:
            accion = crear_o_actualizar(usuario, clave)
            print(f"✅ Usuario '{usuario}' {accion}.")
        except ValueError as e:
            print(f"❌ {e}")


if __name__ == "__main__":
    main()
