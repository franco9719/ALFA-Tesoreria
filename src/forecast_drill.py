"""Drill-down del Forecast + Previsiones de Tesorería por cuenta.

Dos responsabilidades:

1. `detalle_celda(...)`: al pulsar una celda (sumatorio) del Forecast, devuelve
   el desglose estructurado en bloques (Cuentas / Retos / Deudas / Gastos
   programados / Forecast general), ordenado de mayor a menor importe.
     - tipo = "real"     → movimientos reales que componen la suma.
     - tipo = "previsto" → compromisos (retos, deudas, gastos fijos) o el
                            presupuesto manual que componen la previsión.

2. `previsiones_tesoreria(...)`: agrupa los cargos/ingresos programados por
   cuenta (owner + banco) y genera alertas para los que vencen en los próximos
   N días (por defecto 5). `detalle_cuenta(...)` devuelve el desglose de una
   cuenta para el mismo modal genérico del punto 1.

Todas las fechas se devuelven ya formateadas como strings ISO o dd/mm/aaaa.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta

MESES_ES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
            "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]

# Cada cuánto se paga un gasto programado (nº de meses entre pagos).
FREQ_STEP = {"mensual": 1, "bimestral": 2, "trimestral": 3, "anual": 12}


# ---------------------------------------------------------------------------
# Helpers de fecha
# ---------------------------------------------------------------------------
def _dias_mes(y: int, m: int) -> int:
    if m == 12:
        return 31
    return (date(y + (m // 12), (m % 12) + 1, 1) - date(y, m, 1)).days


def _add_month(d: date) -> date:
    if d.month == 12:
        return date(d.year + 1, 1, 1)
    return date(d.year, d.month + 1, 1)


def _ddmmyyyy(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _due_dates_in_window(
    ini: date, step: int, fin: date | None, start: date, end: date
) -> list[date]:
    """Fechas de cobro (día = ini.day) que caen en [start, end] respetando la
    frecuencia (step meses) y el rango activo [ini, fin]."""
    out: list[date] = []
    cur = date(start.year, start.month, 1)
    while cur <= end:
        offset = (cur.year - ini.year) * 12 + (cur.month - ini.month)
        if offset >= 0 and offset % step == 0:
            day = min(ini.day, _dias_mes(cur.year, cur.month))
            d = date(cur.year, cur.month, day)
            if d >= ini and (fin is None or d <= fin) and start <= d <= end:
                out.append(d)
        cur = _add_month(cur)
    return out


# ---------------------------------------------------------------------------
# 1. Drill-down de una celda del Forecast
# ---------------------------------------------------------------------------
def _claves_celda(conn: sqlite3.Connection, tag_id: int, subtag_id: int | None):
    """Devuelve la lista de claves (tag_lk, subtag_lk) a inspeccionar para el
    PREVISTO de una celda, replicando el rollup del Forecast:
      - subtag concreto → [(tag_id, subtag_id)]
      - padre CON subtags (no transferencia) → una clave por subtag
      - padre SIN subtags → [(tag_id, None)]
    """
    if subtag_id:
        return [(tag_id, subtag_id)]
    subs = conn.execute(
        "SELECT id, es_transferencia FROM tags WHERE parent_id = ?", (tag_id,)
    ).fetchall()
    no_transfer = [s["id"] for s in subs if not s["es_transferencia"]]
    if no_transfer:
        return [(tag_id, sk) for sk in no_transfer]
    return [(tag_id, None)]


def _movimientos_reales(
    conn: sqlite3.Connection, year: int, month: int,
    tag_id: int, subtag_id: int | None, bloque: str,
) -> list[dict]:
    """Movimientos reales que componen la suma real de la celda.

    GASTO: incluye TODOS los movimientos del tag (negativos Y positivos), con su
    signo real, para que el total coincida con el NETO de la celda (gasto −
    reembolsos) y se vean los abonos/Bizums que la reducen. INGRESO: solo positivos."""
    if subtag_id:
        cond, param = "t.subtag_id = ?", subtag_id
    else:
        cond, param = "t.tag_id = ?", tag_id
    signo_clause = "AND t.importe > 0" if bloque == "ingreso" else ""
    rows = conn.execute(
        f"""
        SELECT t.id AS tx_id, t.tag_id, t.subtag_id,
               t.fecha_operacion AS fecha, t.fecha_valor, t.concepto, t.importe,
               c.alias AS cuenta, b.display_name AS banco, o.display_name AS owner
        FROM transactions t
        JOIN cuentas c ON c.id = t.cuenta_id
        JOIN bancos b ON b.id = c.banco_id
        JOIN owners o ON o.id = c.owner_id
        WHERE substr(t.fecha_operacion, 1, 4) = ?
          AND CAST(substr(t.fecha_operacion, 6, 2) AS INTEGER) = ?
          AND {cond} {signo_clause}
          AND COALESCE(t.tiene_hijos, 0) = 0
        ORDER BY ABS(t.importe) DESC
        """,
        (f"{year:04d}", month, param),
    ).fetchall()
    return [
        {
            "id": r["tx_id"],
            "tag_id": r["tag_id"],
            "subtag_id": r["subtag_id"],
            "editable": True,
            "nombre": (r["concepto"] or "(sin concepto)").strip(),
            "detalle": f'{r["owner"]} · {r["banco"]}',
            "cuenta": r["cuenta"],
            "fecha": r["fecha"],
            # Ingreso → magnitud; Gasto → signo real (para ver reembolsos +).
            "importe": (round(abs(float(r["importe"])), 2) if bloque == "ingreso"
                        else round(float(r["importe"]), 2)),
        }
        for r in rows
    ]


def _movimientos_reales_por_subtag(
    conn: sqlite3.Connection, year: int, month: int, tag_id: int, bloque: str,
) -> list[dict]:
    """Movimientos reales de un tag PADRE, agrupados por subtag. Cada bloque
    muestra el subtotal de la subcategoría y su listado de movimientos. En GASTO
    se incluyen TODOS los movimientos (con signo real) para reflejar el neto."""
    signo_clause = "AND t.importe > 0" if bloque == "ingreso" else ""
    rows = conn.execute(
        f"""
        SELECT t.id AS tx_id, t.tag_id, t.fecha_operacion AS fecha, t.concepto,
               t.importe, t.subtag_id,
               s.display_name AS subtag_nombre, s.color AS subtag_color,
               c.alias AS cuenta, b.display_name AS banco, o.display_name AS owner
        FROM transactions t
        JOIN cuentas c ON c.id = t.cuenta_id
        JOIN bancos b ON b.id = c.banco_id
        JOIN owners o ON o.id = c.owner_id
        LEFT JOIN tags s ON s.id = t.subtag_id
        WHERE substr(t.fecha_operacion, 1, 4) = ?
          AND CAST(substr(t.fecha_operacion, 6, 2) AS INTEGER) = ?
          AND t.tag_id = ? {signo_clause}
          AND COALESCE(t.tiene_hijos, 0) = 0
        ORDER BY ABS(t.importe) DESC
        """,
        (f"{year:04d}", month, tag_id),
    ).fetchall()

    grupos: dict[int, dict] = {}
    for r in rows:
        key = r["subtag_id"] or 0
        g = grupos.setdefault(key, {
            "nombre": r["subtag_nombre"] or "Sin subcategoría",
            "color": r["subtag_color"],
            "items": [],
        })
        g["items"].append({
            "id": r["tx_id"],
            "tag_id": r["tag_id"],
            "subtag_id": r["subtag_id"],
            "editable": True,
            "nombre": (r["concepto"] or "(sin concepto)").strip(),
            "detalle": f'{r["owner"]} · {r["banco"]}',
            "cuenta": r["cuenta"],
            "fecha": r["fecha"],
            "importe": (round(abs(float(r["importe"])), 2) if bloque == "ingreso"
                        else round(float(r["importe"]), 2)),
        })

    bloques = [
        _bloque(f"sub-{key}", g["nombre"], "↳", g["items"], color=g["color"])
        for key, g in grupos.items()
    ]
    bloques.sort(key=lambda b: -b["total"])
    return bloques


def _estado_pago_gp(conn: sqlite3.Connection, gp, year: int, month: int):
    """¿Está pagado este gasto programado en (year, month)? Reutiliza el motor de
    conciliación de la Tesorería. Devuelve (estado, fecha_real_txt, importe_real)."""
    from src import gastos_programados as gp_mod
    cuenta = gp["cuenta_corriente_id"]
    imp = round(gp_mod.importe_mes(conn, gp, year, month), 2)
    if not cuenta or imp <= 0:
        return ("pendiente", None, None)
    dd = min(gp_mod.dia_cobro(gp), _dias_mes(year, month))
    due = date(year, month, dd)
    cargo = {
        "origen": "gasto_programado", "nombre": gp["nombre"], "importe": imp,
        "es_ingreso": bool(gp["es_ingreso"]), "tag_id": gp["tag_id"],
        "subtag_id": gp["subtag_id"], "fecha": due.isoformat(),
        "margen_tolerancia": float(gp["margen_tolerancia"] or 0),
        "dia_inicio_ventana": gp["dia_inicio_ventana"],
        "dia_fin_ventana": gp["dia_fin_ventana"],
    }
    _conciliar_cargos(conn, cuenta, [cargo])
    return (cargo.get("estado", "pendiente"),
            cargo.get("fecha_real_txt"), cargo.get("importe_real"))


def _fuentes_previsto(
    conn: sqlite3.Connection, year: int, month: int,
    claves: list[tuple[int, int | None]], bloque: str,
) -> dict:
    """Para cada clave (tag_lk, subtag_lk) reúne los compromisos previstos.
    Devuelve listas separadas por origen + el presupuesto manual sobrante."""
    retos: list[dict] = []
    deudas: list[dict] = []
    gps: list[dict] = []
    general: list[dict] = []

    from src.retos import calcular_cuota

    for tag_lk, subtag_lk in claves:
        recurrente = 0.0  # suma de fuentes recurrentes para esta celda

        # ---- Retos (solo aplican a gasto: cuota de amortización) ----
        if bloque == "gasto":
            sub_cond = "subtag_id = ?" if subtag_lk else "subtag_id IS NULL"
            params = [tag_lk] + ([subtag_lk] if subtag_lk else [])
            for r in conn.execute(
                f"SELECT * FROM retos WHERE estado='activo' AND tag_id = ? "
                f"AND {sub_cond}", params
            ).fetchall():
                if not r["fecha_objetivo"]:
                    continue
                try:
                    ini = date.fromisoformat(r["fecha_inicio"])
                    fin = date.fromisoformat(r["fecha_objetivo"])
                except (ValueError, TypeError):
                    continue
                mes_ini = date(year, month, 1)
                if not (ini <= mes_ini <= fin):
                    continue
                cuota = round(calcular_cuota(dict(r)).cuota_total, 2)
                if cuota <= 0:
                    continue
                recurrente += cuota
                retos.append({
                    "nombre": r["nombre"],
                    "detalle": f"Cuota de ahorro · objetivo {r['fecha_objetivo']}",
                    "importe": cuota,
                    "fecha": f"{year:04d}-{month:02d}",
                })

            # ---- Deudas (cuota mensual de amortización) ----
            for d in conn.execute(
                f"SELECT * FROM deudas WHERE estado='activa' AND tag_id = ? "
                f"AND {sub_cond} AND cuota_mensual > 0", params
            ).fetchall():
                try:
                    ini = date.fromisoformat(d["fecha_inicio"])
                except (ValueError, TypeError):
                    continue
                fin = None
                if d["fecha_fin"]:
                    try:
                        fin = date.fromisoformat(d["fecha_fin"])
                    except ValueError:
                        fin = None
                mes_ini = date(year, month, 1)
                if mes_ini < date(ini.year, ini.month, 1):
                    continue
                if fin is not None and mes_ini > date(fin.year, fin.month, 1):
                    continue
                cuota = round(float(d["cuota_mensual"]), 2)
                recurrente += cuota
                deudas.append({
                    "nombre": d["nombre_deuda"],
                    "detalle": f"Cuota mensual · hasta {d['fecha_fin'] or '—'}",
                    "importe": cuota,
                    "fecha": f"{year:04d}-{month:02d}",
                })

        # ---- Gastos programados (gasto o ingreso recurrente) ----
        from src import gastos_programados as gp_mod
        es_ing = 1 if bloque == "ingreso" else 0
        sub_cond = "subtag_id = ?" if subtag_lk else "subtag_id IS NULL"
        params = [tag_lk] + ([subtag_lk] if subtag_lk else [])
        for gp in conn.execute(
            f"SELECT * FROM gastos_programados WHERE activo=1 AND tag_id = ? "
            f"AND {sub_cond} AND es_ingreso = ?", params + [es_ing]
        ).fetchall():
            imp = round(gp_mod.importe_mes(conn, gp, year, month), 2)
            if imp <= 0:
                continue
            recurrente += imp
            # Estado pagado/pendiente: conciliamos este GP contra los movimientos
            # reales de su cuenta en ese mes (mismo motor que la Tesorería).
            estado, fecha_real, importe_real = _estado_pago_gp(conn, gp, year, month)
            marca = "✅" if estado == "pagado" else "⏳"
            det = "Gasto fijo programado" + (f" · {gp['descripcion']}" if gp["descripcion"] else "")
            if estado == "pagado":
                det += f" · ✅ pagado {fecha_real} ({importe_real:.2f} €)"
            else:
                det += " · ⏳ pendiente"
            gps.append({
                "nombre": f"{marca} {gp['nombre']}",
                "detalle": det,
                "importe": imp,
                "fecha": f"{year:04d}-{month:02d}",
                "estado": estado,
            })

        # ---- Forecast general (presupuesto manual) ----
        # Solo cuenta si NO hay fuentes recurrentes (estas sobrescriben el
        # presupuesto manual en el Forecast, igual que en _build_row).
        if recurrente <= 0:
            target_id = subtag_lk if subtag_lk else tag_lk
            row = conn.execute(
                "SELECT amount FROM budgets WHERE tag_id = ? AND year = ? AND month = ?",
                (target_id, year, month),
            ).fetchone()
            if row and float(row["amount"]) > 0:
                nombre_tag = conn.execute(
                    "SELECT display_name FROM tags WHERE id = ?", (target_id,)
                ).fetchone()
                general.append({
                    "nombre": nombre_tag["display_name"] if nombre_tag else "Presupuesto",
                    "detalle": "Presupuesto manual del mes",
                    "importe": round(float(row["amount"]), 2),
                    "fecha": f"{year:04d}-{month:02d}",
                })

    return {"retos": retos, "deudas": deudas, "gastos_programados": gps, "general": general}


def detalle_celda(
    conn: sqlite3.Connection, year: int, month: int,
    tag_id: int, subtag_id: int | None, tipo: str, bloque: str,
) -> dict:
    """Payload del modal de drill-down para una celda (mes, tag/subtag)."""
    target_id = subtag_id if subtag_id else tag_id
    tag_row = conn.execute(
        "SELECT display_name FROM tags WHERE id = ?", (target_id,)
    ).fetchone()
    nombre = tag_row["display_name"] if tag_row else "Tag"
    mes_nombre = MESES_ES[month - 1] if 1 <= month <= 12 else ""

    bloques: list[dict] = []
    if tipo == "real":
        tiene_subtags = (not subtag_id) and conn.execute(
            "SELECT 1 FROM tags WHERE parent_id = ? LIMIT 1", (tag_id,)
        ).fetchone() is not None
        if tiene_subtags:
            # Tag general: segregamos por subtag para ver cuánto pesa cada uno.
            bloques = _movimientos_reales_por_subtag(conn, year, month, tag_id, bloque)
            subtitulo = "Movimientos reales agrupados por subcategoría"
        else:
            items = _movimientos_reales(conn, year, month, tag_id, subtag_id, bloque)
            bloques.append(_bloque("cuentas", "Movimientos por cuenta", "🏦", items))
            subtitulo = "Movimientos reales que componen la suma"
    else:
        claves = _claves_celda(conn, tag_id, subtag_id)
        fuentes = _fuentes_previsto(conn, year, month, claves, bloque)
        bloques.append(_bloque("retos", "Retos de ahorro", "🎯", fuentes["retos"]))
        bloques.append(_bloque("deudas", "Deudas / amortizaciones", "🏦", fuentes["deudas"]))
        bloques.append(_bloque("gastos_programados", "Gastos fijos programados", "🔁", fuentes["gastos_programados"]))
        bloques.append(_bloque("general", "Forecast general", "📊", fuentes["general"]))
        subtitulo = "Compromisos que componen la previsión"

    bloques = [b for b in bloques if b["items"]]
    # En GASTO real los items van en signo natural del banco (gastos −, reembolsos +).
    # La CELDA usa convención de gasto (positivo = dinero que sale = gasto − reembolsos),
    # así que el total del modal = −(suma natural) para que cuadre con la matriz.
    if tipo == "real" and bloque == "gasto":
        for b in bloques:
            b["total"] = round(-b["total"], 2)
    total = round(sum(b["total"] for b in bloques), 2)
    return {
        "titulo": f"{nombre} · {mes_nombre} {year}",
        "subtitulo": subtitulo,
        "tipo": tipo,
        "bloque_financiero": bloque,
        "total": total,
        "bloques": bloques,
    }


def _bloque(clave: str, titulo: str, icono: str, items: list[dict],
            color: str | None = None, ordenar: bool = True) -> dict:
    """Empaqueta un bloque. Por defecto ordena de mayor a menor importe; con
    `ordenar=False` respeta el orden recibido (p. ej. el orden unificado
    pendientes→pagados del modal de cuenta)."""
    items_ord = sorted(items, key=lambda x: -x["importe"]) if ordenar else list(items)
    return {
        "clave": clave,
        "titulo": titulo,
        "icono": icono,
        "color": color,
        "items": items_ord,
        "total": round(sum(i["importe"] for i in items_ord), 2),
        "n": len(items_ord),
    }


# ---------------------------------------------------------------------------
# 2. Previsiones de Tesorería por cuenta + alertas a 5 días
# ---------------------------------------------------------------------------
def _cargos_programados_cuenta(
    conn: sqlite3.Connection, cuenta_id: int, desde: date, hasta: date
) -> list[dict]:
    """Cargos previstos de una cuenta. Las DEUDAS se recogen de TODO el mes en
    curso (para verlas pagadas/pendientes aunque su día de cobro no caiga en la
    ventana); los GASTOS PROGRAMADOS, dentro de la ventana [desde, hasta]."""
    items: list[dict] = []
    mes_ini = date(desde.year, desde.month, 1)
    mes_fin = date(desde.year, desde.month, _dias_mes(desde.year, desde.month))

    # Deudas (cuota mensual, cobro día = fecha_inicio.day) — ventana = mes en curso.
    for d in conn.execute(
        "SELECT * FROM deudas WHERE estado='activa' AND cuenta_corriente_id = ? "
        "AND cuota_mensual > 0", (cuenta_id,)
    ).fetchall():
        try:
            ini = date.fromisoformat(d["fecha_inicio"])
        except (ValueError, TypeError):
            continue
        fin = None
        if d["fecha_fin"]:
            try:
                fin = date.fromisoformat(d["fecha_fin"])
            except ValueError:
                fin = None
        for due in _due_dates_in_window(ini, 1, fin, mes_ini, mes_fin):
            items.append({
                "origen": "deuda",
                "nombre": d["nombre_deuda"],
                "detalle": "Cuota de deuda",
                "importe": round(float(d["cuota_mensual"]), 2),
                "es_ingreso": False,
                "tag_id": d["tag_id"],
                "subtag_id": d["subtag_id"],
                "fecha": due.isoformat(),
                "fecha_txt": _ddmmyyyy(due),
                "dias": (due - desde).days,
            })

    # Gastos programados del MES EN CURSO (no solo la ventana de N días): así se
    # ven pagados/pendientes aunque su día de cobro ya haya pasado (p. ej. gastos
    # domiciliados el día 1 cuando hoy es día 2).
    from src import gastos_programados as gp_mod
    for gp in conn.execute(
        "SELECT * FROM gastos_programados WHERE activo=1 AND cuenta_corriente_id = ?",
        (cuenta_id,),
    ).fetchall():
        dd = gp_mod.dia_cobro(gp)
        amt = gp_mod.importe_mes(conn, gp, mes_ini.year, mes_ini.month)
        if amt and amt > 0:
            day = min(dd, _dias_mes(mes_ini.year, mes_ini.month))
            due = date(mes_ini.year, mes_ini.month, day)
            if mes_ini <= due <= mes_fin:
                items.append({
                        "origen": "gasto_programado",
                        "nombre": gp["nombre"],
                        "detalle": "Gasto fijo programado",
                        "importe": round(amt, 2),
                        "es_ingreso": bool(gp["es_ingreso"]),
                        "tag_id": gp["tag_id"],
                        "subtag_id": gp["subtag_id"],
                    "fecha": due.isoformat(),
                    "fecha_txt": _ddmmyyyy(due),
                    "dias": (due - desde).days,
                    # Para la conciliación: margen de tolerancia (%) y ventana flexible.
                    "margen_tolerancia": float(gp["margen_tolerancia"] or 0),
                    "dia_inicio_ventana": gp["dia_inicio_ventana"],
                    "dia_fin_ventana": gp["dia_fin_ventana"],
                })

    items.sort(key=lambda x: (x["fecha"], -x["importe"]))
    return items


def _cargos_futuros_cuenta(
    conn: sqlite3.Connection, cuenta_id: int, hoy: date, meses: int = 3
) -> list[dict]:
    """Gastos/deudas programados de los PRÓXIMOS `meses` (a partir del mes que
    viene). Solo para VISIBILIDAD en el panel — NO entran en el saldo proyectado
    ni en el running balance del mes en curso. Todos están 'pendientes' (futuros).
    """
    from src import gastos_programados as gp_mod
    items: list[dict] = []

    deudas = conn.execute(
        "SELECT * FROM deudas WHERE estado='activa' AND cuenta_corriente_id = ? "
        "AND cuota_mensual > 0", (cuenta_id,)
    ).fetchall()
    gps = conn.execute(
        "SELECT * FROM gastos_programados WHERE activo=1 AND cuenta_corriente_id = ?",
        (cuenta_id,),
    ).fetchall()

    base = date(hoy.year, hoy.month, 1)
    for k in range(1, meses + 1):
        idx = (base.month - 1) + k
        y = base.year + idx // 12
        mth = idx % 12 + 1
        mes_ini = date(y, mth, 1)
        mes_fin = date(y, mth, _dias_mes(y, mth))
        mes_nombre = f"{MESES_ES[mth - 1]} {y}"

        for d in deudas:
            try:
                ini = date.fromisoformat(d["fecha_inicio"])
            except (ValueError, TypeError):
                continue
            fin = None
            if d["fecha_fin"]:
                try:
                    fin = date.fromisoformat(d["fecha_fin"])
                except ValueError:
                    fin = None
            for due in _due_dates_in_window(ini, 1, fin, mes_ini, mes_fin):
                items.append({
                    "origen": "deuda", "nombre": d["nombre_deuda"],
                    "importe": round(float(d["cuota_mensual"]), 2),
                    "es_ingreso": False, "fecha": due.isoformat(),
                    "fecha_txt": _ddmmyyyy(due), "mes_nombre": mes_nombre,
                })

        for gp in gps:
            amt = gp_mod.importe_mes(conn, gp, y, mth)
            if amt and amt > 0:
                day = min(gp_mod.dia_cobro(gp), _dias_mes(y, mth))
                due = date(y, mth, day)
                items.append({
                    "origen": "gasto_programado", "nombre": gp["nombre"],
                    "importe": round(amt, 2), "es_ingreso": bool(gp["es_ingreso"]),
                    "fecha": due.isoformat(), "fecha_txt": _ddmmyyyy(due),
                    "mes_nombre": mes_nombre,
                })

    items.sort(key=lambda x: (x["fecha"], -x["importe"]))
    return items


def _palabras(texto: str) -> set[str]:
    """Palabras significativas (≥3 letras) de un texto, en minúsculas."""
    return {w for w in re.findall(r"\w+", (texto or "").lower()) if len(w) >= 3}


def _conciliar_cargos(conn: sqlite3.Connection, cuenta_id: int, cargos: list[dict]) -> None:
    """Marca cada cargo previsto como 'pagado'/'pendiente' cruzándolo con los
    movimientos reales de la cuenta mediante un TRIPLE CHECK ESTRICTO (los tres
    a la vez, no basta con uno):

      C1 · Importe   → |M.importe| ≈ C.importe (tolerancia pequeña de céntimos).
      C2 · Categoría → M.tag_id == C.tag_id, y SI el cargo tiene subtag, además
                       M.subtag_id == C.subtag_id. (Evita que "Suministros" robe
                       el pago de una deuda de "Hogar/Objetos casa" por importe.)
      C3 · Ventana   → la fecha real cae cerca del vencimiento previsto:
                         · GASTOS: due ± 5 días.
                         · DEUDAS: [due−35d, due+5d] (la cuota de fin de mes puede
                           cobrarse a finales del mes anterior).

    Procesa primero las DEUDAS y luego los GASTOS, con un registro de
    movimientos ya 'reclamados' (`consumidos`) para no usar el mismo movimiento
    real para dos cargos. Desempate (varios candidatos válidos): similitud de
    texto concepto↔descripción, luego cercanía de importe y de fecha.
    """
    if not cargos:
        return
    lo = min(date.fromisoformat(c["fecha"]) for c in cargos) - timedelta(days=40)
    hi = max(date.fromisoformat(c["fecha"]) for c in cargos) + timedelta(days=6)
    # Candidatos = TODOS los movimientos reales de la cuenta: normales, padres
    # desglosados Y sus hijos. Así un concepto programado puede casar tanto con el
    # tag GLOBAL de un padre (p. ej. "Adeudo tarjeta" → Fuga Credito → concepto
    # "Credito") como con el tag ESPECÍFICO de un hijo (p. ej. "Canyon" →
    # Deporte/Bicicleta → concepto "Bicicleta Canyon"). El triple-check (importe +
    # tag/subtag exactos + ventana) + `consumidos` evita que un mismo movimiento
    # se use dos veces o que se cruce con el concepto equivocado.
    reales = [dict(r) for r in conn.execute(
        """SELECT id, fecha_operacion, concepto, importe, tag_id, subtag_id,
                  COALESCE(tiene_hijos, 0) AS tiene_hijos, split_de
           FROM transactions
           WHERE cuenta_id = ? AND fecha_operacion BETWEEN ? AND ?
             AND estado_importacion != 'ajuste_apertura'""",
        (cuenta_id, lo.isoformat(), hi.isoformat()),
    ).fetchall()]

    consumidos: set[int] = set()
    # Deudas primero (0), luego gastos (1); a igualdad por fecha y mayor importe.
    orden = sorted(cargos, key=lambda x: (0 if x.get("origen") == "deuda" else 1,
                                          x["fecha"], -x["importe"]))
    for cargo in orden:
        due = date.fromisoformat(cargo["fecha"])
        if cargo.get("origen") == "deuda":
            w_lo, w_hi = due - timedelta(days=35), due + timedelta(days=5)
        elif cargo.get("dia_inicio_ventana") and cargo.get("dia_fin_ventana"):
            # Ventana de cobro flexible. Dos casos según los días configurados:
            #   · di <= df  → ventana DENTRO del mes vigente [día di, día df].
            #                 (BUGFIX: antes se anclaba SIEMPRE al mes anterior, lo
            #                  que rechazaba cobros del propio mes —p. ej. esperado
            #                  día 3, cobrado día 4, con ventana [1,10].)
            #   · di >  df  → ventana CROSS-MONTH: empieza el día di del mes ANTERIOR
            #                 y termina el día df del mes vigente (cuota fin de mes
            #                 que se cobra a finales del mes previo).
            di, df = int(cargo["dia_inicio_ventana"]), int(cargo["dia_fin_ventana"])
            if di <= df:
                w_lo = date(due.year, due.month, min(di, _dias_mes(due.year, due.month)))
                w_hi = date(due.year, due.month, min(df, _dias_mes(due.year, due.month)))
            else:
                mes_prev = due.replace(day=1) - timedelta(days=1)
                w_lo = date(mes_prev.year, mes_prev.month,
                            min(di, _dias_mes(mes_prev.year, mes_prev.month)))
                w_hi = date(due.year, due.month, min(df, _dias_mes(due.year, due.month)))
            # Asegura cubrir también el día de cobro nominal ± unos días por si cae fuera.
            w_lo = min(w_lo, due - timedelta(days=5))
            w_hi = max(w_hi, due + timedelta(days=5))
        else:
            w_lo, w_hi = due - timedelta(days=5), due + timedelta(days=5)
        quiere_pos = bool(cargo["es_ingreso"])
        # Tolerancia de importe: usa el MARGEN del concepto (%) si está definido
        # (p. ej. Wifi 35% → el recibo varía); si no, una tolerancia mínima.
        margen_pct = float(cargo.get("margen_tolerancia") or 0)
        if margen_pct > 0:
            tol = max(cargo["importe"] * margen_pct / 100.0, 1.0)
        else:
            tol = max(cargo["importe"] * 0.02, 1.0)   # mínima (2 % o 1 €)

        # C2 exige que el cargo esté CATEGORIZADO; si no, no se puede conciliar.
        if not cargo.get("tag_id"):
            cargo["estado"] = "pendiente"
            continue
        palabras_cargo = _palabras(cargo["nombre"])

        candidatos = []
        for r in reales:
            if r["id"] in consumidos:
                continue
            imp = float(r["importe"])
            if quiere_pos and imp <= 0:
                continue
            if not quiere_pos and imp >= 0:
                continue
            f = date.fromisoformat(r["fecha_operacion"])
            # --- TRIPLE CHECK (las tres condiciones a la vez) ---
            c1_importe = abs(abs(imp) - cargo["importe"]) <= tol
            c2_tag = r["tag_id"] == cargo["tag_id"]
            c2_sub = (not cargo.get("subtag_id")) or (r["subtag_id"] == cargo["subtag_id"])
            c3_ventana = w_lo <= f <= w_hi
            if c1_importe and c2_tag and c2_sub and c3_ventana:
                # Desempate: más palabras en común (texto), luego importe, luego fecha.
                sim = len(palabras_cargo & _palabras(r["concepto"]))
                candidatos.append((-sim, abs(abs(imp) - cargo["importe"]),
                                   abs((f - due).days), r))
        if candidatos:
            candidatos.sort(key=lambda t: (t[0], t[1], t[2]))
            best = candidatos[0][3]
            consumidos.add(best["id"])
            cargo["estado"] = "pagado"
            cargo["fecha_real"] = best["fecha_operacion"]
            cargo["fecha_real_txt"] = _ddmmyyyy(date.fromisoformat(best["fecha_operacion"]))
            cargo["importe_real"] = round(abs(float(best["importe"])), 2)
        else:
            cargo["estado"] = "pendiente"


def _ordenar_cargos(items: list[dict]) -> list[dict]:
    """Orden unificado de cargos previstos (tarjeta y modal):

      Nivel 1 (estado): PENDIENTES (⏳) arriba, PAGADOS (✅) abajo.
      Nivel 2 (fecha):
        · Pendientes → cronológico ascendente (vencimiento más cercano primero).
        · Pagados   → fecha de pago descendente (el último cobrado, justo debajo
                      de los pendientes).
    """
    pendientes = sorted(
        (x for x in items if x.get("estado") != "pagado"),
        key=lambda x: (x["fecha"], -x.get("importe", 0)),
    )
    pagados = sorted(
        (x for x in items if x.get("estado") == "pagado"),
        key=lambda x: (x.get("fecha_real") or x["fecha"]),
        reverse=True,
    )
    return list(pendientes) + list(pagados)


def previsiones_tesoreria(conn: sqlite3.Connection, dias: int = 5) -> dict:
    """Panel de Previsiones de Tesorería por cuenta.

    Agrupa por owner (Alba / Franco / Conjunto) → cuentas. Cada cuenta muestra
    el total de cargos/ingresos previstos en la ventana de `dias` días y una
    alerta si tiene algún movimiento pendiente en ese plazo.
    """
    from src import cuentas as cuentas_mod
    hoy = date.today()
    hasta = date.fromordinal(hoy.toordinal() + dias)

    # Excluimos la cuenta técnica de ajustes (no es dinero real).
    tecnicas = {r["id"] for r in conn.execute(
        "SELECT id FROM cuentas WHERE notas = '__ajustes_tecnicos__'").fetchall()}
    cuentas = [c for c in cuentas_mod.listar_cuentas(conn)
               if c.tipo in ("corriente", "ahorro") and c.id not in tecnicas]

    grupos: dict[str, dict] = {}
    total_alertas = 0
    for c in cuentas:
        cargos = _cargos_programados_cuenta(conn, c.id, hoy, hasta)
        # Conciliación en tiempo real: marca cada cargo como pagado/pendiente.
        _conciliar_cargos(conn, c.id, cargos)
        # Cargos programados de los PRÓXIMOS meses (solo visibilidad, no afectan
        # al saldo proyectado ni al running balance del mes en curso).
        futuros = _cargos_futuros_cuenta(conn, c.id, hoy, meses=3)

        gastos = [x for x in cargos if not x["es_ingreso"]]
        ingresos = [x for x in cargos if x["es_ingreso"]]
        g_pagados = [x for x in gastos if x["estado"] == "pagado"]
        g_pend = [x for x in gastos if x["estado"] == "pendiente"]
        i_pend = [x for x in ingresos if x["estado"] == "pendiente"]

        # Importe pagado = el REAL cobrado; pendiente = el proyectado.
        total_pagado = round(sum(x["importe_real"] for x in g_pagados), 2)
        total_pendiente = round(sum(x["importe"] for x in g_pend), 2)
        ingreso_pendiente = round(sum(x["importe"] for x in i_pend), 2)

        # CORRECCIÓN DEL DESCUADRE: el saldo actual ya tiene descontados los
        # pagados; solo restamos los PENDIENTES (y sumamos ingresos pendientes).
        saldo_proyectado = round(c.saldo - total_pendiente + ingreso_pendiente, 2)
        descubierto = saldo_proyectado < -0.005
        faltante = round(-saldo_proyectado, 2) if descubierto else 0.0

        # --- Running Balance (saldo cronológico anti-espejismos) -------------
        # El saldo FINAL del mes puede ser positivo (p.ej. la nómina llega el
        # 28), pero si los gastos vencen ANTES que el ingreso de ahorro hay un
        # descubierto camuflado. Recorremos los pendientes día a día (orden por
        # fecha ASC) y registramos el punto más bajo alcanzado.
        eventos = sorted(
            [(x["fecha"], -x["importe"]) for x in g_pend]
            + [(x["fecha"], +x["importe"]) for x in i_pend],
            key=lambda e: e[0],
        )
        saldo_run = c.saldo
        saldo_minimo_operativo = c.saldo
        fecha_descubierto = None
        for fecha_ev, delta in eventos:
            saldo_run = round(saldo_run + delta, 2)
            if saldo_run < saldo_minimo_operativo:
                saldo_minimo_operativo = saldo_run
                # Primer día en que el saldo cae por debajo de cero.
                if saldo_run < -0.005 and fecha_descubierto is None:
                    fecha_descubierto = fecha_ev
        peligro_descubierto = saldo_minimo_operativo < -0.005
        deficit_minimo = round(-saldo_minimo_operativo, 2) if peligro_descubierto else 0.0
        fecha_descubierto_txt = (_ddmmyyyy(date.fromisoformat(fecha_descubierto))
                                 if fecha_descubierto else None)
        # Días de margen hasta el primer día en negativo → semáforo de urgencia.
        dias_para_descubierto = None
        if fecha_descubierto:
            dias_para_descubierto = (date.fromisoformat(fecha_descubierto) - hoy).days

        # Fecha del próximo pago pendiente (la más cercana) para la alerta.
        fechas_pend = sorted(x["fecha"] for x in g_pend)
        fecha_critica_txt = (_ddmmyyyy(date.fromisoformat(fechas_pend[0]))
                             if fechas_pend else None)
        # Fecha LÍMITE para ingresar = el día exacto en que el saldo cae a negativo
        # (no el primer pago pendiente). Si no hay descubierto cronológico, caemos
        # al primer pendiente como referencia.
        fecha_limite_ingreso = fecha_descubierto_txt or fecha_critica_txt

        hay_alerta = bool(cargos)
        if g_pend or descubierto or peligro_descubierto:
            total_alertas += 1
        cuenta_card = {
            "cuenta_id": c.id,
            "alias": c.alias,
            "banco": c.banco_display,
            "banco_color": c.banco_color,
            "banco_initial": c.banco_initial,
            "saldo": round(c.saldo, 2),
            "total_pagado": total_pagado,
            "total_pendiente": total_pendiente,
            "ingreso_pendiente": ingreso_pendiente,
            "n_pagados": len(g_pagados),
            "n_pendientes": len(g_pend),
            "n_cargos": len(cargos),
            "hay_alerta": hay_alerta,
            "saldo_proyectado": saldo_proyectado,
            "descubierto": descubierto,
            "faltante": faltante,
            "fecha_critica": fecha_critica_txt,
            "fecha_limite_ingreso": fecha_limite_ingreso,
            # Running Balance (anti-espejismos): punto más bajo del mes.
            "saldo_minimo_operativo": round(saldo_minimo_operativo, 2),
            "peligro_descubierto": peligro_descubierto,
            "deficit_minimo": deficit_minimo,
            "fecha_descubierto": fecha_descubierto_txt,
            "dias_para_descubierto": dias_para_descubierto,
            # Listas separadas por origen (deudas / programados), con el orden
            # unificado (pendientes arriba; pagados, el más reciente primero).
            # La tarjeta muestra solo las 3 primeras (slice en la plantilla); el
            # modal las muestra todas.
            "deudas": _ordenar_cargos([x for x in cargos if x["origen"] == "deuda"]),
            "programados": _ordenar_cargos([x for x in cargos if x["origen"] != "deuda"]),
            # Próximos meses (solo visibilidad). Agrupados por mes en la plantilla.
            "futuros": futuros,
            "futuros_total": round(sum(x["importe"] for x in futuros if not x["es_ingreso"]), 2),
        }
        g = grupos.setdefault(
            c.owner_code,
            {"owner": c.owner_display, "owner_code": c.owner_code, "cuentas": []},
        )
        g["cuentas"].append(cuenta_card)

    # Orden estable: Alba, Franco, Conjunto, resto
    orden = {"ALBA": 1, "FRANCO": 2, "CONJUNTO": 3}
    grupos_lst = sorted(grupos.values(), key=lambda g: orden.get(g["owner_code"], 99))

    # ¿Queda algún cargo PENDIENTE de pagar (deudas + programados) en cualquier
    # cuenta? Para el estado de éxito del panel.
    total_pendientes = sum(c["n_pendientes"] for g in grupos_lst for c in g["cuentas"])

    return {
        "disponible": bool(cuentas),
        "dias": dias,
        "hoy": _ddmmyyyy(hoy),
        "hasta": _ddmmyyyy(hasta),
        "grupos": grupos_lst,
        "total_alertas": total_alertas,
        "total_pendientes": total_pendientes,
        "sin_pendientes": total_pendientes == 0,
    }


def detalle_cuenta(conn: sqlite3.Connection, cuenta_id: int, dias: int = 5) -> dict:
    """Payload del modal genérico con los cargos previstos de una cuenta en la
    ventana de `dias` días (para cubrir el descubierto por anticipado)."""
    from src import cuentas as cuentas_mod
    cuenta = cuentas_mod.obtener_cuenta(conn, cuenta_id)
    if not cuenta:
        return {"titulo": "Cuenta no encontrada", "bloques": [], "total": 0}

    hoy = date.today()
    hasta = date.fromordinal(hoy.toordinal() + dias)
    cargos = _cargos_programados_cuenta(conn, cuenta_id, hoy, hasta)
    _conciliar_cargos(conn, cuenta_id, cargos)

    def _adapt(x):
        pagado = x["estado"] == "pagado"
        marca = "✅" if pagado else "⏳"
        fecha_lbl = x["fecha_real_txt"] if pagado else x["fecha_txt"]
        if pagado:
            estado_lbl = "pagado"
        elif x["dias"] < 0:
            estado_lbl = f'vencido hace {-x["dias"]} día(s)'
        elif x["dias"] == 0:
            estado_lbl = "HOY"
        else:
            estado_lbl = f'en {x["dias"]} días'
        return {
            "nombre": f'{marca} {x["nombre"]}',
            "detalle": f'{x["detalle"]} · {fecha_lbl} · {estado_lbl}',
            "importe": x["importe_real"] if pagado else x["importe"],
            "fecha": x["fecha"],
            "pagado": pagado,
        }

    # Mismo orden estricto que la tarjeta (pendientes arriba; pagados recientes
    # primero), sin límite de 3 (en el modal se ven todos).
    deudas = [_adapt(x) for x in _ordenar_cargos(
        [x for x in cargos if x["origen"] == "deuda"])]
    gps_gasto = [_adapt(x) for x in _ordenar_cargos(
        [x for x in cargos if x["origen"] == "gasto_programado" and not x["es_ingreso"]])]
    gps_ingreso = [_adapt(x) for x in _ordenar_cargos(
        [x for x in cargos if x["origen"] == "gasto_programado" and x["es_ingreso"]])]

    bloques = [
        _bloque("deudas", "Deudas / amortizaciones", "🏦", deudas, ordenar=False),
        _bloque("gastos_programados", "Gastos fijos", "🔁", gps_gasto, ordenar=False),
        _bloque("ingresos", "Ingresos previstos", "💰", gps_ingreso, ordenar=False),
    ]
    bloques = [b for b in bloques if b["items"]]
    # Solo los PENDIENTES afectan al saldo futuro (los pagados ya están en saldo).
    total_pendiente = round(
        sum(x["importe"] for x in cargos if not x["es_ingreso"] and x["estado"] == "pendiente"), 2)

    saldo = round(float(cuenta.get("saldo_inicial") or 0), 2)
    # Saldo real más fiable: usar listar_cuentas (incluye saldo banco)
    for c in cuentas_mod.listar_cuentas(conn):
        if c.id == cuenta_id:
            saldo = round(c.saldo, 2)
            break

    return {
        "titulo": f"{cuenta['alias']} · {cuenta['banco_display']}",
        "subtitulo": f"Cargos previstos en los próximos {dias} días (pendientes de cobro)",
        "tipo": "cuenta",
        "total": total_pendiente,
        "saldo": saldo,
        "saldo_proyectado": round(saldo - total_pendiente, 2),
        "descubierto": (saldo - total_pendiente) < 0,
        "bloques": bloques,
    }
