"""CRUD de cuentas + cálculos de saldo para la vista de Tesorería."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any


@dataclass
class CuentaRow:
    id: int
    alias: str
    tipo: str
    owner_code: str
    owner_display: str
    banco_code: str
    banco_display: str
    banco_color: str | None
    banco_initial: str | None
    iban_last4: str | None
    tarjeta_last4: str | None
    saldo: float
    estado: str

    @property
    def info_corta(self) -> str:
        """Texto bajo el nombre: 'Banco · ES23****1489' o 'Tarjeta · **** 4610'."""
        if self.tipo == "tarjeta_credito":
            if self.tarjeta_last4:
                return f"Tarjeta · **** {self.tarjeta_last4}"
            return "Tarjeta de crédito"
        if self.tipo == "prestamo":
            return "Préstamo"
        if self.iban_last4:
            return f"Banco · ES**·****{self.iban_last4}"
        return "Banco"

    @property
    def info_tipo(self) -> str:
        return {
            "corriente": "Banco",
            "ahorro": "Ahorro",
            "tarjeta_credito": "Tarjeta",
            "prestamo": "Préstamo",
        }.get(self.tipo, self.tipo)

    @property
    def es_ahorro(self) -> bool:
        return self.tipo == "ahorro"


def _iban_last4(iban_full: str | None) -> str | None:
    if not iban_full:
        return None
    clean = "".join(c for c in iban_full if c.isalnum())
    return clean[-4:] if len(clean) >= 4 else None


def crear_cuenta(conn: sqlite3.Connection, payload: dict[str, Any]) -> int:
    """Crea una cuenta. `payload['tipo']` determina qué campos se usan.

    Campos comunes: alias, owner_code, banco_code, tipo, saldo_inicial, notas
    IBAN/corriente/ahorro: iban_full → iban_last4 derivado
    Tarjeta: tarjeta_last4, limite, dia_cargo
    Préstamo: importe_total, cuota_mensual, fecha_apertura, fecha_cierre
    """
    tipo = payload["tipo"]

    owner = conn.execute(
        "SELECT id FROM owners WHERE code = ?", (payload["owner_code"],)
    ).fetchone()
    banco = conn.execute(
        "SELECT id FROM bancos WHERE code = ?", (payload["banco_code"],)
    ).fetchone()
    if not owner or not banco:
        raise ValueError("Owner o banco desconocido")

    iban_full = payload.get("iban_full") or None
    cur = conn.execute(
        """
        INSERT INTO cuentas (
            alias, owner_id, banco_id, tipo,
            iban_full, iban_last4,
            tarjeta_last4, limite, dia_cargo,
            importe_total, cuota_mensual, fecha_apertura, fecha_cierre,
            saldo_inicial, notas
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload["alias"].strip(),
            owner["id"],
            banco["id"],
            tipo,
            iban_full,
            _iban_last4(iban_full),
            payload.get("tarjeta_last4"),
            _to_float(payload.get("limite")),
            _to_int(payload.get("dia_cargo")),
            _to_float(payload.get("importe_total")),
            _to_float(payload.get("cuota_mensual")),
            payload.get("fecha_apertura") or None,
            payload.get("fecha_cierre") or None,
            _to_float(payload.get("saldo_inicial")) or 0,
            payload.get("notas") or None,
        ),
    )
    conn.commit()
    return cur.lastrowid


def _to_float(v: Any) -> float | None:
    if v in (None, "", "None"):
        return None
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _to_int(v: Any) -> int | None:
    if v in (None, "", "None"):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def listar_cuentas(conn: sqlite3.Connection) -> list[CuentaRow]:
    """Lista cuentas activas con su saldo real.

    Saldo real = último saldo_post conocido del banco; si no hay,
    saldo_inicial + neto de movimientos.
    """
    rows = conn.execute(
        """
        SELECT
            c.id, c.alias, c.tipo, c.iban_last4, c.tarjeta_last4,
            c.saldo_inicial, c.estado,
            o.code AS owner_code, o.display_name AS owner_display,
            b.code AS banco_code, b.display_name AS banco_display,
            b.color AS banco_color, b.initial AS banco_initial,
            (
                SELECT saldo_post
                FROM transactions t1
                WHERE t1.cuenta_id = c.id AND t1.saldo_post IS NOT NULL
                ORDER BY t1.fecha_operacion DESC, t1.id ASC
                LIMIT 1
            ) AS saldo_banco,
            (
                SELECT COALESCE(SUM(importe), 0)
                FROM transactions t2
                WHERE t2.cuenta_id = c.id
                  AND COALESCE(t2.tiene_hijos, 0) = 0   -- ignora el padre del desglose
            ) AS neto_tx
        FROM cuentas c
        JOIN owners o ON o.id = c.owner_id
        JOIN bancos b ON b.id = c.banco_id
        WHERE c.estado = 'activa'
        ORDER BY c.created_at ASC
        """
    ).fetchall()

    out = []
    for r in rows:
        if r["saldo_banco"] is not None:
            saldo = float(r["saldo_banco"])
        else:
            saldo = float(r["saldo_inicial"] or 0) + float(r["neto_tx"] or 0)
        out.append(CuentaRow(
            id=r["id"],
            alias=r["alias"],
            tipo=r["tipo"],
            owner_code=r["owner_code"],
            owner_display=r["owner_display"],
            banco_code=r["banco_code"],
            banco_display=r["banco_display"],
            banco_color=r["banco_color"],
            banco_initial=r["banco_initial"],
            iban_last4=r["iban_last4"],
            tarjeta_last4=r["tarjeta_last4"],
            saldo=saldo,
            estado=r["estado"],
        ))
    return out


def saldo_total(cuentas: list[CuentaRow]) -> float:
    return sum(c.saldo for c in cuentas)


def eliminar_cuenta(conn: sqlite3.Connection, cuenta_id: int) -> None:
    """Borra la cuenta. Las transactions caen por ON DELETE CASCADE."""
    # Limpiar el self-FK duplicado_de de esta cuenta para que el CASCADE no
    # tropiece con referencias internas entre sus propios movimientos.
    conn.execute(
        "UPDATE transactions SET duplicado_de = NULL WHERE cuenta_id = ?", (cuenta_id,)
    )
    conn.execute("DELETE FROM cuentas WHERE id = ?", (cuenta_id,))
    conn.commit()


def obtener_cuenta(conn: sqlite3.Connection, cuenta_id: int) -> dict | None:
    """Devuelve dict completo de la cuenta con joins a owner+banco."""
    r = conn.execute(
        """
        SELECT c.*, o.code AS owner_code, o.display_name AS owner_display,
               b.code AS banco_code, b.display_name AS banco_display,
               b.color AS banco_color, b.initial AS banco_initial
        FROM cuentas c
        JOIN owners o ON o.id = c.owner_id
        JOIN bancos b ON b.id = c.banco_id
        WHERE c.id = ?
        """,
        (cuenta_id,),
    ).fetchone()
    return dict(r) if r else None


def actualizar_cuenta(conn: sqlite3.Connection, cuenta_id: int, payload: dict) -> None:
    """UPDATE de campos editables. Acepta los mismos campos que crear_cuenta()."""
    cuenta = obtener_cuenta(conn, cuenta_id)
    if not cuenta:
        raise ValueError("Cuenta no encontrada")

    owner_id = cuenta["owner_id"]
    banco_id = cuenta["banco_id"]
    if payload.get("owner_code"):
        r = conn.execute("SELECT id FROM owners WHERE code = ?", (payload["owner_code"],)).fetchone()
        if r:
            owner_id = r["id"]
    if payload.get("banco_code"):
        r = conn.execute("SELECT id FROM bancos WHERE code = ?", (payload["banco_code"],)).fetchone()
        if r:
            banco_id = r["id"]

    iban_full = payload.get("iban_full") or cuenta["iban_full"]

    # Permitir cambiar el subtipo SOLO entre corriente ↔ ahorro, y solo si la
    # cuenta ya es de ese grupo (no convertimos tarjetas/préstamos por error).
    nuevo_tipo = cuenta["tipo"]
    subtipo = payload.get("subtipo")
    if (
        subtipo in ("corriente", "ahorro")
        and cuenta["tipo"] in ("corriente", "ahorro")
    ):
        nuevo_tipo = subtipo

    conn.execute(
        """
        UPDATE cuentas SET
            alias = COALESCE(?, alias),
            owner_id = ?,
            banco_id = ?,
            tipo = ?,
            iban_full = ?,
            iban_last4 = ?,
            tarjeta_last4 = COALESCE(?, tarjeta_last4),
            limite = COALESCE(?, limite),
            dia_cargo = COALESCE(?, dia_cargo),
            importe_total = COALESCE(?, importe_total),
            cuota_mensual = COALESCE(?, cuota_mensual),
            fecha_apertura = COALESCE(?, fecha_apertura),
            fecha_cierre = COALESCE(?, fecha_cierre),
            saldo_inicial = COALESCE(?, saldo_inicial),
            notas = COALESCE(?, notas)
        WHERE id = ?
        """,
        (
            payload.get("alias"),
            owner_id, banco_id,
            nuevo_tipo,
            iban_full,
            _iban_last4(iban_full),
            payload.get("tarjeta_last4"),
            _to_float(payload.get("limite")),
            _to_int(payload.get("dia_cargo")),
            _to_float(payload.get("importe_total")),
            _to_float(payload.get("cuota_mensual")),
            payload.get("fecha_apertura"),
            payload.get("fecha_cierre"),
            _to_float(payload.get("saldo_inicial")),
            payload.get("notas"),
            cuenta_id,
        ),
    )
    conn.commit()


def listar_owners(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT code, display_name FROM owners ORDER BY sort_order"
    ).fetchall()]


def listar_bancos(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT code, display_name, color, initial FROM bancos ORDER BY display_name"
    ).fetchall()]
