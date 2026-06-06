"""Forecast = Presupuesto Dinámico.

Para cada tag, el usuario define un presupuesto mensual (12 valores/año).
Se compara contra el real (sumas agregadas de transactions por tag y mes).

Estructura de datos devuelta a la plantilla:

    {
      'year': 2026,
      'meses': ['Ene', ..., 'Dic'],
      'mes_actual': 5 | None,
      'ingresos': {
          'rows': [{tag_id, code, display_name, color, es_ingreso,
                    monthly_budget[12], monthly_real[12],
                    budget_total, real_total, pct_anio}],
          'totales_mes': [12], 'budget_totales_mes': [12],
          'total_anio', 'budget_total_anio'
      },
      'gastos':  { … mismo shape … },
      'balance': {'real_mes': [12], 'budget_mes': [12],
                  'real_anio', 'budget_anio'}
    }

El cliente decide qué renderizar (dashboard o editar) según ?modo=.
"""
from __future__ import annotations

import sqlite3
from datetime import date


MESES_ES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun",
            "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]


def get_budgets_anio(conn: sqlite3.Connection, year: int) -> dict[int, dict[int, float]]:
    """Devuelve {tag_id: {month(1-12): amount}}."""
    rows = conn.execute(
        "SELECT tag_id, month, amount FROM budgets WHERE year = ?",
        (year,),
    ).fetchall()
    out: dict[int, dict[int, float]] = {}
    for r in rows:
        out.setdefault(r["tag_id"], {})[int(r["month"])] = float(r["amount"])
    return out


def get_real_anio(conn: sqlite3.Connection, year: int) -> dict:
    """Devuelve dos diccionarios:
        by_tag:    {tag_id (parent): {month: {ingreso, gasto}}}
        by_subtag: {subtag_id:       {month: {ingreso, gasto}}}

    Para cada transacción con `tag_id` y `subtag_id` set, contribuye a AMBOS
    diccionarios. Esto permite agregar correctamente parents (que contienen
    todo) y subtags (que contienen su parte específica), sin mezclar.
    """
    by_tag: dict[int, dict[int, dict]] = {}
    by_subtag: dict[int, dict[int, dict]] = {}

    # Por tag_id (parent — incluye también movimientos sin subtag). EXCLUIMOS los
    # movimientos cuyo subtag es de transferencia interna (p. ej. «Entre cuentas»):
    # no deben sumar al total del tag padre (Ingreso) e inflar los ingresos reales.
    # Esos traspasos se ven aparte, como subtag neto y en la fila de neteo.
    rows = conn.execute(
        """
        SELECT
            tag_id AS id,
            CAST(substr(fecha_operacion, 6, 2) AS INTEGER) AS month,
            COALESCE(SUM(CASE WHEN importe > 0 THEN importe END), 0)  AS ingreso,
            COALESCE(SUM(CASE WHEN importe < 0 THEN -importe END), 0) AS gasto
        FROM transactions
        WHERE substr(fecha_operacion, 1, 4) = ? AND tag_id IS NOT NULL
          AND COALESCE(tiene_hijos, 0) = 0
          AND (subtag_id IS NULL OR subtag_id NOT IN
               (SELECT id FROM tags WHERE es_transferencia = 1))
        GROUP BY tag_id, month
        """,
        (f"{year:04d}",),
    ).fetchall()
    for r in rows:
        by_tag.setdefault(r["id"], {})[int(r["month"])] = {
            "ingreso": float(r["ingreso"] or 0),
            "gasto": float(r["gasto"] or 0),
        }

    # Por subtag_id (subtag — sólo movimientos con subtag asignado)
    rows = conn.execute(
        """
        SELECT
            subtag_id AS id,
            CAST(substr(fecha_operacion, 6, 2) AS INTEGER) AS month,
            COALESCE(SUM(CASE WHEN importe > 0 THEN importe END), 0)  AS ingreso,
            COALESCE(SUM(CASE WHEN importe < 0 THEN -importe END), 0) AS gasto
        FROM transactions
        WHERE substr(fecha_operacion, 1, 4) = ? AND subtag_id IS NOT NULL
          AND COALESCE(tiene_hijos, 0) = 0
        GROUP BY subtag_id, month
        """,
        (f"{year:04d}",),
    ).fetchall()
    for r in rows:
        by_subtag.setdefault(r["id"], {})[int(r["month"])] = {
            "ingreso": float(r["ingreso"] or 0),
            "gasto": float(r["gasto"] or 0),
        }

    # Imputación flexible cross-month (devengo): los cargos de gastos con ventana
    # flexible que caen en la "zona de adelanto" (día >= dia_inicio_ventana) se
    # mueven al mes SIGUIENTE, que es el que realmente cubren (p. ej. el alquiler
    # del 29/04 cubre mayo). Corrección quirúrgica sobre los agregados ya hechos.
    _aplicar_ventanas_flexibles(conn, year, by_tag, by_subtag)

    return {"by_tag": by_tag, "by_subtag": by_subtag}


def _aplicar_ventanas_flexibles(conn: sqlite3.Connection, year: int,
                                by_tag: dict, by_subtag: dict) -> None:
    """Mueve por DEVENGO los importes de gastos con ventana flexible: un cargo
    cuyo día >= dia_inicio_ventana cubre el mes siguiente, así que su importe pasa
    del mes natural N al N+1 (dentro del año; diciembre se deja sin cruzar año)."""
    gps = conn.execute(
        "SELECT DISTINCT tag_id, subtag_id, dia_inicio_ventana "
        "FROM gastos_programados "
        "WHERE activo = 1 AND dia_inicio_ventana IS NOT NULL AND tag_id IS NOT NULL"
    ).fetchall()
    if not gps:
        return

    def _mover(dic: dict, _id: int, mes_origen: int, ingreso: float, gasto: float):
        if _id is None or mes_origen >= 12:
            return
        org = dic.get(_id, {}).get(mes_origen)
        if not org:
            return
        org["ingreso"] = round(org["ingreso"] - ingreso, 2)
        org["gasto"] = round(org["gasto"] - gasto, 2)
        dst = dic.setdefault(_id, {}).setdefault(mes_origen + 1,
                                                 {"ingreso": 0.0, "gasto": 0.0})
        dst["ingreso"] = round(dst["ingreso"] + ingreso, 2)
        dst["gasto"] = round(dst["gasto"] + gasto, 2)

    for gp in gps:
        tag_id, subtag_id, ini = gp["tag_id"], gp["subtag_id"], gp["dia_inicio_ventana"]
        # Importes en la zona de adelanto (día >= ini), por mes natural, para el
        # tag (y subtag si lo tiene). Mes < 12 (diciembre no cruza de año aquí).
        cond_sub = "AND subtag_id = ?" if subtag_id else ""
        params = [f"{year:04d}", tag_id]
        if subtag_id:
            params.append(subtag_id)
        params.append(int(ini))
        rows = conn.execute(
            f"""
            SELECT CAST(substr(fecha_operacion, 6, 2) AS INTEGER) AS month,
                   COALESCE(SUM(CASE WHEN importe > 0 THEN importe END), 0)  AS ingreso,
                   COALESCE(SUM(CASE WHEN importe < 0 THEN -importe END), 0) AS gasto
            FROM transactions
            WHERE substr(fecha_operacion, 1, 4) = ? AND tag_id = ? {cond_sub}
              AND COALESCE(tiene_hijos, 0) = 0
              AND CAST(substr(fecha_operacion, 9, 2) AS INTEGER) >= ?
            GROUP BY month
            """,
            params,
        ).fetchall()
        for r in rows:
            m = int(r["month"])
            ing, gas = float(r["ingreso"] or 0), float(r["gasto"] or 0)
            _mover(by_tag, tag_id, m, ing, gas)
            if subtag_id:
                _mover(by_subtag, subtag_id, m, ing, gas)


def get_resumen_anio(conn: sqlite3.Connection, year: int, mes: int | None = None) -> dict:
    """Memoization por (year, mes) dentro del request (flask.g).

    `get_resumen_anio` es pesado y se invoca varias veces por petición (p. ej. el
    dashboard de Cuentas lo pide para el año actual y el anterior, y desde varios
    KPIs). Cacheamos el resultado en `flask.g` para no reconstruir la misma matriz
    2-3 veces. Fuera de un contexto de aplicación (scripts/tests) se calcula
    siempre sin caché.
    """
    try:
        from flask import g, has_app_context
        if has_app_context():
            cache = getattr(g, "_fc_resumen_cache", None)
            if cache is None:
                cache = {}
                g._fc_resumen_cache = cache
            key = (year, mes)
            if key not in cache:
                cache[key] = _compute_resumen_anio(conn, year, mes)
            return cache[key]
    except Exception:
        pass
    return _compute_resumen_anio(conn, year, mes)


def _compute_resumen_anio(conn: sqlite3.Connection, year: int, mes: int | None = None) -> dict:
    """Construye la estructura completa de Forecast para un año.

    `mes` (1-12 o None): mes seleccionado en el filtro global. Determina sobre
    qué mes se calcula el mini-panel (donut de gastos + tasa de ahorro) y se
    resalta en la matriz. Si es None se usa el mes en curso (o el último con datos).

    Reglas:
    - Sólo tags visibles (is_visible=1) aparecen en Forecast.
    - Un tag entra en bloque "Ingresos" si es_ingreso=1.
    - Un tag entra en bloque "Gastos"   si es_gasto=1.
    - Un tag con AMBOS flags aparece en ambos bloques (caso Ocio con
      devoluciones de amigos: gastas 20€ y te devuelven 5€).
    - Las filas se ordenan jerárquicamente: parent encima de sus subtags.
    - Los SUBTOTALES suman SOLO parents (los subtags ya están contabilizados
      dentro del parent — evitamos doble conteo).
    """
    tags = conn.execute(
        "SELECT id, code, display_name, color, parent_id, es_ingreso, es_gasto, "
        "es_transferencia FROM tags WHERE is_visible = 1 "
        "ORDER BY display_name ASC"
    ).fetchall()

    budgets = get_budgets_anio(conn, year)
    reales = get_real_anio(conn, year)
    by_tag = reales["by_tag"]
    by_subtag = reales["by_subtag"]

    # Retos: inyectar cuotas mensuales en previsto + compensaciones de completados
    from src.retos import retos_aportaciones_mensuales
    retos_data = retos_aportaciones_mensuales(conn, year)
    previsto_extra = dict(retos_data["previsto_extra"])  # mutable copy
    compensaciones = retos_data["compensaciones"]

    # Deudas activas: inyectar la cuota mensual en el Previsto del tag padre
    # (subtag vacío a propósito) durante los meses de amortización.
    from src.deudas import deudas_previsiones_mensuales
    for key, importe in deudas_previsiones_mensuales(conn, year).items():
        previsto_extra[key] = previsto_extra.get(key, 0) + importe

    # Gastos programados: alquileres, suministros fijos, ingresos recurrentes…
    from src.gastos_programados import aportaciones_mensuales as gp_aportaciones
    gp_data = gp_aportaciones(conn, year)
    # Para gastos: sumamos a previsto_extra (mismo flujo que retos)
    for key, importe in gp_data["gastos"].items():
        previsto_extra[key] = previsto_extra.get(key, 0) + importe
    # Para ingresos recurrentes guardamos aparte para sumar en el bucle de ingresos
    previsto_ingreso_extra = gp_data["ingresos"]

    def _build_row(t, real_key: str) -> dict:
        """real_key: 'ingreso' o 'gasto'."""
        tag_id = t["id"]
        tag_budgets = budgets.get(tag_id, {})
        # Para parents: aggregations vienen de by_tag (tag_id en transactions).
        # Para subtags:                              de by_subtag (subtag_id).
        is_subtag = t["parent_id"] is not None
        src = by_subtag if is_subtag else by_tag
        tag_reales = src.get(tag_id, {})

        monthly_budget = [float(tag_budgets.get(m, 0)) for m in range(1, 13)]
        # Inyectar cuotas de retos activos + gastos programados en el previsto.
        # Para parents: buscar con (tag_id, None, m)
        # Para subtags: buscar con (parent_id, tag_id, m)
        # IMPORTANTE: si existe GP/Reto para ese mes, REEMPLAZA el manual
        # (el GP es la fuente "oficial" recurrente; el manual queda como
        # fallback para meses sin GP). Evita doble conteo cuando el usuario
        # define ambos para la misma celda.
        if is_subtag:
            key_lookup = (t["parent_id"], tag_id)
        else:
            key_lookup = (tag_id, None)
        for m in range(1, 13):
            if real_key == "ingreso":
                extra = previsto_ingreso_extra.get((key_lookup[0], key_lookup[1], m), 0)
            else:
                extra = previsto_extra.get((key_lookup[0], key_lookup[1], m), 0)
            if extra > 0:
                monthly_budget[m - 1] = extra  # GP/Reto sobrescribe

        # Real por mes, con NETEO según el tipo de tag:
        #  · Transferencias («Entre cuentas»): mostramos el SALDO NETO
        #    (ingreso − gasto). Si cuadra → 0; si no, el descuadre. Así la fila no
        #    infla la tabla con el bruto de los traspasos (11K/9K).
        #  · Categorías de GASTO: restamos los ingresos internos del mismo tag
        #    (reembolsos, Bizums de amigos, devoluciones) → gasto NETO real.
        #  · Ingresos puros: el ingreso tal cual.
        if t["es_transferencia"]:
            monthly_real = [round(tag_reales.get(m, {}).get("ingreso", 0.0)
                                  - tag_reales.get(m, {}).get("gasto", 0.0), 2)
                            for m in range(1, 13)]
        elif real_key == "gasto":
            monthly_real = [round(tag_reales.get(m, {}).get("gasto", 0.0)
                                  - tag_reales.get(m, {}).get("ingreso", 0.0), 2)
                            for m in range(1, 13)]
        else:
            monthly_real = [tag_reales.get(m, {}).get(real_key, 0.0) for m in range(1, 13)]

        # Compensación: si este tag/subtag tiene un reto completado en algún mes,
        # añadir el importe como "ingreso virtual" (solo para tags que aplique).
        # Esto se hace en _build_compensaciones_rows en lugar de aquí, para
        # mostrarlo como una fila separada y transparente.

        budget_total = sum(monthly_budget)
        real_total = sum(monthly_real)
        pct_anio = (real_total / budget_total * 100) if budget_total > 0 else 0.0

        return {
            "tag_id": tag_id,
            "code": t["code"],
            "display_name": t["display_name"],
            "color": t["color"],
            "parent_id": t["parent_id"],
            "is_subtag": is_subtag,
            "es_ingreso": bool(t["es_ingreso"]),
            "es_gasto": bool(t["es_gasto"]),
            "es_transferencia": bool(t["es_transferencia"]),
            "monthly_budget": monthly_budget,
            "monthly_real": monthly_real,
            "budget_total": budget_total,
            "real_total": real_total,
            "pct_anio": pct_anio,
        }

    # ----- Construir bloques con tags que tienen cada flag -----
    # INGRESOS: tags de ingreso (incl. el subtag «Entre cuentas», que se muestra
    # con su NETO para detectar descuadres). El subtotal solo suma PADRES, y el
    # padre ya NO incluye los traspasos (excluidos en get_real_anio), así que el
    # total de ingresos queda limpio sin que desaparezca el subtag.
    # GASTOS: tags de gasto, EXCEPTO los de transferencia interna (su saldo neto
    # se ve en la fila de neteo, no como categoría de gasto).
    ingresos_tags = [t for t in tags if t["es_ingreso"]]
    gastos_tags = [t for t in tags if t["es_gasto"] and not t["es_transferencia"]]

    ingresos_rows_raw = [_build_row(t, "ingreso") for t in ingresos_tags]
    gastos_rows_raw = [_build_row(t, "gasto") for t in gastos_tags]

    # Rollup: el Previsto de cada tag PADRE pasa a ser, mes a mes, su importe
    # directo + la suma de sus subtags. (El Real ya agrega los subtags vía
    # tag_id en transactions, así que solo hace falta consolidar el presupuesto.)
    _rollup_previsto_subtags(ingresos_rows_raw)
    _rollup_previsto_subtags(gastos_rows_raw)

    # ----- Ordenar jerárquicamente: parent → sus subtags (alfabético) -----
    def _sort_hierarchical(rows: list[dict]) -> list[dict]:
        parents = [r for r in rows if not r["is_subtag"]]
        subtags_by_parent: dict[int, list[dict]] = {}
        for r in rows:
            if r["is_subtag"]:
                subtags_by_parent.setdefault(r["parent_id"], []).append(r)
        # Parents alfabéticos (también podríamos ordenar por real_total DESC)
        parents.sort(key=lambda r: r["display_name"].lower())
        out: list[dict] = []
        for p in parents:
            out.append(p)
            subs = subtags_by_parent.get(p["tag_id"], [])
            subs.sort(key=lambda r: r["display_name"].lower())
            out.extend(subs)
        # Subtags huérfanos (su parent NO está en este bloque) NO se muestran:
        # son subtags cruzados (p. ej. «Entre cuentas», «Alba - Franco» cuelgan de
        # «Ingreso» pero están marcados es_gasto). Colgaban al final con sangría y
        # parecían hijos del último padre (Transporte), lo cual confunde. Su importe
        # no entra en el subtotal (sólo suman parents), y el descuadre de traspasos
        # ya se ve en la fila «Transferencias internas (neteo)». Por eso se omiten.
        return out

    ingresos_rows = _sort_hierarchical(ingresos_rows_raw)
    gastos_rows = _sort_hierarchical(gastos_rows_raw)

    def _bloque(rows: list[dict]) -> dict:
        """Totales por mes: SOLO parents NO-transferencia (los subtags ya están
        incluidos en el parent vía tag_id). Las transferencias internas se
        netean aparte y NO cuentan en los subtotales reales."""
        parents = [r for r in rows if not r["is_subtag"] and not r.get("es_transferencia")]
        totales_mes = [sum(r["monthly_real"][m] for r in parents) for m in range(12)]
        budget_mes = [sum(r["monthly_budget"][m] for r in parents) for m in range(12)]
        return {
            "rows": rows,
            "totales_mes": totales_mes,
            "budget_totales_mes": budget_mes,
            "total_anio": sum(totales_mes),
            "budget_total_anio": sum(budget_mes),
        }

    ingresos_bloque = _bloque(ingresos_rows)
    gastos_bloque = _bloque(gastos_rows)

    balance_real_mes = [
        ingresos_bloque["totales_mes"][m] - gastos_bloque["totales_mes"][m]
        for m in range(12)
    ]
    balance_budget_mes = [
        ingresos_bloque["budget_totales_mes"][m] - gastos_bloque["budget_totales_mes"][m]
        for m in range(12)
    ]

    # ----- Control de transferencias internas (prueba del cero) -----
    # Balance del mes = ingresos de tránsito − gastos de tránsito. Debe ser 0
    # si cada traspaso tiene su contrapartida tageada. Si no, hay descuadre.
    transfer_tags = [t for t in tags if t["es_transferencia"]]
    transfer_balance_mes = [0.0] * 12
    transfer_ing_mes = [0.0] * 12
    transfer_gas_mes = [0.0] * 12
    for t in transfer_tags:
        src = by_subtag if t["parent_id"] is not None else by_tag
        data_t = src.get(t["id"], {})
        for m in range(1, 13):
            cell = data_t.get(m, {})
            ing = float(cell.get("ingreso", 0) or 0)
            gas = float(cell.get("gasto", 0) or 0)
            transfer_ing_mes[m - 1] += ing
            transfer_gas_mes[m - 1] += gas
            transfer_balance_mes[m - 1] += ing - gas
    transferencias = {
        "balance_mes": transfer_balance_mes,
        "ingresos_mes": transfer_ing_mes,
        "gastos_mes": transfer_gas_mes,
        "balance_anio": sum(transfer_balance_mes),
        # Descuadre si el balance anual se aleja de 0 (tolerancia 1 céntimo).
        "descuadre_mes": [abs(b) >= 0.01 for b in transfer_balance_mes],
        "descuadre_anio": abs(sum(transfer_balance_mes)) >= 0.01,
        "hay_transferencias": bool(transfer_tags),
    }

    hoy = date.today()
    mes_actual = hoy.month if hoy.year == year else None

    # Construir filas virtuales de compensación de retos completados.
    # Aparecen en el bloque INGRESOS con marca visual.
    compensaciones_rows = _build_compensaciones_rows(compensaciones)
    if compensaciones_rows:
        ingresos_bloque["rows"].extend(compensaciones_rows)
        # Sumamos las compensaciones a los totales del bloque ingresos
        for comp in compensaciones_rows:
            for m in range(12):
                ingresos_bloque["totales_mes"][m] += comp["monthly_real"][m]
            ingresos_bloque["total_anio"] += comp["real_total"]

        # Re-calculamos balance con las compensaciones añadidas
        balance_real_mes = [
            ingresos_bloque["totales_mes"][m] - gastos_bloque["totales_mes"][m]
            for m in range(12)
        ]

    # ----- KPI: Beneficio Neto Mensual (flujo de caja limpio mes a mes) -----
    # Pasado y mes actual: REAL  (ingresos reales − gastos reales).
    # Meses futuros:       PREVISTO (ingresos previstos − gastos previstos), que
    # ya incluye las cuotas de deudas y los gastos fijos recurrentes inyectados
    # en el presupuesto. Las transferencias internas (neteo) NO entran porque ya
    # se excluyeron de los subtotales reales y previstos.
    beneficio_mes: list[float] = []
    beneficio_es_real: list[bool] = []
    for i in range(12):
        if year < hoy.year:
            usar_real = True
        elif year > hoy.year:
            usar_real = False
        else:
            usar_real = mes_actual is not None and i <= mes_actual - 1
        beneficio_es_real.append(usar_real)
        valor = balance_real_mes[i] if usar_real else balance_budget_mes[i]
        beneficio_mes.append(round(valor, 2))
    beneficio = {
        "mes": beneficio_mes,
        "es_real": beneficio_es_real,
        "anio": round(sum(beneficio_mes), 2),
    }
    # nº de meses (1-based) que son REALES en este año: el drill-down decide con
    # esto si una celda abre movimientos reales (≤) o previsiones (>).
    if year < hoy.year:
        real_hasta = 12
    elif year > hoy.year:
        real_hasta = 0
    else:
        real_hasta = mes_actual or 0

    # ----- KPI: saldo real acumulado + saldo previsto proyectado -----
    # Solo tiene sentido anclarlo al "ahora" en el año en curso.
    # Pendiente neto del MES VIGENTE = ingresos aún por entrar − gastos aún por
    # salir (lo presupuestado que todavía no ha impactado en el banco). Misma
    # lógica Pagado/Pendiente de la Tesorería; sólo cuenta lo no realizado.
    pendiente_neto_actual = 0.0
    if year == hoy.year and mes_actual:
        mi = mes_actual - 1
        ing_pend = max(
            ingresos_bloque["budget_totales_mes"][mi] - ingresos_bloque["totales_mes"][mi], 0.0)
        gas_pend = max(
            gastos_bloque["budget_totales_mes"][mi] - gastos_bloque["totales_mes"][mi], 0.0)
        pendiente_neto_actual = ing_pend - gas_pend
    saldos = _series_saldos(conn, year, balance_real_mes, balance_budget_mes,
                            pendiente_neto_actual)

    # ----- Mini-panel: donut de gastos del mes + tasa de ahorro -----
    # Mes del panel = el seleccionado en el filtro, o el actual, o el último con
    # gasto registrado (para que el donut nunca salga vacío sin motivo).
    panel_mes = mes if mes else mes_actual
    if not panel_mes:
        meses_con_gasto = [
            m for m in range(1, 13)
            if gastos_bloque["totales_mes"][m - 1] > 0
        ]
        panel_mes = meses_con_gasto[-1] if meses_con_gasto else None

    panel = {"disponible": False}
    if panel_mes:
        mi = panel_mes - 1
        segmentos = []
        for r in gastos_rows:
            if r["is_subtag"] or r.get("es_transferencia"):
                continue
            amt = r["monthly_real"][mi]
            if amt and amt > 0:
                segmentos.append({"tag_id": r["tag_id"], "name": r["display_name"],
                                  "color": r["color"], "amount": amt})
        segmentos.sort(key=lambda x: -x["amount"])
        total_g = sum(s["amount"] for s in segmentos)
        acc = 0.0
        stops = []
        for s in segmentos:
            s["pct"] = (s["amount"] / total_g * 100) if total_g > 0 else 0.0
            ini_pct = acc
            acc += s["pct"]
            stops.append(f'{s["color"]} {ini_pct:.2f}% {acc:.2f}%')
        conic = "conic-gradient(" + ", ".join(stops) + ")" if stops else "conic-gradient(#e2e8f0 0 100%)"
        ing_mes = ingresos_bloque["totales_mes"][mi]
        gas_mes = gastos_bloque["totales_mes"][mi]
        ing_prev = ingresos_bloque["budget_totales_mes"][mi]
        gas_prev = gastos_bloque["budget_totales_mes"][mi]
        tasa = ((ing_mes - gas_mes) / ing_mes * 100) if ing_mes > 0 else 0.0
        panel = {
            "disponible": True,
            "mes_nombre": MESES_ES[mi],
            "segmentos": segmentos,
            "conic": conic,
            "total_gastos": total_g,
            "ingresos": ing_mes,
            "gastos": gas_mes,
            # Previsto del mes (presupuesto) → para las barras Real vs Previsto.
            # El "pendiente" es lo que falta para llegar al previsto (si es > real).
            "ingresos_prev": ing_prev,
            "gastos_prev": gas_prev,
            "ingresos_pendiente": max(ing_prev - ing_mes, 0),
            "gastos_pendiente": max(gas_prev - gas_mes, 0),
            "ahorro": ing_mes - gas_mes,
            "tasa_ahorro": tasa,
        }

    return {
        "year": year,
        "meses": MESES_ES,
        "mes_actual": mes_actual,
        "mes_sel": mes,
        "panel_mes": panel_mes,
        "ingresos": ingresos_bloque,
        "gastos": gastos_bloque,
        "balance": {
            "real_mes": balance_real_mes,
            "budget_mes": balance_budget_mes,
            "real_anio": sum(balance_real_mes),
            "budget_anio": sum(balance_budget_mes),
        },
        "transferencias": transferencias,
        "beneficio": beneficio,
        "real_hasta": real_hasta,
        "saldos": saldos,
        "panel": panel,
    }


def _saldo_liquido_actual(conn: sqlite3.Connection) -> float:
    """Saldo Total Consolidado: el dinero real disponible HOY en todas las
    cuentas líquidas (corriente + ahorro), EXCLUYENDO la cuenta técnica de
    ajustes (no es dinero real). Es la misma cifra que muestra el dashboard de
    Cuentas/Inicio → la única verdad financiera a la que anclamos el Forecast."""
    from src import cuentas as cuentas_mod
    from src import tesoreria_kpis as kpis_mod
    cuentas = [c for c in cuentas_mod.listar_cuentas(conn)
               if c.tipo in ("corriente", "ahorro")]
    return kpis_mod.saldo_consolidado(conn, cuentas)


def _series_saldos(
    conn: sqlite3.Connection,
    year: int,
    real_mes: list[float],
    budget_mes: list[float],
    pendiente_neto_actual: float = 0.0,
) -> dict:
    """Serie de saldo acumulado para el año, ANCLADA a la realidad del banco.

    Reglas (Pasado / Presente / Futuro):

    - **Ancla de realidad** (mes vigente): `real_acumulado[anchor]` = Saldo Total
      Consolidado de HOY (dinero físico en las cuentas). Punto de partida exacto.

    - **Pasado** (meses cerrados): se reconstruye hacia atrás restando los
      resultados reales de cada mes al ancla (saldo a cierre de cada mes).
      `proyectado` = None (no se predice el pasado).

    - **Presente** (mes vigente): además del ancla real, el `proyectado` de fin de
      mes = Saldo Hoy + Ingresos PENDIENTES − Gastos PENDIENTES del mes. Sólo el
      *pendiente* (lo que aún no ha impactado en el banco), evitando doble conteo
      de lo ya cobrado/pagado este mes.

    - **Futuro** (mes vigente+1 …): efecto dominó puro encadenado:
      `proyectado[N] = proyectado[N-1] + beneficio_neto_previsto[N]`.
      `real_acumulado` = None (aún no existe).

    Solo disponible para el año en curso.
    """
    hoy = date.today()
    if year != hoy.year:
        return {"disponible": False}

    base = _saldo_liquido_actual(conn)   # Saldo Total Consolidado de HOY (verdad).
    anchor = hoy.month - 1               # índice 0-based del mes actual

    # --- Pasado + ancla: saldo acumulado COHERENTE con el beneficio neto -------
    # Ancla = saldo real de HOY. Hacia atrás reconstruimos restando el resultado
    # REAL de cada mes (`real_mes` = ingresos − gastos, YA limpio de traspasos
    # «Entre cuentas»). Así la línea encaja paso a paso con la fila «Beneficio
    # neto mensual» y NO arrastra el dinero ficticio de los traspasos internos.
    real_acumulado: list[float | None] = [None] * 12
    real_acumulado[anchor] = round(base, 2)
    for i in range(anchor - 1, -1, -1):
        real_acumulado[i] = round(real_acumulado[i + 1] - real_mes[i + 1], 2)

    # --- Presente: proyección de fin de mes (sólo pendientes) ---
    proyectado: list[float | None] = [None] * 12
    proyectado[anchor] = round(base + pendiente_neto_actual, 2)

    # --- Futuro: dominó encadenado con el beneficio neto previsto ---
    for i in range(anchor + 1, 12):
        proyectado[i] = round(proyectado[i - 1] + budget_mes[i], 2)

    return {
        "disponible": True,
        "anchor": anchor,
        "base": round(base, 2),
        "fin_anio": proyectado[11] if proyectado[11] is not None else round(base, 2),
        "real_acumulado": real_acumulado,
        "proyectado": proyectado,
    }


def _rollup_previsto_subtags(rows: list[dict]) -> None:
    """Consolida el Previsto: un tag padre con subtags pasa a ser, mes a mes,
    la PURA SUMA de sus subtags (no se le puede presupuestar nada propio: su
    valor se alimenta solo de los subtags). Modifica las filas in-place.

    El Real no se toca (ya agrega los subtags dentro del parent vía tag_id en
    transactions). Marca `tiene_subtags` para que la UI haga la celda del padre
    de solo lectura.
    """
    subs_por_parent: dict[int, list[dict]] = {}
    for r in rows:
        if r["is_subtag"]:
            subs_por_parent.setdefault(r["parent_id"], []).append(r)
    for r in rows:
        if r["is_subtag"]:
            r["tiene_subtags"] = False
            continue
        subs = subs_por_parent.get(r["tag_id"])
        r["tiene_subtags"] = bool(subs)
        if not subs:
            continue
        # Subtags de transferencia interna: su Real ya NO está en el padre (se
        # excluye en get_real_anio vía subtag_id), así que aquí solo evitamos
        # sumar su presupuesto. El Real del padre no se toca.
        no_transfer = [s for s in subs if not s.get("es_transferencia")]
        for m in range(12):
            r["monthly_budget"][m] = sum(s["monthly_budget"][m] for s in no_transfer)
        r["budget_total"] = sum(r["monthly_budget"])
        r["real_total"] = sum(r["monthly_real"])
        r["pct_anio"] = (r["real_total"] / r["budget_total"] * 100) if r["budget_total"] > 0 else 0.0


def _build_compensaciones_rows(compensaciones: list[dict]) -> list[dict]:
    """Crea filas virtuales de 'Ingreso virtual de ahorro' por retos completados.

    Cada compensación es un ingreso virtual en el mes en que se completó el
    reto, para netear el impacto del gasto real (ya que el dinero estaba
    pre-ahorrado).
    """
    rows = []
    for comp in compensaciones:
        monthly_budget = [0.0] * 12
        monthly_real = [0.0] * 12
        monthly_real[comp["month"] - 1] = comp["importe"]
        rows.append({
            "tag_id": -comp["reto_id"],   # id negativo para identificarlo como virtual
            "code": "RETO_COMPENSACION",
            "display_name": f"Compensación: {comp['nombre']}",
            "color": "#10b981",
            "parent_id": None,
            "is_subtag": False,
            "es_ingreso": True,
            "es_gasto": False,
            "is_virtual": True,           # marca para el template
            "monthly_budget": monthly_budget,
            "monthly_real": monthly_real,
            "budget_total": 0.0,
            "real_total": comp["importe"],
            "pct_anio": 0.0,
        })
    return rows


def save_budgets(
    conn: sqlite3.Connection,
    year: int,
    payload: dict[tuple[int, int], float],
) -> dict:
    """UPSERT masivo de presupuestos.

    payload: {(tag_id, month): amount}. Si amount==0 borra la fila (mantiene
    la tabla limpia y permite distinguir 'no presupuestado' de 'presupuestado 0').

    Devuelve {actualizados, borrados}.
    """
    actualizados = 0
    borrados = 0
    for (tag_id, month), amount in payload.items():
        if amount == 0:
            cur = conn.execute(
                "DELETE FROM budgets WHERE tag_id = ? AND year = ? AND month = ?",
                (tag_id, year, month),
            )
            if cur.rowcount:
                borrados += 1
        else:
            conn.execute(
                """
                INSERT INTO budgets (tag_id, year, month, amount)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(tag_id, year, month) DO UPDATE SET amount = excluded.amount
                """,
                (tag_id, year, month, amount),
            )
            actualizados += 1
    conn.commit()
    return {"actualizados": actualizados, "borrados": borrados}


def toggle_tag_es_ingreso(conn: sqlite3.Connection, tag_id: int, es_ingreso: bool) -> None:
    """Cambia la clasificación de un tag (ingreso ↔ gasto)."""
    conn.execute(
        "UPDATE tags SET es_ingreso = ? WHERE id = ?",
        (1 if es_ingreso else 0, tag_id),
    )
    conn.commit()


def years_disponibles(conn: sqlite3.Connection) -> list[int]:
    """Años a mostrar en el selector del Forecast. Calcula dinámicamente:
      - Años con transacciones reales
      - Años con retos (fecha_inicio o fecha_objetivo)
      - Años con gastos programados (rango completo; indefinido = +3 años)
      - Año actual y siguiente siempre incluidos
    """
    years: set[int] = set()

    for r in conn.execute(
        "SELECT DISTINCT substr(fecha_operacion, 1, 4) AS y FROM transactions "
        "WHERE fecha_operacion IS NOT NULL"
    ).fetchall():
        if r["y"]:
            try:
                years.add(int(r["y"]))
            except ValueError:
                pass

    # Retos
    for r in conn.execute(
        "SELECT fecha_inicio, fecha_objetivo FROM retos"
    ).fetchall():
        for f in (r["fecha_inicio"], r["fecha_objetivo"]):
            if f:
                try:
                    years.add(int(f[:4]))
                except ValueError:
                    pass

    # Deudas (rango fecha_inicio → fecha_fin)
    for r in conn.execute("SELECT fecha_inicio, fecha_fin FROM deudas").fetchall():
        for f in (r["fecha_inicio"], r["fecha_fin"]):
            if f:
                try:
                    years.add(int(f[:4]))
                except ValueError:
                    pass

    # Gastos programados (incluye indefinidos = +3 años)
    from src.gastos_programados import years_activos
    years.update(years_activos(conn))

    # Año actual y siguiente siempre
    hoy = date.today().year
    years.add(hoy)
    years.add(hoy + 1)

    return sorted(years, reverse=True)
