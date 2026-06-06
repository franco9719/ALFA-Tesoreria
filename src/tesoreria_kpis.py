"""KPIs y series del Dashboard de Tesorería Avanzado (sección Cuentas).

Todo en SQL directo sobre sqlite3 (mismo estilo que el resto del proyecto):
  - saldo_consolidado     → dinero real (excluye la cuenta técnica de ajustes).
  - serie_real_previsto   → ingresos/gastos por mes (real hasta hoy, previsto luego).
  - panel_pareja          → % ingresos gastados + comparador interanual del mes.
"""
from __future__ import annotations

import sqlite3
from datetime import date

CUENTA_TECNICA_MARCA = "__ajustes_tecnicos__"

MESES_ES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun",
            "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


def _cuentas_tecnicas_ids(conn: sqlite3.Connection) -> set[int]:
    return {r["id"] for r in conn.execute(
        "SELECT id FROM cuentas WHERE notas = ?", (CUENTA_TECNICA_MARCA,)
    ).fetchall()}


def saldo_consolidado(conn: sqlite3.Connection, cuentas) -> float:
    """Suma del saldo real de las cuentas, EXCLUYENDO la cuenta técnica de
    ajustes (que no es dinero real, solo neteo contable)."""
    tecnicas = _cuentas_tecnicas_ids(conn)
    return round(sum(c.saldo for c in cuentas if c.id not in tecnicas), 2)


def serie_real_previsto(conn: sqlite3.Connection, year: int) -> list[dict]:
    """Por mes: ingresos y gastos del año. REAL hasta el mes en curso
    (`real_hasta`) y PREVISTO (presupuesto) en adelante. `es_futuro` marca los
    meses de estimación para pintarlos tramados en el gráfico."""
    from src import forecast as f
    data = f.get_resumen_anio(conn, year)
    real_hasta = data["real_hasta"] or 0
    ing, gas = data["ingresos"], data["gastos"]
    out = []
    for m in range(1, 13):
        es_fut = m > real_hasta
        ingresos = ing["budget_totales_mes"][m - 1] if es_fut else ing["totales_mes"][m - 1]
        gastos = gas["budget_totales_mes"][m - 1] if es_fut else gas["totales_mes"][m - 1]
        out.append({"mes": m, "nombre": MESES_ES[m - 1],
                    "ingresos": round(ingresos, 2), "gastos": round(gastos, 2),
                    "es_futuro": es_fut})
    return out


def panel_pareja(conn: sqlite3.Connection, year: int | None = None,
                 mes: int | None = None) -> dict:
    """KPIs de control diario para la pareja:
      - % de ingresos del mes ya gastados (barra de progreso).
      - comparador del mes de referencia vs el mismo mes del año anterior
        (variación % de ingresos y de gastos).
    Mes de referencia = `mes` si se pasa (filtro explícito); si no, el último
    mes del año con datos reales (evita comparar contra un mes en curso vacío)."""
    from src import forecast as f
    if year is None:
        year = date.today().year
    data = f.get_resumen_anio(conn, year)
    ing = data["ingresos"]["totales_mes"]
    gas = data["gastos"]["totales_mes"]

    if mes and 1 <= mes <= 12:
        ref = mes
    else:
        ref = 0
        for m in range(1, 13):
            if ing[m - 1] or gas[m - 1]:
                ref = m
        if not ref:
            ref = data["real_hasta"] or 1

    ing_ref, gas_ref = ing[ref - 1], gas[ref - 1]
    pct_gastado = (gas_ref / ing_ref * 100) if ing_ref > 0 else None

    prev = f.get_resumen_anio(conn, year - 1)
    ping = prev["ingresos"]["totales_mes"][ref - 1]
    pgas = prev["gastos"]["totales_mes"][ref - 1]
    ing_delta = ((ing_ref - ping) / ping * 100) if ping > 0 else None
    gas_delta = ((gas_ref - pgas) / pgas * 100) if pgas > 0 else None

    return {
        "ref_mes": ref,
        "ref_nombre": MESES_ES[ref - 1],
        "anterior": year - 1,
        "ingresos": round(ing_ref, 2),
        "gastos": round(gas_ref, 2),
        "pct_gastado": round(pct_gastado, 1) if pct_gastado is not None else None,
        "ing_delta": round(ing_delta, 1) if ing_delta is not None else None,
        "gas_delta": round(gas_delta, 1) if gas_delta is not None else None,
        "tiene_comparacion": (ping > 0 or pgas > 0),
    }
