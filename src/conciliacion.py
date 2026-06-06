"""Conciliación de transferencias internas (la "prueba del cero").

El Forecast netea los movimientos tageados como transferencia interna
(`es_transferencia=1`, en estos datos el subtag 69 "Entre cuentas"). Si la suma
de un año no da 0 hay un *descuadre*: algún traspaso tiene su contrapartida sin
importar o tageada con otra cosa.

Este módulo da las herramientas para conciliar manualmente desde el Forecast:

  A) detectar_huerfanos     → traspasos sin pareja del periodo (los culpables).
  B) buscar_candidatos      → movimientos del histórico con signo inverso e
                              importe igual/cercano (la "pareja perdida").
  C) buscar_libre           → búsqueda manual por importe en cualquier fecha.

  vincular_pareja           → enlaza dos movimientos (re-etiqueta el candidato a
                              "Entre cuentas" si hacía falta) → entran en el neteo.
  crear_ajuste_apertura     → crea una contrapartida técnica virtual en la cuenta
                              "Ajustes técnicos (apertura)" para netear a 0 los
                              huérfanos cuya otra mitad se quedó en 2024 sin importar.

Todas las funciones operan sobre una `sqlite3.Connection` (estilo `forecast.py`).
"""
from __future__ import annotations

import sqlite3
import uuid
from collections import defaultdict

# El tag de transferencia interna NO se hardcodea por id: se resuelve siempre por
# el flag `es_transferencia` de la tabla `tags` (ver _transfer_ids / _transfer_target).

TOL = 0.01          # tolerancia del neteo (1 céntimo) → mismo criterio que forecast.py
TOL_MATCH = 0.50    # cercanía de importes para proponer un candidato (± 0,50 €)

CUENTA_TECNICA_ALIAS = "Ajustes técnicos (apertura)"
CUENTA_TECNICA_MARCA = "__ajustes_tecnicos__"


# ---------------------------------------------------------------------------
# Helpers internos
# ---------------------------------------------------------------------------
def _transfer_ids(conn: sqlite3.Connection) -> tuple[list[int], list[int]]:
    """Devuelve (subtag_ids, toplevel_ids) de los tags de transferencia, igual
    que hace `forecast.py`: los que tienen parent_id netean por subtag_id, los de
    primer nivel por tag_id."""
    rows = conn.execute(
        "SELECT id, parent_id FROM tags WHERE es_transferencia = 1"
    ).fetchall()
    sub = [r["id"] for r in rows if r["parent_id"] is not None]
    top = [r["id"] for r in rows if r["parent_id"] is None]
    return sub, top


def _transfer_target(conn: sqlite3.Connection) -> tuple[int | None, int | None]:
    """Resuelve (tag_id_padre, subtag_id) al que re-etiquetar un movimiento como
    transferencia interna, a partir del flag `es_transferencia` (sin ids fijos).
    Si el tag de transferencia es un subtag → (su parent_id, su id).
    Si es de primer nivel → (su id, None)."""
    row = conn.execute(
        "SELECT id, parent_id FROM tags WHERE es_transferencia = 1 "
        "ORDER BY (parent_id IS NOT NULL) DESC, id LIMIT 1"
    ).fetchone()
    if not row:
        return (None, None)
    if row["parent_id"] is not None:
        return (row["parent_id"], row["id"])
    return (row["id"], None)


def _transfer_clause(conn: sqlite3.Connection) -> tuple[str, list]:
    """Cláusula SQL (y params) que identifica un movimiento de transferencia."""
    sub, top = _transfer_ids(conn)
    parts, params = [], []
    if sub:
        parts.append("subtag_id IN (%s)" % ",".join("?" * len(sub)))
        params += sub
    if top:
        parts.append("tag_id IN (%s)" % ",".join("?" * len(top)))
        params += top
    return "(" + " OR ".join(parts) + ")", params


def _period_clause(year: int, month: int | None) -> tuple[str, list]:
    if month:
        return "substr(fecha_operacion,1,7) = ?", [f"{year:04d}-{month:02d}"]
    return "substr(fecha_operacion,1,4) = ?", [f"{year:04d}"]


def _conciliados_ids(conn: sqlite3.Connection) -> set[int]:
    """IDs de movimientos ya conciliados (en cualquiera de las dos columnas)."""
    rows = conn.execute(
        "SELECT tx_id, contraparte_id FROM transfer_links"
    ).fetchall()
    out: set[int] = set()
    for r in rows:
        out.add(r["tx_id"])
        out.add(r["contraparte_id"])
    return out


def _row_to_mov(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"],
        "fecha": r["fecha_operacion"],
        "concepto": r["concepto"],
        "cuenta": r["cuenta_alias"],
        "importe": round(float(r["importe"]), 2),
        "ya_es_transferencia": bool(r["es_transfer"]),
    }


# ---------------------------------------------------------------------------
# Estado del neteo (para badges y refresco asíncrono)
# ---------------------------------------------------------------------------
def estado_neteo(conn: sqlite3.Connection, year: int, month: int | None = None) -> dict:
    """Balance neto de las transferencias internas del periodo (año o mes)."""
    tclause, tparams = _transfer_clause(conn)
    pclause, pparams = _period_clause(year, month)
    row = conn.execute(
        f"""
        SELECT COALESCE(SUM(importe),0) AS bal,
               COALESCE(SUM(CASE WHEN importe>0 THEN importe ELSE 0 END),0) AS ing,
               COALESCE(SUM(CASE WHEN importe<0 THEN -importe ELSE 0 END),0) AS gas,
               COUNT(*) AS n
        FROM transactions
        WHERE {pclause} AND {tclause}
        """,
        pparams + tparams,
    ).fetchone()
    bal = round(float(row["bal"]), 2)
    return {
        "year": year,
        "month": month,
        "balance": bal,
        "ingresos": round(float(row["ing"]), 2),
        "gastos": round(float(row["gas"]), 2),
        "n": int(row["n"]),
        "descuadre": abs(bal) >= TOL,
        # Por meses (solo cuando se pide el año completo) para refrescar la fila.
        "balance_mes": _balance_por_mes(conn, year) if month is None else None,
    }


def _balance_por_mes(conn: sqlite3.Connection, year: int) -> list[float]:
    tclause, tparams = _transfer_clause(conn)
    rows = conn.execute(
        f"""
        SELECT CAST(substr(fecha_operacion,6,2) AS INTEGER) AS m,
               COALESCE(SUM(importe),0) AS bal
        FROM transactions
        WHERE substr(fecha_operacion,1,4) = ? AND {tclause}
        GROUP BY m
        """,
        [f"{year:04d}"] + tparams,
    ).fetchall()
    out = [0.0] * 12
    for r in rows:
        out[int(r["m"]) - 1] = round(float(r["bal"]), 2)
    return out


# ---------------------------------------------------------------------------
# Sección A · Movimientos huérfanos del periodo
# ---------------------------------------------------------------------------
def detectar_huerfanos(conn: sqlite3.Connection, year: int, month: int | None = None) -> list[dict]:
    """Traspasos del periodo SIN pareja confirmada. Se emparejan codiciosamente
    importes opuestos de igual magnitud dentro del periodo; los que sobran son
    los huérfanos (culpables directos del descuadre), ordenados por importe."""
    tclause, tparams = _transfer_clause(conn)
    pclause, pparams = _period_clause(year, month)
    rows = conn.execute(
        f"""
        SELECT t.id, t.fecha_operacion, t.concepto, t.importe,
               c.alias AS cuenta_alias, 1 AS es_transfer
        FROM transactions t
        JOIN cuentas c ON c.id = t.cuenta_id
        WHERE {pclause} AND {tclause}
        ORDER BY ABS(t.importe) DESC, t.fecha_operacion
        """,
        pparams + tparams,
    ).fetchall()

    conciliados = _conciliados_ids(conn)
    movs = [r for r in rows if r["id"] not in conciliados]

    # Emparejado codicioso por magnitud absoluta (positivos vs negativos).
    pos: dict[float, list] = defaultdict(list)
    neg: dict[float, list] = defaultdict(list)
    for m in movs:
        imp = round(float(m["importe"]), 2)
        if imp == 0:
            continue
        (pos if imp > 0 else neg)[abs(imp)].append(m)

    huerfanos: list = []
    for key in set(pos) | set(neg):
        p, n = pos.get(key, []), neg.get(key, [])
        emparejados = min(len(p), len(n))
        huerfanos.extend(p[emparejados:])
        huerfanos.extend(n[emparejados:])

    huerfanos.sort(key=lambda r: abs(float(r["importe"])), reverse=True)
    return [_row_to_mov(r) for r in huerfanos]


# ---------------------------------------------------------------------------
# Sección B · Candidatos históricos con signo inverso
# ---------------------------------------------------------------------------
def buscar_candidatos(conn: sqlite3.Connection, importe_objetivo: float,
                      exclude_id: int | None = None) -> list[dict]:
    """Busca en TODO el histórico (incluido 2024) movimientos con signo INVERSO
    al huérfano e importe igual o cercano (± TOL_MATCH). Marca si ya son
    transferencia. Orden: importe exacto primero, luego por cercanía y fecha."""
    objetivo = -round(float(importe_objetivo), 2)   # signo inverso
    tclause, tparams = _transfer_clause(conn)
    conciliados = _conciliados_ids(conn)

    rows = conn.execute(
        f"""
        SELECT t.id, t.fecha_operacion, t.concepto, t.importe,
               c.alias AS cuenta_alias,
               CASE WHEN {tclause} THEN 1 ELSE 0 END AS es_transfer
        FROM transactions t
        JOIN cuentas c ON c.id = t.cuenta_id
        WHERE t.importe BETWEEN ? AND ?
        ORDER BY ABS(t.importe - ?) ASC, t.fecha_operacion DESC
        LIMIT 40
        """,
        tparams + [objetivo - TOL_MATCH, objetivo + TOL_MATCH, objetivo],
    ).fetchall()

    out = []
    for r in rows:
        if r["id"] == exclude_id or r["id"] in conciliados:
            continue
        mov = _row_to_mov(r)
        mov["delta"] = round(abs(float(r["importe"]) - objetivo), 2)
        mov["exacto"] = mov["delta"] < TOL
        out.append(mov)
    return out


# ---------------------------------------------------------------------------
# Sección C · Búsqueda libre por importe
# ---------------------------------------------------------------------------
def buscar_libre(conn: sqlite3.Connection, importe: float,
                 desde: str | None = None, hasta: str | None = None) -> list[dict]:
    """Búsqueda manual por importe (cualquier signo, ± TOL_MATCH) y rango de
    fechas opcional. Para cuando el banco liquidó el traspaso días después."""
    objetivo = abs(round(float(importe), 2))
    tclause, tparams = _transfer_clause(conn)
    conciliados = _conciliados_ids(conn)

    sql = f"""
        SELECT t.id, t.fecha_operacion, t.concepto, t.importe,
               c.alias AS cuenta_alias,
               CASE WHEN {tclause} THEN 1 ELSE 0 END AS es_transfer
        FROM transactions t
        JOIN cuentas c ON c.id = t.cuenta_id
        WHERE ABS(ABS(t.importe) - ?) <= ?
    """
    params = tparams + [objetivo, TOL_MATCH]
    if desde:
        sql += " AND t.fecha_operacion >= ?"
        params.append(desde)
    if hasta:
        sql += " AND t.fecha_operacion <= ?"
        params.append(hasta)
    sql += " ORDER BY ABS(ABS(t.importe) - ?) ASC, t.fecha_operacion DESC LIMIT 60"
    params.append(objetivo)

    rows = conn.execute(sql, params).fetchall()
    out = []
    for r in rows:
        if r["id"] in conciliados:
            continue
        mov = _row_to_mov(r)
        mov["delta"] = round(abs(abs(float(r["importe"])) - objetivo), 2)
        mov["exacto"] = mov["delta"] < TOL
        out.append(mov)
    return out


# ---------------------------------------------------------------------------
# Acciones de resolución
# ---------------------------------------------------------------------------
def _year_of(conn: sqlite3.Connection, tx_id: int) -> int | None:
    r = conn.execute(
        "SELECT substr(fecha_operacion,1,4) AS y FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()
    return int(r["y"]) if r else None


def vincular_pareja(conn: sqlite3.Connection, tx_id: int, contraparte_id: int) -> dict:
    """Enlaza dos movimientos como pareja de transferencia. Si el candidato no
    estaba tageado como 'Entre cuentas', lo re-etiqueta para que entre en el neteo."""
    if tx_id == contraparte_id:
        raise ValueError("No se puede vincular un movimiento consigo mismo.")
    a = conn.execute("SELECT id FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    b = conn.execute("SELECT id FROM transactions WHERE id = ?", (contraparte_id,)).fetchone()
    if not a or not b:
        raise ValueError("Movimiento inexistente.")

    # Re-etiqueta el candidato como transferencia interna (resuelto por flag).
    # Si ya lo era es inocuo; si tenía otro tag, ahora entra en el neteo.
    t_parent, t_sub = _transfer_target(conn)
    if t_parent is None and t_sub is None:
        raise ValueError("No hay ningún tag marcado como transferencia interna.")
    conn.execute(
        "UPDATE transactions SET tag_id = ?, subtag_id = ?, tag_status = 'aprobado' "
        "WHERE id = ?",
        (t_parent, t_sub, contraparte_id),
    )

    conn.execute(
        "INSERT INTO transfer_links (tx_id, contraparte_id, tipo) "
        "VALUES (?, ?, 'pareja') ON CONFLICT (tx_id, contraparte_id) DO NOTHING",
        (tx_id, contraparte_id),
    )
    year = _year_of(conn, tx_id)
    return {"ok": True, "neteo": estado_neteo(conn, year) if year else None}


CONCEPTO_AJUSTE_DEFAULT = "Ajuste Apertura Tránsito - Entre Cuentas"


def _crear_contrapartida(conn: sqlite3.Connection, orig: sqlite3.Row) -> tuple[int, float]:
    """Inserta la contrapartida técnica virtual (importe inverso) en la cuenta de
    ajustes y registra el enlace. Devuelve (id_virtual, importe_ajuste)."""
    cuenta_id = get_or_create_cuenta_tecnica(conn)
    importe_ajuste = -round(float(orig["importe"]), 2)
    fecha = orig["fecha_operacion"]
    hash_dedup = "ajuste-" + uuid.uuid4().hex
    t_parent, t_sub = _transfer_target(conn)

    cur = conn.execute(
        """
        INSERT INTO transactions
            (cuenta_id, fecha_operacion, fecha_valor, concepto, observaciones,
             importe, tipo, hash_dedup, tag_id, subtag_id, tag_status,
             estado_importacion)
        VALUES (?, ?, ?, ?, ?, ?, 'AJUSTE', ?, ?, ?, 'aprobado', 'ajuste_apertura')
        """,
        (
            cuenta_id, fecha, fecha,
            "Ajuste de apertura · contrapartida técnica",
            f"Contrapartida virtual del movimiento #{orig['id']} ({orig['concepto']})",
            importe_ajuste, hash_dedup,
            t_parent, t_sub,
        ),
    )
    nuevo_id = cur.lastrowid
    conn.execute(
        "INSERT INTO transfer_links (tx_id, contraparte_id, tipo) "
        "VALUES (?, ?, 'ajuste_apertura') ON CONFLICT (tx_id, contraparte_id) DO NOTHING",
        (orig["id"], nuevo_id),
    )
    return nuevo_id, importe_ajuste


def aplicar_ajustes(conn: sqlite3.Connection, tx_ids: list[int],
                    concepto: str | None = None) -> dict:
    """Aplica un asiento de ajuste por apertura a uno o varios huérfanos: crea sus
    contrapartidas técnicas virtuales (neteo → 0) y registra un AsientoAjuste con
    el desglose de los movimientos compensados. Devuelve el asiento y el neteo."""
    origenes = []
    for tx_id in tx_ids:
        row = conn.execute(
            """SELECT t.id, t.fecha_operacion, t.importe, t.concepto,
                      c.alias AS cuenta_alias
               FROM transactions t JOIN cuentas c ON c.id = t.cuenta_id
               WHERE t.id = ?""",
            (tx_id,),
        ).fetchone()
        if not row:
            raise ValueError(f"Movimiento #{tx_id} inexistente.")
        origenes.append(row)
    if not origenes:
        raise ValueError("No hay movimientos que ajustar.")

    # Importe compensado = descuadre NETO neutralizado (suma con signo de los
    # huérfanos). Coincide con el número rojo del badge (p.ej. 1088,03 €).
    lineas, total = [], 0.0
    for orig in origenes:
        nuevo_id, _ = _crear_contrapartida(conn, orig)
        total += round(float(orig["importe"]), 2)
        lineas.append(orig)

    concepto = (concepto or CONCEPTO_AJUSTE_DEFAULT).strip()
    detalle = _describir_ajuste(lineas)
    cur = conn.execute(
        "INSERT INTO asientos_ajuste (concepto_origen, importe_ajustado, "
        "descripcion_detalle) VALUES (?, ?, ?)",
        (concepto, round(total, 2), detalle),
    )
    asiento_id = cur.lastrowid
    for orig in lineas:
        conn.execute(
            "INSERT INTO asiento_ajuste_lineas (asiento_id, transaction_id, rol, "
            "fecha, concepto, cuenta, importe) VALUES (?, ?, 'huerfano', ?, ?, ?, ?)",
            (asiento_id, orig["id"], orig["fecha_operacion"], orig["concepto"],
             orig["cuenta_alias"], round(float(orig["importe"]), 2)),
        )

    year = _year_of(conn, origenes[0]["id"])
    return {
        "ok": True,
        "asiento_id": asiento_id,
        "importe": round(total, 2),
        "n": len(lineas),
        "neteo": estado_neteo(conn, year) if year else None,
    }


def _describir_ajuste(lineas: list[sqlite3.Row]) -> str:
    """Texto de auditoría: qué movimientos reales se compensan con el asiento."""
    cab = (f"Se neutralizan {len(lineas)} movimiento(s) de tránsito huérfano(s) "
           f"(traspasos «Entre cuentas» sin contrapartida importada) creando su "
           f"contrapartida técnica virtual en la cuenta «{CUENTA_TECNICA_ALIAS}»:\n")
    filas = [
        f"  · #{l['id']} · {l['fecha_operacion']} · {l['cuenta_alias']} · "
        f"{float(l['importe']):+.2f} € · {l['concepto']}"
        for l in lineas
    ]
    return cab + "\n".join(filas)


def crear_ajuste_apertura(conn: sqlite3.Connection, tx_id: int) -> dict:
    """Ajuste por apertura de un único huérfano (acción del modal de conciliación)."""
    return aplicar_ajustes(conn, [tx_id])


def listar_asientos(conn: sqlite3.Connection) -> list[dict]:
    """Histórico de asientos de ajuste (más reciente primero) con sus líneas."""
    asientos = conn.execute(
        "SELECT id, fecha_ajuste, concepto_origen, importe_ajustado, "
        "descripcion_detalle FROM asientos_ajuste "
        "ORDER BY fecha_ajuste DESC, id DESC"
    ).fetchall()
    out = []
    for a in asientos:
        lineas = conn.execute(
            "SELECT transaction_id, rol, fecha, concepto, cuenta, importe "
            "FROM asiento_ajuste_lineas WHERE asiento_id = ? "
            "ORDER BY ABS(importe) DESC",
            (a["id"],),
        ).fetchall()
        d = dict(a)
        d["lineas"] = [dict(l) for l in lineas]
        out.append(d)
    return out


# ---------------------------------------------------------------------------
# MOTOR DE CONCILIACIÓN DE TRASPASOS INTERNOS (auto-matcher + carga del modal)
# ---------------------------------------------------------------------------
VENTANA_DIAS = 4   # la entrada puede llegar hasta 4 días después (SEPA / findes)


def _movs_transferencia(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Todos los movimientos tageados como transferencia interna (cualquier
    cuenta, cualquier año), con su cuenta. Orden cronológico."""
    tclause, tparams = _transfer_clause(conn)
    return conn.execute(
        f"""
        SELECT t.id, t.fecha_operacion, t.concepto, t.importe, t.cuenta_id,
               c.alias AS cuenta_alias, b.color AS banco_color, b.initial AS banco_initial,
               o.display_name AS owner_display
        FROM transactions t
        JOIN cuentas c ON c.id = t.cuenta_id
        JOIN bancos b ON b.id = c.banco_id
        JOIN owners o ON o.id = c.owner_id
        WHERE {tclause} AND COALESCE(t.tiene_hijos, 0) = 0
        ORDER BY t.fecha_operacion ASC, t.id ASC
        """,
        tparams,
    ).fetchall()


def auto_conciliar(conn: sqlite3.Connection) -> dict:
    """Auto-Matcher: empareja los traspasos «Entre cuentas» aún NO vinculados.

    Criterios estrictos para casar una Salida (importe < 0) con una Entrada
    (importe > 0):
      1. abs(salida.importe) == entrada.importe  (importes idénticos, ±1 cént).
      2. salida.cuenta_id != entrada.cuenta_id   (cuentas distintas).
      3. 0 <= (entrada.fecha - salida.fecha) <= VENTANA_DIAS días.

    Empareja de forma codiciosa y determinista (cada salida con la entrada
    válida más cercana en el tiempo) y registra el vínculo 1:1 en
    `transfer_links` con tipo='auto'. Devuelve cuántas parejas creó.
    """
    from datetime import date, timedelta

    conciliados = _conciliados_ids(conn)
    movs = [m for m in _movs_transferencia(conn) if m["id"] not in conciliados]

    salidas = [m for m in movs if float(m["importe"]) < 0]
    entradas = [m for m in movs if float(m["importe"]) > 0]

    def _d(s: str) -> date | None:
        try:
            return date.fromisoformat((s or "")[:10])
        except ValueError:
            return None

    # Las entradas se consumen una sola vez.
    usadas: set[int] = set()
    parejas: list[tuple[int, int]] = []

    # Procesamos salidas en orden cronológico para un emparejado estable.
    for s in sorted(salidas, key=lambda m: (m["fecha_operacion"], m["id"])):
        fs = _d(s["fecha_operacion"])
        if fs is None:
            continue
        objetivo = round(abs(float(s["importe"])), 2)
        mejor, mejor_dt = None, None
        for e in entradas:
            if e["id"] in usadas:
                continue
            if e["cuenta_id"] == s["cuenta_id"]:
                continue
            if abs(round(float(e["importe"]), 2) - objetivo) > TOL:
                continue
            fe = _d(e["fecha_operacion"])
            if fe is None:
                continue
            dt = (fe - fs).days
            if dt < 0 or dt > VENTANA_DIAS:
                continue
            # La entrada válida temporalmente más próxima a la salida.
            if mejor is None or dt < mejor_dt or (dt == mejor_dt and e["id"] < mejor["id"]):
                mejor, mejor_dt = e, dt
        if mejor is not None:
            usadas.add(mejor["id"])
            parejas.append((s["id"], mejor["id"]))

    for salida_id, entrada_id in parejas:
        conn.execute(
            "INSERT INTO transfer_links (tx_id, contraparte_id, tipo) "
            "VALUES (?, ?, 'auto') ON CONFLICT (tx_id, contraparte_id) DO NOTHING",
            (salida_id, entrada_id),
        )
    conn.commit()
    return {"ok": True, "emparejados": len(parejas)}


def cargar_traspasos(conn: sqlite3.Connection) -> dict:
    """Datos del modal de auditoría de traspasos, PRE-AGRUPADOS por vínculo.

    Devuelve:
      - parejas: lista de {salida, entrada, link_id, tipo}, ordenada por fecha.
      - huerfanos: movimientos «Entre cuentas» sin vínculo (a revisar a mano).
      - resumen: nº parejas, nº huérfanos y balance neto de los huérfanos.
    """
    movs = _movs_transferencia(conn)
    by_id = {m["id"]: m for m in movs}

    # Vínculos que afecten a movimientos de transferencia (ambos extremos).
    links = conn.execute(
        "SELECT id, tx_id, contraparte_id, tipo FROM transfer_links "
        "ORDER BY id ASC"
    ).fetchall()

    def _mov_dict(r: sqlite3.Row) -> dict:
        return {
            "id": r["id"],
            "fecha": r["fecha_operacion"],
            "concepto": r["concepto"],
            "cuenta": r["cuenta_alias"],
            "cuenta_id": r["cuenta_id"],
            "owner": r["owner_display"],
            "banco_color": r["banco_color"],
            "banco_initial": r["banco_initial"],
            "importe": round(float(r["importe"]), 2),
        }

    vinculados: set[int] = set()
    parejas: list[dict] = []
    for lk in links:
        a, b = by_id.get(lk["tx_id"]), by_id.get(lk["contraparte_id"])
        if not a or not b:
            continue  # algún extremo no es transferencia (no aplica a este modal)
        # Salida = la negativa; entrada = la positiva.
        salida, entrada = (a, b) if float(a["importe"]) < 0 else (b, a)
        parejas.append({
            "link_id": lk["id"],
            "tipo": lk["tipo"],
            "salida": _mov_dict(salida),
            "entrada": _mov_dict(entrada),
            "fecha_orden": salida["fecha_operacion"],
        })
        vinculados.add(lk["tx_id"])
        vinculados.add(lk["contraparte_id"])

    parejas.sort(key=lambda p: p["fecha_orden"], reverse=True)

    huerfanos = [_mov_dict(m) for m in movs if m["id"] not in vinculados]
    huerfanos.sort(key=lambda m: (m["fecha"], m["id"]), reverse=True)
    balance_huerf = round(sum(h["importe"] for h in huerfanos), 2)

    # Sugerencias proactivas (fuzzy): a cada huérfano le buscamos su pareja ideal
    # entre los demás huérfanos.
    _sugerir_parejas(huerfanos)

    return {
        "parejas": parejas,
        "huerfanos": huerfanos,
        "resumen": {
            "n_parejas": len(parejas),
            "n_huerfanos": len(huerfanos),
            "balance_huerfanos": balance_huerf,
        },
    }


def detectar_duplicados(conn: sqlite3.Connection) -> list[dict]:
    """Detecta duplicados de importación con criterio CONSERVADOR (anti falsos
    positivos, tras el incidente del par de +10 €).

    Un grupo es candidato a duplicado SOLO si comparte las 5 señales:
      cuenta + fecha + importe + saldo_post + concepto normalizado (raíz).
    Y, regla de oro extra para TRANSFERENCIAS internas: además exige que el MES
    de ese movimiento tenga descuadre (balance ≠ 0). Si el mes de traspasos ya
    cuadra a 0, esos movimientos NO se tocan aunque compartan saldo_post (eran
    transferencias reales con saldo repetido por una rareza del importador).

    Devuelve grupos {cuenta, fecha, importe, n, ids, es_transferencia, mes_cuadra}.
    Solo lista los que se consideran borrables con seguridad.
    """
    import re as _re

    def _norm(concepto: str) -> str:
        # Raíz del concepto: minúsculas, sin acentos básicos, primeras 3 palabras.
        s = (concepto or "").lower()
        s = _re.sub(r"[·\-_*]", " ", s)
        s = _re.sub(r"\s+", " ", s).strip()
        return " ".join(s.split()[:3])

    sub, top = _transfer_ids(conn)
    transfer_ids = set(sub) | set(top)

    rows = conn.execute(
        """
        SELECT id, cuenta_id, fecha_operacion, importe, saldo_post, concepto,
               tag_id, subtag_id, substr(fecha_operacion, 1, 7) AS ym
        FROM transactions
        WHERE saldo_post IS NOT NULL AND COALESCE(tiene_hijos, 0) = 0
        ORDER BY id
        """
    ).fetchall()

    # Agrupar por las 5 señales (incluida la raíz del concepto).
    from collections import defaultdict
    grupos = defaultdict(list)
    for r in rows:
        clave = (r["cuenta_id"], r["fecha_operacion"], round(float(r["importe"]), 2),
                 round(float(r["saldo_post"]), 2), _norm(r["concepto"]))
        grupos[clave].append(r)

    # Balance mensual de transferencias internas (para la regla de oro). Se
    # calcula con TODOS los traspasos del mes (con o sin saldo_post), si no el
    # balance saldría falseado y marcaría como duplicados traspasos reales.
    bal_mes_transfer = defaultdict(float)
    if transfer_ids:
        tclause, tparams = _transfer_clause(conn)
        for r in conn.execute(
            f"SELECT substr(fecha_operacion,1,7) ym, importe FROM transactions "
            f"WHERE {tclause} AND COALESCE(tiene_hijos,0)=0", tparams
        ):
            bal_mes_transfer[r["ym"]] += float(r["importe"])

    out = []
    for (cta, fecha, imp, _sp, _c), filas in grupos.items():
        if len(filas) < 2:
            continue
        es_transfer = any(f["tag_id"] in transfer_ids or f["subtag_id"] in transfer_ids for f in filas)
        ym = filas[0]["ym"]
        mes_cuadra = es_transfer and abs(bal_mes_transfer.get(ym, 0.0)) < TOL
        # Regla de oro: si es transferencia y el mes ya cuadra, NO es duplicado real.
        if mes_cuadra:
            continue
        out.append({
            "cuenta_id": cta, "fecha": fecha, "importe": imp,
            "n": len(filas), "ids": [f["id"] for f in filas],
            "borrar_ids": [f["id"] for f in filas][1:],   # conserva el 1º (id menor)
            "es_transferencia": es_transfer,
        })
    out.sort(key=lambda g: -abs(g["importe"]))
    return out


TOL_SUGERENCIA = 0.02   # diferencia máxima de importe para sugerir (céntimos)
VENTANA_SUGERENCIA = 4   # ± días


def _sugerir_parejas(huerfanos: list[dict]) -> None:
    """Empareja proactivamente huérfanos (fuzzy) y anota en cada uno su mejor
    candidato en la clave `sugerencia`. Criterios: signo opuesto, importe igual
    (± TOL_SUGERENCIA), cuentas distintas y fecha dentro de ± VENTANA_SUGERENCIA
    días. Cada candidato se sugiere una sola vez (emparejamiento estable)."""
    from datetime import date as _date

    def _d(s):
        try:
            return _date.fromisoformat((s or "")[:10])
        except ValueError:
            return None

    salidas = [h for h in huerfanos if h["importe"] < 0]
    entradas = [h for h in huerfanos if h["importe"] > 0]
    usadas: set[int] = set()

    # Procesamos por importe descendente: priorizamos casar los traspasos grandes.
    for s in sorted(salidas, key=lambda x: (x["fecha"], -abs(x["importe"]))):
        fs = _d(s["fecha"])
        objetivo = round(abs(s["importe"]), 2)
        if fs is None:
            continue
        mejor, mejor_dt = None, None
        for e in entradas:
            if e["id"] in usadas:
                continue
            if e.get("cuenta_id") == s.get("cuenta_id"):
                continue
            if abs(round(e["importe"], 2) - objetivo) > TOL_SUGERENCIA:
                continue
            fe = _d(e["fecha"])
            if fe is None:
                continue
            dt = abs((fe - fs).days)
            if dt > VENTANA_SUGERENCIA:
                continue
            if mejor is None or dt < mejor_dt:
                mejor, mejor_dt = e, dt
        if mejor is not None:
            usadas.add(mejor["id"])
            # Anotamos la sugerencia en AMBOS extremos (la salida y la entrada).
            s["sugerencia"] = {"id": mejor["id"], "concepto": mejor["concepto"],
                               "importe": mejor["importe"], "cuenta": mejor["cuenta"],
                               "salida_id": s["id"], "entrada_id": mejor["id"]}
            mejor["sugerencia"] = {"id": s["id"], "concepto": s["concepto"],
                                   "importe": s["importe"], "cuenta": s["cuenta"],
                                   "salida_id": s["id"], "entrada_id": mejor["id"]}


def desvincular(conn: sqlite3.Connection, link_id: int) -> dict:
    """Deshace una pareja (los dos movimientos vuelven a huérfanos)."""
    conn.execute("DELETE FROM transfer_links WHERE id = ?", (link_id,))
    conn.commit()
    return {"ok": True}


def get_or_create_cuenta_tecnica(conn: sqlite3.Connection) -> int:
    """Devuelve el id de la cuenta técnica de ajustes; la crea si no existe.
    Vive aislada (owner Conjunto / banco 'Otro') para no tocar saldos reales."""
    row = conn.execute(
        "SELECT id FROM cuentas WHERE notas = ? OR alias = ? LIMIT 1",
        (CUENTA_TECNICA_MARCA, CUENTA_TECNICA_ALIAS),
    ).fetchone()
    if row:
        return row["id"]

    owner = conn.execute(
        "SELECT id FROM owners ORDER BY (code = 'CONJUNTO') DESC, id LIMIT 1"
    ).fetchone()
    banco = conn.execute(
        "SELECT id FROM bancos ORDER BY (code = 'OTRO') DESC, id LIMIT 1"
    ).fetchone()

    cur = conn.execute(
        """
        INSERT INTO cuentas (alias, owner_id, banco_id, tipo, saldo_inicial,
                             estado, notas)
        VALUES (?, ?, ?, 'corriente', 0, 'activa', ?)
        """,
        (CUENTA_TECNICA_ALIAS, owner["id"], banco["id"], CUENTA_TECNICA_MARCA),
    )
    return cur.lastrowid
