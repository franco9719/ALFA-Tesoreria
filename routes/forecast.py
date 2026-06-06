from __future__ import annotations

from datetime import date

from flask import (Blueprint, render_template, request, redirect, url_for, jsonify)

from src import db
from src import cuentas as cuentas_mod
from src import tags as tags_mod
from src import forecast as forecast_mod
from src import forecast_drill as drill_mod
from src import conciliacion as conc_mod

bp = Blueprint("forecast", __name__)


@bp.route("/tesoreria/forecast")
def forecast_view():
    from datetime import date
    year = int(request.args.get("year") or date.today().year)
    mes_raw = request.args.get("mes") or ""
    mes = int(mes_raw) if mes_raw.isdigit() and 1 <= int(mes_raw) <= 12 else None
    modo = request.args.get("modo", "dashboard")
    if modo not in ("dashboard", "editar"):
        modo = "dashboard"
    from src import pocket as pocket_mod
    hoy = date.today()
    with db.connect() as conn:
        data = forecast_mod.get_resumen_anio(conn, year, mes)
        years = forecast_mod.years_disponibles(conn)
        tesoreria = drill_mod.previsiones_tesoreria(conn, dias=5)
        # El margen de disfrute es siempre estratégico (mes en curso → diciembre).
        pocket = pocket_mod.margen_disfrute(conn, hoy.year, hoy.month)
        # Tags para la edición inline de movimientos dentro del modal de auditoría.
        tags_padres = tags_mod.listar_tags_padres(conn)
        subtags_por_parent = tags_mod.listar_subtags_por_parent(conn)
    return render_template(
        "forecast.html",
        active_nav=("tesoreria", "forecast"),
        data=data,
        year=year,
        mes=mes,
        modo=modo,
        years=years,
        tesoreria=tesoreria,
        pocket=pocket,
        tags_padres=tags_padres,
        subtags_por_parent=subtags_por_parent,
    )


@bp.route("/tesoreria/pocket/config", methods=["POST"])
def pocket_config():
    """Guarda el Objetivo de Saldo Fin de Año y el reparto a 3 bandas, y devuelve
    la tarjeta re-renderizada (fragmento HTMX) para actualizarla SIN recargar."""
    from src import pocket as pocket_mod
    def _num(name):
        v = request.form.get(name)
        return float(v) if v not in (None, "") else None
    hoy = date.today()
    with db.connect() as conn:
        pocket_mod.set_config(
            conn,
            objetivo_fin_anio=_num("objetivo"),
            pct_alba=_num("pct_alba"),
            pct_franco=_num("pct_franco"),
        )
        pocket = pocket_mod.margen_disfrute(conn, hoy.year, hoy.month)
    return render_template("partials/_pocket_fragment.html", pocket=pocket)


@bp.route("/api/pocket/ocio-config", methods=["GET"])
def pocket_ocio_config_get():
    """Config actual de tags de ocio por cubo + tags disponibles (para el modal)."""
    from src import pocket as pocket_mod
    with db.connect() as conn:
        data = pocket_mod.listar_ocio_config(conn)
    return jsonify(data)


@bp.route("/api/pocket/ocio-config", methods=["POST"])
def pocket_ocio_config_set():
    """Asigna un tag a una persona (alba/franco) o lo quita (bucket vacío).
    Devuelve la config actualizada para refrescar el modal."""
    from src import pocket as pocket_mod
    data = request.get_json(silent=True) or {}
    try:
        tag_id = int(data["tag_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False, "error": "tag_id inválido"}), 400
    bucket = (data.get("bucket") or "").lower() or None
    if bucket is not None and bucket not in ("alba", "franco"):
        return jsonify({"ok": False, "error": "bucket inválido"}), 400
    with db.connect() as conn:
        pocket_mod.set_ocio_tag(conn, tag_id, bucket)
        actualizado = pocket_mod.listar_ocio_config(conn)
    return jsonify({"ok": True, **actualizado})


@bp.route("/api/forecast/ocio/auditoria")
def forecast_ocio_auditoria():
    """Movimientos reales de ocio de una persona (alba/franco) en un mes —
    para el modal de auditoría de ocio."""
    from src import pocket as pocket_mod
    hoy = date.today()
    try:
        year = int(request.args.get("year") or hoy.year)
        mes = int(request.args.get("mes") or hoy.month)
    except ValueError:
        return jsonify({"error": "Parámetros inválidos"}), 400
    propietario = (request.args.get("propietario") or "").lower()
    if propietario not in ("alba", "franco"):
        return jsonify({"error": "Propietario inválido"}), 400
    with db.connect() as conn:
        movs = pocket_mod.auditoria_ocio(conn, year, mes, propietario)
    total = round(sum(m["importe"] for m in movs), 2)
    return jsonify({"propietario": propietario, "year": year, "mes": mes,
                    "movimientos": movs, "total": total, "n": len(movs)})


# ============================================================================
# API JSON · Drill-down de celdas + detalle de cuenta (modal de auditoría)
# ============================================================================


@bp.route("/tesoreria/forecast/api/celda")
def forecast_api_celda():
    """Desglose de una celda del Forecast. Params: year, month (1-12),
    tag_id, subtag_id (opcional), tipo (real|previsto), bloque (ingreso|gasto)."""
    try:
        year = int(request.args["year"])
        month = int(request.args["month"])
        tag_id = int(request.args["tag_id"])
    except (KeyError, ValueError):
        return jsonify({"error": "Parámetros inválidos"}), 400
    subtag_id = request.args.get("subtag_id")
    subtag_id = int(subtag_id) if subtag_id and subtag_id.isdigit() else None
    tipo = request.args.get("tipo", "real")
    if tipo not in ("real", "previsto"):
        tipo = "real"
    bloque = request.args.get("bloque", "gasto")
    if bloque not in ("ingreso", "gasto"):
        bloque = "gasto"
    with db.connect() as conn:
        payload = drill_mod.detalle_celda(conn, year, month, tag_id, subtag_id, tipo, bloque)
    return jsonify(payload)


@bp.route("/tesoreria/forecast/api/cuenta/<int:cuenta_id>")
def forecast_api_cuenta(cuenta_id: int):
    """Cargos previstos de una cuenta en los próximos N días (modal de alerta)."""
    dias = request.args.get("dias")
    dias = int(dias) if dias and dias.isdigit() else 5
    with db.connect() as conn:
        payload = drill_mod.detalle_cuenta(conn, cuenta_id, dias=dias)
    return jsonify(payload)


# ============================================================================
# API JSON · Conciliación y ajuste de transferencias internas (modal)
# ============================================================================


@bp.route("/tesoreria/forecast/api/conciliacion")
def forecast_api_conciliacion():
    """Datos del modal de conciliación: huérfanos del periodo (Sección A) con sus
    candidatos históricos de signo inverso (Sección B), más el estado del neteo."""
    try:
        year = int(request.args["year"])
    except (KeyError, ValueError):
        return jsonify({"error": "Parámetros inválidos"}), 400
    month = request.args.get("month")
    month = int(month) if month and month.isdigit() else None

    with db.connect() as conn:
        huerfanos = conc_mod.detectar_huerfanos(conn, year, month)
        for h in huerfanos:
            h["candidatos"] = conc_mod.buscar_candidatos(
                conn, h["importe"], exclude_id=h["id"]
            )
        neteo = conc_mod.estado_neteo(conn, year)
    return jsonify({"year": year, "month": month,
                    "huerfanos": huerfanos, "neteo": neteo})


@bp.route("/tesoreria/forecast/api/conciliacion/buscar")
def forecast_api_conciliacion_buscar():
    """Sección C · búsqueda libre por importe (y rango de fechas opcional)."""
    try:
        importe = float(str(request.args["importe"]).replace(",", "."))
    except (KeyError, ValueError):
        return jsonify({"error": "Importe inválido"}), 400
    desde = request.args.get("desde") or None
    hasta = request.args.get("hasta") or None
    with db.connect() as conn:
        resultados = conc_mod.buscar_libre(conn, importe, desde, hasta)
    return jsonify({"resultados": resultados})


@bp.route("/tesoreria/forecast/conciliacion/vincular", methods=["POST"])
def forecast_conciliacion_vincular():
    """Enlaza un huérfano con su pareja (re-etiquetándola si hace falta)."""
    data = request.get_json(silent=True) or {}
    try:
        tx_id = int(data["tx_id"])
        contraparte_id = int(data["contraparte_id"])
    except (KeyError, ValueError, TypeError):
        return jsonify({"error": "Parámetros inválidos"}), 400
    try:
        with db.connect() as conn:
            res = conc_mod.vincular_pareja(conn, tx_id, contraparte_id)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(res)


@bp.route("/tesoreria/forecast/conciliacion/ajuste", methods=["POST"])
def forecast_conciliacion_ajuste():
    """Crea el asiento de ajuste por apertura (contrapartida técnica virtual)."""
    data = request.get_json(silent=True) or {}
    try:
        tx_id = int(data["tx_id"])
    except (KeyError, ValueError, TypeError):
        return jsonify({"error": "Parámetros inválidos"}), 400
    try:
        with db.connect() as conn:
            res = conc_mod.crear_ajuste_apertura(conn, tx_id)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(res)


@bp.route("/tesoreria/ajustes")
def ajustes_view():
    """Histórico de auditoría de los asientos de ajuste técnico aplicados."""
    with db.connect() as conn:
        asientos = conc_mod.listar_asientos(conn)
    total = sum(a["importe_ajustado"] for a in asientos)
    total_movimientos = sum(len(a["lineas"]) for a in asientos)
    return render_template(
        "ajustes.html",
        active_nav=("tesoreria", "ajustes"),
        asientos=asientos,
        total_ajustado=total,
        total_movimientos=total_movimientos,
    )


@bp.route("/tesoreria/forecast/guardar", methods=["POST"])
def forecast_save():
    year = int(request.form.get("year") or 0)
    if not year:
        return ("Año inválido", 400)
    payload: dict[tuple[int, int], float] = {}
    for k, v in request.form.items():
        if not k.startswith("b_"):
            continue
        try:
            parts = k.split("_")
            tag_id = int(parts[1])
            month = int(parts[2])
        except (IndexError, ValueError):
            continue
        v_clean = (v or "").replace(",", ".").replace(" ", "").strip()
        try:
            amount = float(v_clean) if v_clean else 0.0
        except ValueError:
            amount = 0.0
        if month < 1 or month > 12:
            continue
        payload[(tag_id, month)] = amount

    # ---- Interceptar conceptos nuevos → crear gastos programados huérfanos ----
    # En la edición masiva el usuario puede añadir filas con un nombre nuevo y
    # sus importes mensuales. Cada una se materializa como un gasto programado
    # "pendiente de configurar" (sin tag/subtag/cuenta) para no picar 2 veces.
    from src import gastos_programados as gp_mod
    nombres = request.form.getlist("nc_nombre")
    meses_cols = [request.form.getlist(f"nc_m{m}") for m in range(1, 13)]

    with db.connect() as conn:
        forecast_mod.save_budgets(conn, year, payload)
        # Sembrar como "pendientes" los conceptos presupuestados del Forecast
        # (excluye deudas/retos, transferencias y padres; no recrea existentes).
        gp_mod.sembrar_pendientes_desde_forecast(conn, [year])
        # Filas de concepto libre tecleadas en la edición masiva.
        for i, nombre in enumerate(nombres):
            nombre = (nombre or "").strip()
            if not nombre:
                continue
            # Filtro de seguridad: si es una deuda o ya existe, no crear genérico.
            if gp_mod.nombre_es_deuda(conn, nombre) or gp_mod.concepto_ya_existe(conn, nombre, None):
                continue
            grid = [0.0] * 12
            for m in range(12):
                col = meses_cols[m]
                if i < len(col):
                    raw = (col[i] or "").replace(",", ".").replace(" ", "").strip()
                    try:
                        grid[m] = float(raw) if raw else 0.0
                    except ValueError:
                        grid[m] = 0.0
            if not any(v > 0 for v in grid):
                continue
            gp_mod.guardar(conn, None, {
                "nombre": nombre,
                "tag_id": None, "subtag_id": None, "cuenta_corriente_id": None,
                "es_ingreso": 0, "dia_cobro": None, "tipo_reparto": None,
                "margen_tolerancia": 0, "alerta_vencimiento": 0,
            }, {year: grid})
    return redirect(url_for("forecast.forecast_view", year=year, modo="dashboard"))


# ============================================================================
# GASTOS PROGRAMADOS (alquileres, suministros fijos, ingresos recurrentes)
# ============================================================================


@bp.route("/tesoreria/forecast/programados")
def gastos_programados_view():
    from datetime import date
    from src import gastos_programados as gp_mod
    with db.connect() as conn:
        items = gp_mod.listar(conn, solo_activos=False)
        tags_padres = tags_mod.listar_tags_padres(conn)
        subtags_por_parent = tags_mod.listar_subtags_por_parent(conn)
        cuentas = cuentas_mod.listar_cuentas(conn)
        gp_years = gp_mod.years_activos(conn)
        duplicados = gp_mod.flag_duplicados(conn, items)
    hoy = date.today().year
    years = sorted(set(range(hoy, hoy + 4)) | gp_years, reverse=True)
    return render_template(
        "gastos_programados.html",
        active_nav=("tesoreria", "forecast"),
        items=items,
        tags_padres=tags_padres,
        subtags_por_parent=subtags_por_parent,
        cuentas=[{"id": c.id, "alias": c.alias} for c in cuentas],
        years=years,
        anio_actual=hoy,
        duplicados=list(duplicados),
    )


@bp.route("/tesoreria/forecast/programados/importar-forecast", methods=["POST"])
def gastos_programados_importar_forecast():
    """Barrido: da de alta como «pendientes» todos los conceptos presupuestados
    en el Forecast que aún no existan (excluye deudas/retos)."""
    from src import gastos_programados as gp_mod
    with db.connect() as conn:
        creados = gp_mod.sembrar_pendientes_desde_forecast(conn, None)
    return redirect(url_for("forecast.gastos_programados_view", importados=len(creados)))


@bp.route("/tesoreria/forecast/programados/<int:gp_id>/duplicar", methods=["POST"])
def gastos_programados_duplicar(gp_id: int):
    """Clona un gasto + su matriz como «pendiente de configurar» (async)."""
    from src import gastos_programados as gp_mod
    with db.connect() as conn:
        try:
            nuevo = gp_mod.duplicar(conn, gp_id)
        except ValueError:
            return jsonify({"ok": False, "error": "Gasto no encontrado"}), 404
    return jsonify({"ok": True, "id": nuevo})


@bp.route("/tesoreria/forecast/programados/<int:gp_id>/matriz")
@bp.route("/api/conceptos/pendientes/<int:gp_id>")
def gastos_programados_matriz(gp_id: int):
    """Devuelve metadatos + rejillas año→[12] de un concepto (JSON, para el modal).

    Para conceptos PENDIENTES (sin tag), autopobla a partir del Forecast:
    deduce tag/subtag/tipo por el nombre y rellena la matriz con los importes
    ya presupuestados. Respuesta:
      {
        "meta": { nombre, tag_id, subtag_id, es_ingreso, tipo, cuenta_corriente_id,
                  dia_cobro, tipo_reparto, margen_tolerancia, alerta_vencimiento,
                  autopopulado },
        "anios": { "2026": [12], ... },     # todas las rejillas (para cambiar de año)
        "year": 2026,                        # año primario sugerido
        "valores_meses": { "1": 80.0, ... }  # importes del año primario (1..12)
      }
    """
    from datetime import date
    from src import gastos_programados as gp_mod
    with db.connect() as conn:
        gp = conn.execute(
            "SELECT * FROM gastos_programados WHERE id = ?", (gp_id,)
        ).fetchone()
        if not gp:
            return jsonify({"error": "no existe"}), 404
        gp = dict(gp)
        years = gp_mod.years_con_matriz(conn, gp_id)
        anios: dict[str, list[float]] = {}
        if years:
            for y in years:
                anios[str(y)] = gp_mod.leer_matriz(conn, gp_id, y)
        else:
            # Legado: precalculamos las rejillas efectivas de este año y el
            # siguiente para que el usuario las vea al editar.
            for y in (date.today().year, date.today().year + 1):
                grid = [gp_mod.importe_mes(conn, gp, y, m) for m in range(1, 13)]
                if any(grid):
                    anios[str(y)] = grid
            if not anios:
                anios[str(date.today().year)] = [0.0] * 12
        meta = {k: gp.get(k) for k in (
            "nombre", "descripcion", "tag_id", "subtag_id", "cuenta_corriente_id",
            "es_ingreso", "dia_cobro", "tipo_reparto", "margen_tolerancia",
            "alerta_vencimiento", "imputar_mes_siguiente",
            "dia_inicio_ventana", "dia_fin_ventana",
        )}
        # Autopopulado inteligente: si está pendiente (sin tag), deducimos su
        # origen en el Forecast por el nombre y sugerimos tag/subtag/tipo +
        # rellenamos la matriz con los importes ya presupuestados.
        meta["autopopulado"] = False
        if not gp.get("tag_id"):
            origen = gp_mod.inferir_origen_forecast(conn, gp.get("nombre") or "")
            if origen:
                meta["tag_id"] = origen["tag_id"]
                meta["subtag_id"] = origen["subtag_id"]
                meta["es_ingreso"] = origen["es_ingreso"]
                meta["autopopulado"] = True
                target = origen["subtag_id"] or origen["tag_id"]
                for y, grid in gp_mod.budget_matriz(conn, target).items():
                    if y not in anios or not any(anios[y]):
                        anios[y] = grid
        # Campo redundante de conveniencia: tipo textual.
        meta["tipo"] = "ingreso" if meta.get("es_ingreso") else "gasto"
        # Año primario sugerido + sus importes como dict {"1": 80.0, ...}.
        year_primario = sorted(anios.keys())[0] if anios else str(date.today().year)
        grid_primario = anios.get(year_primario, [0.0] * 12)
        valores_meses = {str(m + 1): grid_primario[m] for m in range(12)}
    return jsonify({
        "meta": meta,
        "anios": anios,
        "year": int(year_primario),
        "valores_meses": valores_meses,
    })


@bp.route("/tesoreria/forecast/programados/guardar", methods=["POST"])
def gastos_programados_guardar():
    """Alta o edición desde el modal: metadatos + matriz {año:[12]}."""
    import json
    from datetime import date
    from src import gastos_programados as gp_mod
    form = request.form
    gp_id = int(form["gp_id"]) if form.get("gp_id") else None
    meta = {
        "nombre": form.get("nombre", "").strip(),
        "descripcion": form.get("descripcion") or None,
        "tag_id": int(form["tag_id"]) if form.get("tag_id") else None,
        "subtag_id": int(form["subtag_id"]) if form.get("subtag_id") else None,
        "cuenta_corriente_id": int(form["cuenta_corriente_id"]) if form.get("cuenta_corriente_id") else None,
        "es_ingreso": 1 if form.get("es_ingreso") == "1" else 0,
        "dia_cobro": int(form["dia_cobro"]) if form.get("dia_cobro") else None,
        "tipo_reparto": form.get("tipo_reparto") or None,
        "margen_tolerancia": float((form.get("margen_tolerancia") or "0").replace(",", ".")),
        "alerta_vencimiento": 1 if form.get("alerta_vencimiento") else 0,
        # Devengo: solo tiene efecto en ingresos (importe → presupuesto mes+1).
        "imputar_mes_siguiente": 1 if (form.get("es_ingreso") == "1" and form.get("imputar_mes_siguiente")) else 0,
        # Ventana de imputación flexible (cross-month). Solo se guarda si el
        # usuario marca el bloque y rellena AMBOS días.
        "dia_inicio_ventana": _dia_valido(form.get("dia_inicio_ventana")) if form.get("ventana_flexible") else None,
        "dia_fin_ventana": _dia_valido(form.get("dia_fin_ventana")) if form.get("ventana_flexible") else None,
    }
    if not meta["nombre"]:
        return ("Falta el nombre del gasto", 400)
    try:
        matriz_raw = json.loads(form.get("matriz") or "{}")
    except (ValueError, TypeError):
        matriz_raw = {}
    matriz: dict[int, list[float]] = {}
    for y, vals in matriz_raw.items():
        try:
            yy = int(y)
        except (ValueError, TypeError):
            continue
        grid = [0.0] * 12
        for i in range(12):
            try:
                grid[i] = float(vals[i] or 0)
            except (IndexError, ValueError, TypeError):
                grid[i] = 0.0
        matriz[yy] = grid
    if not matriz:
        matriz = {date.today().year: [0.0] * 12}
    with db.connect() as conn:
        gp_mod.guardar(conn, gp_id, meta, matriz)
    return redirect(url_for("forecast.gastos_programados_view"))


def _dia_valido(v):
    """Día del mes válido (1-31) o None."""
    try:
        d = int(v)
        return d if 1 <= d <= 31 else None
    except (TypeError, ValueError):
        return None


def _gp_extra_payload(form) -> dict:
    """Campos compartidos por crear/editar de gasto recurrente."""
    return {
        "cuenta_corriente_id": form.get("cuenta_corriente_id") or None,
        "frecuencia": form.get("frecuencia") or "mensual",
        "margen_tolerancia": float((form.get("margen_tolerancia") or "0").replace(",", ".")),
        "tipo_reparto": form.get("tipo_reparto") or None,
        "alerta_vencimiento": 1 if form.get("alerta_vencimiento") else 0,
        # Solo aplica a ingresos: imputar al presupuesto del mes siguiente.
        "imputar_mes_siguiente": 1 if (form.get("es_ingreso") == "1" and form.get("imputar_mes_siguiente")) else 0,
    }


@bp.route("/tesoreria/forecast/programados", methods=["POST"])
def gastos_programados_crear():
    from src import gastos_programados as gp_mod
    form = request.form
    payload = {
        "nombre": form.get("nombre", "").strip(),
        "descripcion": form.get("descripcion") or "",
        "tag_id": form.get("tag_id") or None,
        "subtag_id": form.get("subtag_id") or None,
        "importe": float((form.get("importe") or "0").replace(",", ".")),
        "fecha_inicio": form.get("fecha_inicio"),
        "fecha_fin": form.get("fecha_fin") or None,
        "es_ingreso": form.get("es_ingreso") == "1",
        "activo": True,
        **_gp_extra_payload(form),
    }
    if not payload["nombre"] or not payload["fecha_inicio"]:
        return ("Falta nombre o fecha de inicio", 400)
    with db.connect() as conn:
        gp_mod.crear(conn, payload)
    return redirect(url_for("forecast.gastos_programados_view"))


@bp.route("/tesoreria/forecast/programados/<int:gp_id>", methods=["POST"])
def gastos_programados_actualizar(gp_id: int):
    from src import gastos_programados as gp_mod
    form = request.form
    payload = {
        "nombre": form.get("nombre", "").strip(),
        "descripcion": form.get("descripcion") or "",
        "tag_id": int(form["tag_id"]) if form.get("tag_id") else None,
        "subtag_id": int(form["subtag_id"]) if form.get("subtag_id") else None,
        "importe": float((form.get("importe") or "0").replace(",", ".")),
        "fecha_inicio": form.get("fecha_inicio"),
        "fecha_fin": form.get("fecha_fin") or None,
        "es_ingreso": 1 if form.get("es_ingreso") == "1" else 0,
        "activo": 1 if form.get("activo") == "1" else 0,
        **_gp_extra_payload(form),
    }
    with db.connect() as conn:
        gp_mod.actualizar(conn, gp_id, payload)
    return redirect(url_for("forecast.gastos_programados_view"))


@bp.route("/tesoreria/forecast/programados/<int:gp_id>/eliminar", methods=["POST"])
def gastos_programados_eliminar(gp_id: int):
    from src import gastos_programados as gp_mod
    with db.connect() as conn:
        gp_mod.eliminar(conn, gp_id)
    return redirect(url_for("forecast.gastos_programados_view"))


@bp.route("/tesoreria/forecast/programados/<int:gp_id>/toggle-activo", methods=["POST"])
def gastos_programados_toggle(gp_id: int):
    from src import gastos_programados as gp_mod
    nuevo = 1 if request.form.get("activo") == "1" else 0
    with db.connect() as conn:
        gp_mod.actualizar(conn, gp_id, {"activo": nuevo})
    return redirect(url_for("forecast.gastos_programados_view"))


# ============================================================================
# EDITAR RETO existente
# ============================================================================


@bp.route("/tesoreria/forecast/tag/<int:tag_id>/es-ingreso", methods=["POST"])
def forecast_toggle_es_ingreso(tag_id: int):
    """Permite reclasificar un tag como ingreso o gasto. Puede invocarse
    desde Forecast (vuelve a Forecast) o desde la gestión de tags (vuelve
    a /tags)."""
    valor = request.form.get("es_ingreso", "0") == "1"
    with db.connect() as conn:
        forecast_mod.toggle_tag_es_ingreso(conn, tag_id, valor)
    if request.form.get("return_to") == "tags":
        return redirect(url_for("tags.tags_admin"))
    year = request.form.get("year") or ""
    if year:
        return redirect(url_for("forecast.forecast_view", year=year, modo="editar"))
    return redirect(url_for("forecast.forecast_view", modo="editar"))


# ============================================================================
# Gestión de tags
# ============================================================================
