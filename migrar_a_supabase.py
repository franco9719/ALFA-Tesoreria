#!/usr/bin/env python
"""Volcado ONE-SHOT de la BD local (SQLite) → Supabase (PostgreSQL).

Lee tu `data/tesoreria.db` y reproduce TODOS los datos (usuarios con sus hashes,
tags, cuentas, movimientos, gastos programados, deudas, retos, presupuestos…) en
la base de datos PostgreSQL apuntada por DATABASE_URL.

Qué hace, en orden:
  1. Crea el esquema en Postgres (mismo SCHEMA/MIGRATIONS que la app, traducido
     con db._to_pg) — SIN seeds, para no duplicar lo que ya trae el SQLite.
  2. TRUNCATE … RESTART IDENTITY CASCADE de todas las tablas destino (idempotente:
     puedes re-ejecutar el script las veces que quieras).
  3. Copia tabla por tabla en orden FK-seguro, preservando los `id` originales
     (INSERT … OVERRIDING SYSTEM VALUE). Las auto-referencias de `transactions`
     (split_de / duplicado_de) se rellenan en una segunda pasada.
  4. Reajusta las secuencias IDENTITY al MAX(id) para que los próximos INSERT de
     la app no choquen.
  5. Verifica que el nº de filas coincide en origen y destino.

USO (desde la raíz del proyecto, con el venv activado):

    export DATABASE_URL='postgresql://postgres.xxxx:CONTRASEÑA@aws-0-eu-west-1.pooler.supabase.com:5432/postgres'
    .venv/bin/python migrar_a_supabase.py                 # usa data/tesoreria.db
    .venv/bin/python migrar_a_supabase.py /ruta/otra.db   # o un archivo concreto

IMPORTANTE: usa la cadena de conexión DIRECTA de Supabase (puerto 5432, "Session"
o "Direct connection"), NO el pooler de transacciones (6543), para que las
secuencias y el TRUNCATE funcionen sin sorpresas. En la app de producción sí
conviene el pooler.
"""
from __future__ import annotations

import os
import sys
import sqlite3
from pathlib import Path

# --- Cargar .env si existe (para DATABASE_URL en local) ---------------------
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    sys.exit("❌ Falta DATABASE_URL. Expórtala (o ponla en .env) antes de ejecutar.")

SQLITE_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/tesoreria.db")
if not SQLITE_PATH.exists():
    sys.exit(f"❌ No encuentro la BD SQLite: {SQLITE_PATH}")

import psycopg                                  # driver Postgres (psycopg 3)
from src import db                              # reutilizamos SCHEMA / MIGRATIONS / _to_pg

# Orden de copia FK-seguro: cada tabla va después de aquellas a las que referencia.
ORDER = [
    "owners", "bancos", "db_meta", "users", "feedback", "asientos_ajuste",
    "tags",                       # self-ref parent_id → se ordena por parent_id NULLS primero
    "cuentas",
    "transactions",               # self-ref split_de / duplicado_de → 2ª pasada
    "budgets", "gastos_programados", "gasto_importes",
    "deudas", "deuda_pagos",
    "pocket_ocio_tags", "transfer_links", "asiento_ajuste_lineas",
    "retos", "reto_aportaciones",
]
SELF_REF = {"transactions": ["split_de", "duplicado_de"]}


def crear_esquema(pg) -> None:
    """Crea tablas y columnas en Postgres (sin seeds)."""
    with pg.cursor() as cur:
        for stmt in db._to_pg(db.SCHEMA).split(";"):
            s = stmt.strip()
            if s:
                cur.execute(s)
        for stmt in db.MIGRATIONS:
            s = db._to_pg(stmt)
            s = s.replace("ADD COLUMN ", "ADD COLUMN IF NOT EXISTS ", 1)
            cur.execute(s)
    pg.commit()


def vaciar(pg) -> None:
    """TRUNCATE de todo (idempotente). CASCADE resuelve el orden de FKs."""
    with pg.cursor() as cur:
        cur.execute("TRUNCATE " + ", ".join(ORDER) + " RESTART IDENTITY CASCADE")
    pg.commit()


def copiar_tabla(src: sqlite3.Connection, pg, tabla: str) -> int:
    rows = src.execute(f"SELECT * FROM {tabla}").fetchall()
    if not rows:
        return 0
    cols = list(rows[0].keys())
    tiene_id = "id" in cols
    selfcols = SELF_REF.get(tabla, [])

    # 'tags' tiene auto-referencia parent_id: insertar PADRES (parent_id NULL) antes.
    if tabla == "tags":
        rows = sorted(rows, key=lambda r: (r["parent_id"] is not None))

    collist = ", ".join(cols)
    placeholders = ", ".join(["%s"] * len(cols))
    overriding = "OVERRIDING SYSTEM VALUE " if tiene_id else ""
    insert = f"INSERT INTO {tabla} ({collist}) {overriding}VALUES ({placeholders})"

    with pg.cursor() as cur:
        for r in rows:
            # 1ª pasada: las columnas auto-referenciadas van a NULL.
            vals = [None if c in selfcols else r[c] for c in cols]
            cur.execute(insert, vals)
        # 2ª pasada: fijar las auto-referencias ahora que todas las filas existen.
        for sc in selfcols:
            for r in rows:
                if r[sc] is not None:
                    cur.execute(f"UPDATE {tabla} SET {sc} = %s WHERE id = %s",
                                (r[sc], r["id"]))
    pg.commit()
    return len(rows)


def reajustar_secuencias(pg) -> None:
    """Pone cada secuencia IDENTITY en MAX(id) para no colisionar en futuros INSERT."""
    with pg.cursor() as cur:
        for tabla in ORDER:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = %s AND column_name = 'id'", (tabla,))
            if not cur.fetchone():
                continue
            cur.execute(
                f"SELECT setval(pg_get_serial_sequence('{tabla}', 'id'), "
                f"GREATEST(COALESCE((SELECT MAX(id) FROM {tabla}), 1), 1), true)")
    pg.commit()


def main() -> None:
    print(f"📤 Origen  SQLite : {SQLITE_PATH}")
    print(f"📥 Destino Postgres: {DATABASE_URL.split('@')[-1]}")
    src = sqlite3.connect(SQLITE_PATH)
    src.row_factory = sqlite3.Row
    pg = psycopg.connect('postgresql://postgres.vdkvrrijcdgptiydwgyc:GoalKeeper19*!!@aws-0-eu-west-1.pooler.supabase.com:5432/postgres')

    try:
        print("• Creando esquema en Postgres…")
        crear_esquema(pg)
        print("• Vaciando tablas destino (TRUNCATE … RESTART IDENTITY)…")
        vaciar(pg)

        print("• Copiando datos:")
        total = 0
        for tabla in ORDER:
            n = copiar_tabla(src, pg, tabla)
            total += n
            print(f"    {tabla:<22} {n:>6} filas")

        print("• Reajustando secuencias IDENTITY…")
        reajustar_secuencias(pg)

        print("• Verificando recuentos origen vs destino:")
        ok = True
        with pg.cursor() as cur:
            for tabla in ORDER:
                n_src = src.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0]
                cur.execute(f"SELECT COUNT(*) FROM {tabla}")
                n_dst = cur.fetchone()[0]
                marca = "✅" if n_src == n_dst else "❌"
                if n_src != n_dst:
                    ok = False
                print(f"    {marca} {tabla:<22} sqlite={n_src:<6} postgres={n_dst}")

        print(f"\n{'🎉 Migración OK' if ok else '⚠️  Hay descuadres'} · {total} filas copiadas.")
        if not ok:
            sys.exit(1)
    finally:
        src.close()
        pg.close()


if __name__ == "__main__":
    main()
