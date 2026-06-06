"""Deudas = pasivos en amortización (espejo invertido de Retos).

En lugar de acumular ahorro hacia un objetivo, seguimos cómo se REDUCE un pasivo
mes a mes:

  - cuota_mensual: lo que se paga cada mes.
  - amortizado_actual: cuánto se lleva pagado (empieza en 0).
  - estado: 'activa' mientras queda deuda; 'liquidada' al amortizarla del todo.

Conciliación (alimentar la deuda):
  - El matcher busca por IMPORTE EXACTO (no por texto): un gasto en la
    cuenta_corriente asociada cuyo |importe| == cuota_mensual.
  - Propone ese movimiento (sugiere el tag/subtag de la deuda).
  - Cuando el usuario APRUEBA el tag/subtag en ese gasto real, la deuda se
    alimenta: amortizado_actual += importe y se registra el pago del mes.
  - Al igualar el total → estado='liquidada' y deja de proyectarse en Forecast.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from datetime import date

from src import db   # para db.IntegrityError (unificado SQLite/Postgres)


@dataclass
class AmortCalculo:
    """Resultado del cálculo de amortización de una deuda."""
    falta: float                 # total - amortizado
    cuota_mensual: float
    meses_restantes: int         # cuotas que faltan (>= 0)
    cuotas_pagadas: int          # cuotas ya pagadas (amortizado / cuota)
    cuotas_totales: int          # total / cuota
    pct_completado: float        # 0–100
    liquidada: bool              # falta <= 0


def _add_months(d: date, n: int) -> date:
    """Suma n meses a una fecha (ajustando el día al fin de mes si hace falta)."""
    total = d.month - 1 + n
    year = d.year + total // 12
    month = total % 12 + 1
    # día seguro (28) para no desbordar febrero, etc.
    return date(year, month, min(d.day, 28))


def _calcular_fecha_fin(fecha_inicio: str | None, total: float, cuota: float) -> str | None:
    """Estima la fecha de fin = inicio + nº de cuotas necesarias."""
    if not fecha_inicio or cuota <= 0 or total <= 0:
        return None
    try:
        ini = date.fromisoformat(fecha_inicio)
    except ValueError:
        return None
    n_cuotas = math.ceil(total / cuota)
    return _add_months(ini, n_cuotas).isoformat()


def calcular_amortizacion(deuda: dict) -> AmortCalculo:
    total = float(deuda["importe_total_deuda"] or 0)
    amortizado = float(deuda.get("amortizado_actual") or 0)
    cuota = float(deuda.get("cuota_mensual") or 0)
    falta = total - amortizado
    cuotas_pagadas = int(round(amortizado / cuota)) if cuota > 0 else 0
    cuotas_totales = math.ceil(total / cuota) if cuota > 0 else 0
    meses_restantes = max(0, math.ceil(falta / cuota)) if (cuota > 0 and falta > 0) else 0
    return AmortCalculo(
        falta=falta,
        cuota_mensual=cuota,
        meses_restantes=meses_restantes,
        cuotas_pagadas=cuotas_pagadas,
        cuotas_totales=cuotas_totales,
        pct_completado=(amortizado / total * 100) if total > 0 else 0.0,
        liquidada=falta <= 0,
    )


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------
def _derivar_de_meses(payload: dict) -> dict:
    """A partir de (cuota_mensual, meses_totales, meses_pagados, fecha_inicio) calcula:
    importe_total = cuota * meses_totales
    amortizado    = cuota * meses_pagados
    fecha_inicio  = la elegida por el usuario (o hoy por defecto)
    fecha_fin     = fecha_inicio + (meses_totales − 1) meses → mes de la última cuota
    Los pagos ya hechos se cuentan vía 'meses_pagados'.
    """
    cuota = float(payload.get("cuota_mensual") or 0)
    meses_totales = int(float(payload.get("meses_totales") or 0))
    meses_pagados = int(float(payload.get("meses_pagados") or 0))
    meses_pagados = max(0, min(meses_pagados, meses_totales))
    total = round(cuota * meses_totales, 2)
    amortizado = round(cuota * meses_pagados, 2)
    # Fecha de inicio elegida por el usuario (o hoy por defecto).
    fecha_inicio = payload.get("fecha_inicio") or date.today().isoformat()
    try:
        ini = date.fromisoformat(fecha_inicio)
    except (ValueError, TypeError):
        ini = date.today()
        fecha_inicio = ini.isoformat()
    # Fin = inicio + (plazo total − 1) meses → mes de la última cuota.
    fecha_fin = (
        _add_months(ini, meses_totales - 1).isoformat()
        if meses_totales > 0 else fecha_inicio
    )
    return {
        "importe_total_deuda": total,
        "cuota_mensual": cuota,
        "amortizado_actual": amortizado,
        "fecha_inicio": fecha_inicio,
        "fecha_fin": fecha_fin,
    }


def crear_deuda(conn: sqlite3.Connection, payload: dict) -> int:
    d = _derivar_de_meses(payload)
    cur = conn.execute(
        """
        INSERT INTO deudas (
            nombre_deuda, descripcion, icono, color,
            importe_total_deuda, cuota_mensual, fecha_inicio, fecha_fin,
            amortizado_actual, estado, cuenta_corriente_id, tag_id, subtag_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'activa', ?, ?, ?)
        """,
        (
            payload["nombre_deuda"].strip(),
            (payload.get("descripcion") or "").strip() or None,
            payload.get("icono") or None,
            payload.get("color") or "#dc2626",
            d["importe_total_deuda"], d["cuota_mensual"],
            d["fecha_inicio"], d["fecha_fin"], d["amortizado_actual"],
            int(payload["cuenta_corriente_id"]) if payload.get("cuenta_corriente_id") else None,
            int(payload["tag_id"]) if payload.get("tag_id") else None,
            int(payload["subtag_id"]) if payload.get("subtag_id") else None,
        ),
    )
    conn.commit()
    deuda_id = cur.lastrowid
    _comprobar_liquidacion(conn, deuda_id)
    return deuda_id


def actualizar_deuda(conn: sqlite3.Connection, deuda_id: int, payload: dict) -> None:
    actual = obtener_deuda(conn, deuda_id)
    if not actual:
        return
    d = _derivar_de_meses(payload)
    conn.execute(
        """
        UPDATE deudas SET
            nombre_deuda = ?, descripcion = ?, icono = ?, color = ?,
            importe_total_deuda = ?, cuota_mensual = ?, fecha_inicio = ?, fecha_fin = ?,
            amortizado_actual = ?, cuenta_corriente_id = ?, tag_id = ?, subtag_id = ?
        WHERE id = ?
        """,
        (
            payload.get("nombre_deuda", actual["nombre_deuda"]).strip(),
            (payload.get("descripcion") or "").strip() or None,
            payload.get("icono") or None,
            payload.get("color") or actual["color"] or "#dc2626",
            d["importe_total_deuda"], d["cuota_mensual"],
            d["fecha_inicio"], d["fecha_fin"], d["amortizado_actual"],
            int(payload["cuenta_corriente_id"]) if payload.get("cuenta_corriente_id") else None,
            int(payload["tag_id"]) if payload.get("tag_id") else None,
            int(payload["subtag_id"]) if payload.get("subtag_id") else None,
            deuda_id,
        ),
    )
    conn.commit()
    _comprobar_liquidacion(conn, deuda_id)


def eliminar_deuda(conn: sqlite3.Connection, deuda_id: int) -> None:
    conn.execute("DELETE FROM deudas WHERE id = ?", (deuda_id,))
    conn.commit()


def listar_deudas(
    conn: sqlite3.Connection,
    estado: str | None = None,            # 'activa' | 'liquidada' | None=todas
) -> list[dict]:
    where = ["1=1"]
    params: list = []
    if estado in ("activa", "liquidada"):
        where.append("d.estado = ?")
        params.append(estado)
    rows = conn.execute(
        f"""
        SELECT d.*, c.alias AS cuenta_alias,
               tg.display_name AS tag_display, stg.display_name AS subtag_display
        FROM deudas d
        LEFT JOIN cuentas c ON c.id = d.cuenta_corriente_id
        LEFT JOIN tags tg   ON tg.id = d.tag_id
        LEFT JOIN tags stg  ON stg.id = d.subtag_id
        WHERE {' AND '.join(where)}
        ORDER BY d.estado = 'liquidada' ASC, d.created_at DESC
        """,
        params,
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["calculo"] = calcular_amortizacion(d)
        out.append(d)
    return out


def obtener_deuda(conn: sqlite3.Connection, deuda_id: int) -> dict | None:
    r = conn.execute(
        """
        SELECT d.*, c.alias AS cuenta_alias
        FROM deudas d
        LEFT JOIN cuentas c ON c.id = d.cuenta_corriente_id
        WHERE d.id = ?
        """,
        (deuda_id,),
    ).fetchone()
    if not r:
        return None
    d = dict(r)
    d["calculo"] = calcular_amortizacion(d)
    return d


# ---------------------------------------------------------------------------
# Pagos / amortización
# ---------------------------------------------------------------------------
def _comprobar_liquidacion(conn: sqlite3.Connection, deuda_id: int) -> bool:
    """Marca la deuda como 'liquidada' si el amortizado alcanza el total.
    Devuelve True si acaba de liquidarse en esta llamada."""
    r = conn.execute(
        "SELECT importe_total_deuda, amortizado_actual, estado FROM deudas WHERE id = ?",
        (deuda_id,),
    ).fetchone()
    if not r:
        return False
    if r["estado"] == "activa" and float(r["amortizado_actual"]) >= float(r["importe_total_deuda"]) > 0:
        conn.execute("UPDATE deudas SET estado = 'liquidada' WHERE id = ?", (deuda_id,))
        conn.commit()
        return True
    return False


def registrar_pago(
    conn: sqlite3.Connection,
    deuda_id: int,
    importe: float,
    transaction_id: int | None = None,
    tipo: str = "manual",
    fecha: str | None = None,
) -> dict:
    """Registra un pago/amortización. Idempotente para pagos automáticos
    (UNIQUE deuda_id+transaction_id): re-conciliar no suma dos veces.

    Devuelve {aplicado, liquidada, nombre}.
    """
    importe = abs(float(importe))
    if importe <= 0:
        return {"aplicado": False, "liquidada": False, "nombre": None}

    if transaction_id is not None:
        try:
            conn.execute(
                "INSERT INTO deuda_pagos (deuda_id, transaction_id, importe, fecha, tipo) "
                "VALUES (?, ?, ?, ?, ?)",
                (deuda_id, transaction_id, importe, fecha, tipo),
            )
        except db.IntegrityError:
            return {"aplicado": False, "liquidada": False, "nombre": None}  # ya contabilizado
    else:
        conn.execute(
            "INSERT INTO deuda_pagos (deuda_id, transaction_id, importe, fecha, tipo) "
            "VALUES (?, NULL, ?, ?, ?)",
            (deuda_id, importe, fecha or date.today().isoformat(), tipo),
        )

    conn.execute(
        "UPDATE deudas SET amortizado_actual = amortizado_actual + ? WHERE id = ?",
        (importe, deuda_id),
    )
    conn.commit()
    liquidada = _comprobar_liquidacion(conn, deuda_id)
    nombre = conn.execute(
        "SELECT nombre_deuda FROM deudas WHERE id = ?", (deuda_id,)
    ).fetchone()["nombre_deuda"]
    return {"aplicado": True, "liquidada": liquidada, "nombre": nombre}


def conciliar_pago_si_coincide(conn: sqlite3.Connection, tx_id: int) -> dict | None:
    """Tras APROBAR el tag/subtag de un movimiento, alimenta la deuda que cuadre.

    Condiciones (búsqueda por importe EXACTO, no por texto):
      - El movimiento tiene tag aprobado (tag_id no nulo).
      - Existe una deuda ACTIVA cuya cuenta_corriente_id == cuenta del movimiento,
        cuyo tag_id == tag del movimiento (y subtag si la deuda lo define), y
        cuya cuota_mensual == |importe| del movimiento.
    Si cuadra, registra el pago (idempotente) y devuelve info de la deuda.
    """
    tx = conn.execute(
        "SELECT cuenta_id, importe, tag_id, subtag_id, fecha_operacion "
        "FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()
    if not tx or tx["tag_id"] is None or tx["cuenta_id"] is None:
        return None

    importe_abs = round(abs(float(tx["importe"])), 2)
    deudas = conn.execute(
        "SELECT * FROM deudas WHERE estado = 'activa' "
        "AND cuenta_corriente_id = ? AND tag_id = ?",
        (tx["cuenta_id"], tx["tag_id"]),
    ).fetchall()
    for d in deudas:
        if d["subtag_id"] and d["subtag_id"] != tx["subtag_id"]:
            continue
        if round(abs(float(d["cuota_mensual"])), 2) != importe_abs:
            continue
        res = registrar_pago(
            conn, d["id"], importe_abs,
            transaction_id=tx_id, tipo="auto", fecha=tx["fecha_operacion"],
        )
        if res["aplicado"]:
            return {"deuda_id": d["id"], **res}
    return None


def revertir_pago_si_existe(conn: sqlite3.Connection, tx_id: int) -> dict | None:
    """Reverso del pago automático: deshace los pagos de deuda ligados a `tx_id`
    que YA NO cuadran con el movimiento (se le quitó o reasignó el tag).

    Por cada pago en `deuda_pagos` con ese transaction_id, comprueba si el
    movimiento SIGUE casando con su deuda (misma cuenta + tag/subtag + cuota ==
    |importe|). Si ya no casa: borra la fila de `deuda_pagos`, descuenta el importe
    de `amortizado_actual` y reactiva la deuda si había quedado 'liquidada'.
    Idempotente. Devuelve un resumen o None si no hubo nada que revertir.
    """
    pagos = conn.execute(
        "SELECT id, deuda_id, importe FROM deuda_pagos WHERE transaction_id = ?",
        (tx_id,),
    ).fetchall()
    if not pagos:
        return None

    tx = conn.execute(
        "SELECT cuenta_id, importe, tag_id, subtag_id FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()

    revertidos, deudas_afectadas, total = 0, set(), 0.0
    for p in pagos:
        d = conn.execute(
            "SELECT cuenta_corriente_id, tag_id, subtag_id, cuota_mensual "
            "FROM deudas WHERE id = ?", (p["deuda_id"],),
        ).fetchone()
        sigue_casando = bool(
            tx and d and tx["tag_id"] is not None
            and d["cuenta_corriente_id"] == tx["cuenta_id"]
            and d["tag_id"] == tx["tag_id"]
            and (not d["subtag_id"] or d["subtag_id"] == tx["subtag_id"])
            and round(abs(float(d["cuota_mensual"])), 2) == round(abs(float(tx["importe"])), 2)
        )
        if sigue_casando:
            continue                     # el pago sigue siendo válido → no tocar
        conn.execute("DELETE FROM deuda_pagos WHERE id = ?", (p["id"],))
        conn.execute(
            "UPDATE deudas SET amortizado_actual = MAX(0, amortizado_actual - ?) WHERE id = ?",
            (p["importe"], p["deuda_id"]),
        )
        revertidos += 1
        deudas_afectadas.add(p["deuda_id"])
        total += float(p["importe"])

    # Reactivar deudas que ya no estén totalmente amortizadas tras el reverso.
    for did in deudas_afectadas:
        d = conn.execute(
            "SELECT estado, importe_total_deuda, amortizado_actual FROM deudas WHERE id = ?",
            (did,),
        ).fetchone()
        if d and d["estado"] == "liquidada" and \
                round(d["amortizado_actual"], 2) < round(d["importe_total_deuda"], 2):
            conn.execute("UPDATE deudas SET estado = 'activa' WHERE id = ?", (did,))

    conn.commit()
    if not revertidos:
        return None
    return {"revertido": True, "n": revertidos, "importe": round(total, 2),
            "deudas": list(deudas_afectadas)}


def conciliar_pagos_cuenta(conn: sqlite3.Connection, cuenta_id: int) -> int:
    """Concilia EN BLOQUE los gastos taggeados de una cuenta con sus deudas
    (importe + tag/subtag + cuenta exactos). Idempotente (UNIQUE deuda+tx):
    re-ejecutarlo no duplica pagos. Devuelve el nº de pagos 'auto' nuevos.

    Pensado para el flujo de IMPORTACIÓN: en cuanto el auto-tagueador asigna el
    tag de la deuda a un movimiento, su pago se registra solo, sin intervención.
    """
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM transactions "
        "WHERE cuenta_id = ? AND tag_id IS NOT NULL AND importe < 0 "
        "  AND COALESCE(tiene_hijos, 0) = 0",
        (cuenta_id,),
    ).fetchall()]
    nuevos = 0
    for tx_id in ids:
        if conciliar_pago_si_coincide(conn, tx_id):
            nuevos += 1
    return nuevos


def proponer_pagos(conn: sqlite3.Connection) -> dict:
    """Matcher por IMPORTE EXACTO: para cada deuda activa busca en su cuenta
    movimientos de gasto cuyo |importe| == cuota_mensual y aún no estén
    conciliados ni aprobados, y les SUGIERE el tag/subtag de la deuda
    (tag_status='sugerido') para que el usuario los apruebe.

    Devuelve {deudas, propuestos}.
    """
    deudas = conn.execute(
        "SELECT id, cuenta_corriente_id, cuota_mensual, tag_id, subtag_id, fecha_inicio "
        "FROM deudas WHERE estado = 'activa' AND cuenta_corriente_id IS NOT NULL "
        "AND tag_id IS NOT NULL AND cuota_mensual > 0"
    ).fetchall()

    propuestos = 0
    for d in deudas:
        cuota = round(abs(float(d["cuota_mensual"])), 2)
        candidatos = conn.execute(
            """
            SELECT id, importe FROM transactions
            WHERE cuenta_id = ?
              AND importe < 0
              AND fecha_operacion >= ?
              AND (tag_status IS NULL OR tag_status = 'sugerido')
              AND id NOT IN (SELECT transaction_id FROM deuda_pagos
                             WHERE deuda_id = ? AND transaction_id IS NOT NULL)
            """,
            (d["cuenta_corriente_id"], d["fecha_inicio"], d["id"]),
        ).fetchall()
        for tx in candidatos:
            if round(abs(float(tx["importe"])), 2) != cuota:
                continue
            conn.execute(
                "UPDATE transactions SET tag_id = ?, subtag_id = ?, tag_status = 'sugerido' "
                "WHERE id = ?",
                (d["tag_id"], d["subtag_id"], tx["id"]),
            )
            propuestos += 1
    conn.commit()
    return {"deudas": len(deudas), "propuestos": propuestos}


# ---------------------------------------------------------------------------
# Inyección en el Forecast
# ---------------------------------------------------------------------------
def deudas_previsiones_mensuales(conn: sqlite3.Connection, year: int) -> dict:
    """Devuelve {(tag_id, subtag_id, month): cuota} para deudas ACTIVAS.

    Se inyecta durante los meses en que la deuda está activa (entre fecha_inicio
    y fecha_fin). Si la deuda tiene un subtag asignado, la cuota se inyecta en
    ese subtag (y el tag padre la recoge automáticamente al sumar sus subtags en
    el Forecast). Si no, se inyecta en el tag padre (subtag vacío) para que el
    usuario la asigne manualmente.
    """
    previsto_extra: dict[tuple[int, int | None, int], float] = {}
    rows = conn.execute(
        "SELECT tag_id, subtag_id, cuota_mensual, fecha_inicio, fecha_fin "
        "FROM deudas WHERE estado = 'activa' AND tag_id IS NOT NULL AND cuota_mensual > 0"
    ).fetchall()
    for r in rows:
        try:
            ini = date.fromisoformat(r["fecha_inicio"])
        except (ValueError, TypeError):
            continue
        fin = None
        if r["fecha_fin"]:
            try:
                fin = date.fromisoformat(r["fecha_fin"])
            except ValueError:
                fin = None
        cuota = float(r["cuota_mensual"])
        for m in range(1, 13):
            mes_inicio = date(year, m, 1)
            if mes_inicio < date(ini.year, ini.month, 1):
                continue
            if fin is not None and mes_inicio > date(fin.year, fin.month, 1):
                continue
            key = (r["tag_id"], r["subtag_id"], m)
            previsto_extra[key] = previsto_extra.get(key, 0) + cuota
    return previsto_extra
