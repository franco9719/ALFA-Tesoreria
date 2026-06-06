"""Gastos programados: reglas de gastos (o ingresos) recurrentes.

Modelo flexible: cada gasto tiene una MATRIZ de importes indexada por año y mes
(tabla `gasto_importes`). Esto permite cuotas variables — p.ej. wifi a 130 €
de enero a junio y 50 € de julio a diciembre, y rejillas distintas por año.

El Forecast lee esa matriz e inyecta en la columna "Previsto" el importe exacto
de cada (tag/subtag, año, mes). La cuenta corriente fija alimenta el panel de
Previsiones de Tesorería.

Compatibilidad: los gastos antiguos no tienen filas en `gasto_importes`. Para
ellos se mantiene el modelo legado (importe único + frecuencia + fecha_inicio/
fecha_fin). Un gasto pasa a ser "de matriz" en cuanto se guarda con la rejilla.
"""
from __future__ import annotations

import sqlite3
from datetime import date

# Cada cuánto se paga (modelo legado): nº de meses entre pagos.
FREQ_STEP = {"mensual": 1, "bimestral": 2, "trimestral": 3, "anual": 12}


def _get(row, key, default=None):
    """Lectura segura de una columna en sqlite3.Row o dict."""
    try:
        v = row[key]
    except (KeyError, IndexError):
        return default
    return v if v is not None else default


# ---------------------------------------------------------------------------
# CRUD básico (metadatos del gasto)
# ---------------------------------------------------------------------------
def crear(conn: sqlite3.Connection, payload: dict) -> int:
    frecuencia = payload.get("frecuencia") or "mensual"
    if frecuencia not in FREQ_STEP:
        frecuencia = "mensual"
    cur = conn.execute(
        """
        INSERT INTO gastos_programados (
            nombre, descripcion, tag_id, subtag_id,
            importe, fecha_inicio, fecha_fin, es_ingreso, activo,
            cuenta_corriente_id, frecuencia, margen_tolerancia, tipo_reparto,
            alerta_vencimiento, dia_cobro, imputar_mes_siguiente,
            dia_inicio_ventana, dia_fin_ventana
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload["nombre"].strip(),
            (payload.get("descripcion") or "").strip() or None,
            int(payload["tag_id"]) if payload.get("tag_id") else None,
            int(payload["subtag_id"]) if payload.get("subtag_id") else None,
            float(payload.get("importe") or 0),
            payload["fecha_inicio"],
            payload.get("fecha_fin") or None,
            1 if payload.get("es_ingreso") else 0,
            1 if payload.get("activo", True) else 0,
            int(payload["cuenta_corriente_id"]) if payload.get("cuenta_corriente_id") else None,
            frecuencia,
            float(payload.get("margen_tolerancia") or 0),
            payload.get("tipo_reparto") or None,
            1 if payload.get("alerta_vencimiento") else 0,
            int(payload["dia_cobro"]) if payload.get("dia_cobro") else None,
            1 if payload.get("imputar_mes_siguiente") else 0,
            int(payload["dia_inicio_ventana"]) if payload.get("dia_inicio_ventana") else None,
            int(payload["dia_fin_ventana"]) if payload.get("dia_fin_ventana") else None,
        ),
    )
    conn.commit()
    return cur.lastrowid


def actualizar(conn: sqlite3.Connection, gp_id: int, payload: dict) -> None:
    cols_permitidas = [
        "nombre", "descripcion", "tag_id", "subtag_id",
        "importe", "fecha_inicio", "fecha_fin", "es_ingreso", "activo",
        "cuenta_corriente_id", "frecuencia", "margen_tolerancia",
        "tipo_reparto", "alerta_vencimiento", "dia_cobro", "imputar_mes_siguiente",
        "dia_inicio_ventana", "dia_fin_ventana",
    ]
    sets, vals = [], []
    for c in cols_permitidas:
        if c in payload:
            sets.append(f"{c} = ?")
            vals.append(payload[c])
    if not sets:
        return
    vals.append(gp_id)
    conn.execute(f"UPDATE gastos_programados SET {', '.join(sets)} WHERE id = ?", vals)
    conn.commit()


def eliminar(conn: sqlite3.Connection, gp_id: int) -> None:
    conn.execute("DELETE FROM gasto_importes WHERE gasto_id = ?", (gp_id,))
    conn.execute("DELETE FROM gastos_programados WHERE id = ?", (gp_id,))
    conn.commit()


# ---------------------------------------------------------------------------
# Matriz de importes por año/mes
# ---------------------------------------------------------------------------
def guardar_matriz(conn: sqlite3.Connection, gasto_id: int, year: int,
                   amounts12: list[float]) -> None:
    """Reemplaza la rejilla de un año. amounts12 = 12 floats (0 = sin pago)."""
    conn.execute(
        "DELETE FROM gasto_importes WHERE gasto_id = ? AND year = ?",
        (gasto_id, year),
    )
    for i, amt in enumerate(amounts12[:12]):
        a = round(float(amt or 0), 2)
        if a > 0:
            conn.execute(
                "INSERT INTO gasto_importes (gasto_id, year, month, amount) "
                "VALUES (?, ?, ?, ?)",
                (gasto_id, year, i + 1, a),
            )
    conn.commit()


def leer_matriz(conn: sqlite3.Connection, gasto_id: int, year: int) -> list[float]:
    """Devuelve los 12 importes de un año (0 donde no hay)."""
    out = [0.0] * 12
    for r in conn.execute(
        "SELECT month, amount FROM gasto_importes WHERE gasto_id = ? AND year = ?",
        (gasto_id, year),
    ).fetchall():
        out[int(r["month"]) - 1] = round(float(r["amount"]), 2)
    return out


def years_con_matriz(conn: sqlite3.Connection, gasto_id: int) -> list[int]:
    return [int(r["year"]) for r in conn.execute(
        "SELECT DISTINCT year FROM gasto_importes WHERE gasto_id = ? ORDER BY year",
        (gasto_id,),
    ).fetchall()]


def es_de_matriz(conn: sqlite3.Connection, gasto_id: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM gasto_importes WHERE gasto_id = ? LIMIT 1", (gasto_id,)
    ).fetchone() is not None


def guardar(conn: sqlite3.Connection, gp_id: int | None, meta: dict,
            matriz: dict[int, list[float]]) -> int:
    """Alta o edición completa desde el modal.

    meta: nombre, tag_id, subtag_id, cuenta_corriente_id, es_ingreso, dia_cobro,
          tipo_reparto, margen_tolerancia, alerta_vencimiento, descripcion.
    matriz: {year: [12 importes]}. Se guarda/reemplaza por año.
    Devuelve el id del gasto.
    """
    # Importe representativo (para la lista) y fecha_inicio (columnas legadas
    # NOT NULL) derivados de la matriz.
    todos = [a for vals in matriz.values() for a in vals if a and a > 0]
    representativo = max(todos) if todos else float(meta.get("importe") or 0)
    años = sorted(matriz.keys())
    fecha_inicio = meta.get("fecha_inicio")
    if not fecha_inicio and años:
        primer_año = años[0]
        primer_mes = next((i + 1 for i, a in enumerate(matriz[primer_año]) if a and a > 0), 1)
        fecha_inicio = f"{primer_año:04d}-{primer_mes:02d}-01"
    if not fecha_inicio:
        fecha_inicio = f"{date.today().year:04d}-01-01"

    payload = {
        "nombre": meta.get("nombre", ""),
        "descripcion": meta.get("descripcion"),
        "tag_id": meta.get("tag_id"),
        "subtag_id": meta.get("subtag_id"),
        "importe": representativo,
        "fecha_inicio": fecha_inicio,
        "fecha_fin": None,
        "es_ingreso": meta.get("es_ingreso"),
        "cuenta_corriente_id": meta.get("cuenta_corriente_id"),
        "margen_tolerancia": meta.get("margen_tolerancia"),
        "tipo_reparto": meta.get("tipo_reparto"),
        "alerta_vencimiento": meta.get("alerta_vencimiento"),
        "dia_cobro": meta.get("dia_cobro"),
        "imputar_mes_siguiente": meta.get("imputar_mes_siguiente"),
        "dia_inicio_ventana": meta.get("dia_inicio_ventana"),
        "dia_fin_ventana": meta.get("dia_fin_ventana"),
    }

    if gp_id:
        # Actualizamos solo metadatos editables (no tocamos fecha_inicio legada
        # salvo importe representativo).
        upd = {k: payload[k] for k in (
            "nombre", "descripcion", "tag_id", "subtag_id", "importe",
            "es_ingreso", "cuenta_corriente_id", "margen_tolerancia",
            "tipo_reparto", "alerta_vencimiento", "dia_cobro",
            "imputar_mes_siguiente", "dia_inicio_ventana", "dia_fin_ventana",
        )}
        actualizar(conn, gp_id, upd)
    else:
        payload["activo"] = True
        gp_id = crear(conn, payload)

    for year, vals in matriz.items():
        guardar_matriz(conn, gp_id, int(year), vals)
    return gp_id


# ---------------------------------------------------------------------------
# Cálculo del importe de un (gasto, año, mes)
# ---------------------------------------------------------------------------
def _legacy_importe_mes(gp, year: int, month: int) -> float:
    """Importe de un gasto en el modelo legado (frecuencia + rango de fechas)."""
    fecha_inicio = _get(gp, "fecha_inicio")
    try:
        ini = date.fromisoformat(fecha_inicio)
    except (ValueError, TypeError):
        return 0.0
    fin = None
    if _get(gp, "fecha_fin"):
        try:
            fin = date.fromisoformat(gp["fecha_fin"])
        except ValueError:
            fin = None
    mes = date(year, month, 1)
    if mes < date(ini.year, ini.month, 1):
        return 0.0
    if fin is not None and mes > date(fin.year, fin.month, 1):
        return 0.0
    step = FREQ_STEP.get(_get(gp, "frecuencia", "mensual"), 1)
    offset = (year - ini.year) * 12 + (month - ini.month)
    if offset < 0 or offset % step != 0:
        return 0.0
    return float(_get(gp, "importe", 0) or 0)


def importe_mes(conn: sqlite3.Connection, gp, year: int, month: int) -> float:
    """Importe del gasto en (año, mes): matriz si existe, si no modelo legado."""
    gid = _get(gp, "id")
    if es_de_matriz(conn, gid):
        r = conn.execute(
            "SELECT amount FROM gasto_importes WHERE gasto_id=? AND year=? AND month=?",
            (gid, year, month),
        ).fetchone()
        return round(float(r["amount"]), 2) if r else 0.0
    return _legacy_importe_mes(gp, year, month)


def dia_cobro(gp) -> int:
    """Día del mes en que se domicilia el cargo (para alertas de tesorería)."""
    val = _get(gp, "dia_cobro")
    if val:
        try:
            return max(1, min(28, int(val)))
        except (ValueError, TypeError):
            pass
    fi = _get(gp, "fecha_inicio")
    if fi:
        try:
            return date.fromisoformat(fi).day
        except (ValueError, TypeError):
            pass
    return 1


# ---------------------------------------------------------------------------
# Inyección en el Forecast
# ---------------------------------------------------------------------------
def aportaciones_mensuales(conn: sqlite3.Connection, year: int) -> dict:
    """Devuelve dos diccionarios para el Forecast:
        gastos:   {(tag_id, subtag_id, month): importe}  (gastos)
        ingresos: {(tag_id, subtag_id, month): importe}  (ingresos)
    """
    previsto_gasto: dict[tuple, float] = {}
    previsto_ingreso: dict[tuple, float] = {}

    rows = conn.execute(
        "SELECT * FROM gastos_programados WHERE activo = 1 AND tag_id IS NOT NULL"
    ).fetchall()

    matrix_ids = {r["gasto_id"] for r in conn.execute(
        "SELECT DISTINCT gasto_id FROM gasto_importes"
    ).fetchall()}
    matrix_amounts: dict[tuple, float] = {}
    for r in conn.execute(
        "SELECT gasto_id, month, amount FROM gasto_importes WHERE year = ?", (year,)
    ).fetchall():
        matrix_amounts[(r["gasto_id"], int(r["month"]))] = float(r["amount"])
    # Importe de diciembre del año ANTERIOR (alimenta enero de este año cuando el
    # ingreso se imputa al mes siguiente — nómina de dic → presupuesto de ene).
    dic_prev: dict[int, float] = {}
    for r in conn.execute(
        "SELECT gasto_id, amount FROM gasto_importes WHERE year = ? AND month = 12", (year - 1,)
    ).fetchall():
        dic_prev[r["gasto_id"]] = float(r["amount"])

    def _amt(gp, m):
        if gp["id"] in matrix_ids:
            return matrix_amounts.get((gp["id"], m), 0.0)
        return _legacy_importe_mes(gp, year, m)

    def _amt_dic_prev(gp):
        if gp["id"] in matrix_ids:
            return dic_prev.get(gp["id"], 0.0)
        return _legacy_importe_mes(gp, year - 1, 12)

    for gp in rows:
        target = previsto_ingreso if gp["es_ingreso"] else previsto_gasto
        shift = bool(gp["es_ingreso"]) and bool(_get(gp, "imputar_mes_siguiente"))
        if shift:
            # Devengo: lo que entra el mes M se imputa al presupuesto del mes M+1.
            for m in range(1, 12):                 # ene..nov → feb..dic (mismo año)
                amt = _amt(gp, m)
                if amt and amt > 0:
                    key = (gp["tag_id"], gp["subtag_id"], m + 1)
                    target[key] = target.get(key, 0) + amt
            # Diciembre del año anterior → enero de este año.
            amt_ene = _amt_dic_prev(gp)
            if amt_ene and amt_ene > 0:
                key = (gp["tag_id"], gp["subtag_id"], 1)
                target[key] = target.get(key, 0) + amt_ene
            # (La llegada de diciembre de ESTE año se imputa a enero del SIGUIENTE,
            #  que pertenece a la matriz de year+1, así que aquí no se añade.)
        else:
            for m in range(1, 13):
                amt = _amt(gp, m)
                if amt and amt > 0:
                    key = (gp["tag_id"], gp["subtag_id"], m)
                    target[key] = target.get(key, 0) + amt

    return {"gastos": previsto_gasto, "ingresos": previsto_ingreso}


def listar(conn: sqlite3.Connection, solo_activos: bool = True) -> list[dict]:
    where = "WHERE 1=1"
    if solo_activos:
        where += " AND gp.activo = 1"
    rows = conn.execute(
        f"""
        SELECT gp.*,
               t.display_name AS tag_display,
               s.display_name AS subtag_display,
               c.alias AS cuenta_alias,
               (SELECT COUNT(DISTINCT year) FROM gasto_importes gi WHERE gi.gasto_id = gp.id) AS n_anios_matriz
        FROM gastos_programados gp
        LEFT JOIN tags t ON t.id = gp.tag_id
        LEFT JOIN tags s ON s.id = gp.subtag_id
        LEFT JOIN cuentas c ON c.id = gp.cuenta_corriente_id
        {where}
        ORDER BY gp.nombre ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def duplicar(conn: sqlite3.Connection, gp_id: int) -> int:
    """Clona un gasto y su matriz completa, pero nace «pendiente de configurar»:
    tag_id / subtag_id / cuenta_corriente_id = None y nombre + ' (copia)'."""
    gp = conn.execute(
        "SELECT * FROM gastos_programados WHERE id = ?", (gp_id,)
    ).fetchone()
    if not gp:
        raise ValueError("Gasto no encontrado")
    nuevo = crear(conn, {
        "nombre": (gp["nombre"] or "Gasto") + " (copia)",
        "descripcion": gp["descripcion"],
        "tag_id": None,
        "subtag_id": None,
        "importe": gp["importe"],
        "fecha_inicio": gp["fecha_inicio"],
        "fecha_fin": gp["fecha_fin"],
        "es_ingreso": gp["es_ingreso"],
        "activo": True,
        "cuenta_corriente_id": None,
        "frecuencia": _get(gp, "frecuencia", "mensual"),
        "margen_tolerancia": _get(gp, "margen_tolerancia", 0),
        "tipo_reparto": _get(gp, "tipo_reparto"),
        "alerta_vencimiento": _get(gp, "alerta_vencimiento", 0),
        "dia_cobro": _get(gp, "dia_cobro"),
    })
    for r in conn.execute(
        "SELECT year, month, amount FROM gasto_importes WHERE gasto_id = ?", (gp_id,)
    ).fetchall():
        conn.execute(
            "INSERT INTO gasto_importes (gasto_id, year, month, amount) VALUES (?, ?, ?, ?)",
            (nuevo, r["year"], r["month"], r["amount"]),
        )
    conn.commit()
    return nuevo


def flag_duplicados(conn: sqlite3.Connection, items: list[dict]) -> set[int]:
    """Devuelve los ids de gastos ACTIVOS que parecen duplicados de otro: mismo
    nombre (normalizado), misma cuenta corriente y matriz idéntica en al menos
    un año con importes > 0."""
    activos = [it for it in items if it.get("activo")]
    mats: dict[int, dict[int, list[float]]] = {}
    for it in activos:
        mats[it["id"]] = {y: leer_matriz(conn, it["id"], y)
                          for y in years_con_matriz(conn, it["id"])}
    dup: set[int] = set()
    for i in range(len(activos)):
        for j in range(i + 1, len(activos)):
            a, b = activos[i], activos[j]
            if (a["nombre"] or "").strip().lower() != (b["nombre"] or "").strip().lower():
                continue
            if a.get("cuenta_corriente_id") != b.get("cuenta_corriente_id"):
                continue
            ma, mb = mats[a["id"]], mats[b["id"]]
            comunes = set(ma) & set(mb)
            if any(ma[y] == mb[y] and any(v > 0 for v in ma[y]) for y in comunes):
                dup.add(a["id"])
                dup.add(b["id"])
    return dup


def _norm(s) -> str:
    return (s or "").strip().lower()


def concepto_ya_existe(conn: sqlite3.Connection, nombre: str, tag_id: int | None) -> bool:
    """¿Ya hay un gasto programado activo para este concepto? Coincide por
    nombre (normalizado) o por tag/subtag asignado."""
    norm = _norm(nombre)
    for r in conn.execute(
        "SELECT nombre, tag_id, subtag_id FROM gastos_programados WHERE activo = 1"
    ).fetchall():
        if _norm(r["nombre"]) == norm:
            return True
        if tag_id and (r["tag_id"] == tag_id or r["subtag_id"] == tag_id):
            return True
    return False


def inferir_origen_forecast(conn: sqlite3.Connection, nombre: str) -> dict | None:
    """Para un concepto pendiente, deduce de qué fila del Forecast proviene
    casando su nombre con un tag/subtag visible. Devuelve tag_id (padre),
    subtag_id y es_ingreso sugeridos, o None si no hay coincidencia."""
    norm = _norm(nombre)
    row = conn.execute(
        "SELECT id, parent_id, es_ingreso FROM tags "
        "WHERE LOWER(TRIM(display_name)) = ? AND is_visible = 1 "
        "ORDER BY parent_id IS NULL DESC LIMIT 1",
        (norm,),
    ).fetchone()
    if not row:
        return None
    if row["parent_id"]:
        return {"tag_id": row["parent_id"], "subtag_id": row["id"],
                "es_ingreso": 1 if row["es_ingreso"] else 0}
    return {"tag_id": row["id"], "subtag_id": None,
            "es_ingreso": 1 if row["es_ingreso"] else 0}


def budget_matriz(conn: sqlite3.Connection, target_id: int) -> dict[str, list[float]]:
    """Importes presupuestados en el Forecast para un tag/subtag, por año/mes:
    {'2026': [12], ...}. (En budgets, los subtags se guardan con su propio id.)"""
    anios: dict[str, list[float]] = {}
    for r in conn.execute(
        "SELECT year, month, amount FROM budgets WHERE tag_id = ?", (target_id,)
    ).fetchall():
        grid = anios.setdefault(str(r["year"]), [0.0] * 12)
        grid[int(r["month"]) - 1] = round(float(r["amount"]), 2)
    return anios


def nombre_es_deuda(conn: sqlite3.Connection, nombre: str) -> bool:
    """¿El nombre coincide con una deuda activa? (para no duplicar amortizaciones)."""
    norm = _norm(nombre)
    for r in conn.execute(
        "SELECT nombre_deuda FROM deudas WHERE estado = 'activa'"
    ).fetchall():
        if _norm(r["nombre_deuda"]) == norm:
            return True
    return False


def _targets_modulos(conn: sqlite3.Connection) -> set[int]:
    """Tags/subtags que ya gestionan los módulos de Deudas y Retos: sus
    proyecciones NO deben convertirse en gastos programados genéricos."""
    excl: set[int] = set()
    for r in conn.execute(
        "SELECT tag_id, subtag_id FROM deudas WHERE estado = 'activa'"
    ).fetchall():
        if r["tag_id"]:
            excl.add(r["tag_id"])
        if r["subtag_id"]:
            excl.add(r["subtag_id"])
    for r in conn.execute(
        "SELECT tag_id, subtag_id FROM retos WHERE estado = 'activo'"
    ).fetchall():
        if r["tag_id"]:
            excl.add(r["tag_id"])
        if r["subtag_id"]:
            excl.add(r["subtag_id"])
    return excl


def sembrar_pendientes_desde_forecast(
    conn: sqlite3.Connection, years: list[int] | None = None
) -> list[dict]:
    """Crea gastos programados «pendientes de configurar» a partir de los
    conceptos presupuestados en el Forecast (tabla budgets).

    Reglas de seguridad:
      - Excluye conceptos que provienen de Deudas/Retos (ya tienen su módulo).
      - Excluye tags de transferencia interna y tags PADRE (con subtags).
      - No recrea conceptos que ya existen en gastos_programados.
    Cada concepto se crea con tag_id/subtag_id/cuenta = None (pendiente),
    es_ingreso heredado del tag, y su matriz de importes por año/mes.
    Devuelve [{id, nombre}] de los creados.
    """
    if years is None:
        years = [int(r["year"]) for r in conn.execute(
            "SELECT DISTINCT year FROM budgets"
        ).fetchall()]

    # Matriz por tag a partir de los presupuestos de cada año.
    per_tag: dict[int, dict[int, list[float]]] = {}
    for y in years:
        for r in conn.execute(
            "SELECT tag_id, month, amount FROM budgets WHERE year = ?", (y,)
        ).fetchall():
            grid = per_tag.setdefault(r["tag_id"], {}).setdefault(y, [0.0] * 12)
            grid[int(r["month"]) - 1] = round(float(r["amount"]), 2)
    # Quitar años sin importes.
    for tag_id in list(per_tag.keys()):
        per_tag[tag_id] = {y: g for y, g in per_tag[tag_id].items() if any(v > 0 for v in g)}
        if not per_tag[tag_id]:
            del per_tag[tag_id]

    excl = _targets_modulos(conn)
    creados: list[dict] = []
    for tag_id, matriz in per_tag.items():
        if tag_id in excl:
            continue
        tag = conn.execute(
            "SELECT display_name, es_ingreso, es_transferencia FROM tags WHERE id = ?",
            (tag_id,),
        ).fetchone()
        if not tag or tag["es_transferencia"]:
            continue
        # Saltar tags PADRE (su presupuesto = suma de subtags).
        if conn.execute("SELECT 1 FROM tags WHERE parent_id = ? LIMIT 1", (tag_id,)).fetchone():
            continue
        nombre = tag["display_name"]
        if concepto_ya_existe(conn, nombre, tag_id):
            continue
        gid = guardar(conn, None, {
            "nombre": nombre,
            "tag_id": None, "subtag_id": None, "cuenta_corriente_id": None,
            "es_ingreso": 1 if tag["es_ingreso"] else 0,
            "dia_cobro": None, "tipo_reparto": None,
            "margen_tolerancia": 0, "alerta_vencimiento": 0,
        }, matriz)
        creados.append({"id": gid, "nombre": nombre})
    return creados


def years_activos(conn: sqlite3.Connection) -> set[int]:
    """Años que contienen gastos programados (matriz + legado)."""
    out: set[int] = set()
    hoy = date.today()

    for r in conn.execute("SELECT DISTINCT year FROM gasto_importes").fetchall():
        out.add(int(r["year"]))

    rows = conn.execute(
        "SELECT id, fecha_inicio, fecha_fin FROM gastos_programados WHERE activo = 1"
    ).fetchall()
    matrix_ids = {r["gasto_id"] for r in conn.execute(
        "SELECT DISTINCT gasto_id FROM gasto_importes"
    ).fetchall()}
    for r in rows:
        if r["id"] in matrix_ids:
            continue  # ya cubierto por la matriz
        if r["fecha_inicio"]:
            try:
                out.add(int(r["fecha_inicio"][:4]))
            except ValueError:
                pass
        if r["fecha_fin"]:
            try:
                fin_y = int(r["fecha_fin"][:4])
                if r["fecha_inicio"]:
                    ini_y = int(r["fecha_inicio"][:4])
                    for y in range(ini_y, fin_y + 1):
                        out.add(y)
                else:
                    out.add(fin_y)
            except ValueError:
                pass
        else:
            for y in range(hoy.year, hoy.year + 4):
                out.add(y)
    return out
