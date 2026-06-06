from __future__ import annotations

import csv
import io
import tempfile
from pathlib import Path
from datetime import date

from flask import (Blueprint, render_template, request, redirect, url_for, Response, abort, jsonify)

from src import db
from src import cuentas as cuentas_mod
from src import movimientos as mov_mod
from src import tags as tags_mod
from src import forecast as forecast_mod
from src import tesoreria_kpis as kpis_mod
from src.importers import detect_adapter

bp = Blueprint("cuentas", __name__)


def _resolver_rango(rango: str, desde: str | None, hasta: str | None) -> tuple[str | None, str | None]:
    """Convierte el código de rango en (desde, hasta) ISO. 'personalizado' usa los params."""
    from datetime import date, timedelta
    hoy = date.today()
    if rango == "personalizado":
        return (desde or None, hasta or None)
    if rango == "all":
        return (None, None)
    if rango == "hoy":
        return (hoy.isoformat(), hoy.isoformat())
    if rango == "ayer":
        ayer = hoy - timedelta(days=1)
        return (ayer.isoformat(), ayer.isoformat())
    if rango == "7d":
        return ((hoy - timedelta(days=7)).isoformat(), hoy.isoformat())
    if rango == "mes_actual":
        return (hoy.replace(day=1).isoformat(), hoy.isoformat())
    if rango == "mes_anterior":
        fin = hoy.replace(day=1) - timedelta(days=1)
        return (fin.replace(day=1).isoformat(), fin.isoformat())
    if rango == "trim_actual":
        q = (hoy.month - 1) // 3
        ini = date(hoy.year, q * 3 + 1, 1)
        return (ini.isoformat(), hoy.isoformat())
    if rango == "trim_anterior":
        q = (hoy.month - 1) // 3
        ini_actual = date(hoy.year, q * 3 + 1, 1)
        fin = ini_actual - timedelta(days=1)
        q_ant = (fin.month - 1) // 3
        ini = date(fin.year, q_ant * 3 + 1, 1)
        return (ini.isoformat(), fin.isoformat())
    if rango == "anio_actual":
        return (date(hoy.year, 1, 1).isoformat(), hoy.isoformat())
    if rango == "anio_anterior":
        return (date(hoy.year - 1, 1, 1).isoformat(), date(hoy.year - 1, 12, 31).isoformat())
    if rango == "12m":
        return ((hoy - timedelta(days=365)).isoformat(), hoy.isoformat())
    if rango == "6m":
        return ((hoy - timedelta(days=183)).isoformat(), hoy.isoformat())
    if rango == "3m":
        return ((hoy - timedelta(days=92)).isoformat(), hoy.isoformat())
    return (None, None)


@bp.route("/tesoreria/cuentas")
def cuentas_view():
    from datetime import date
    year_cf = int(request.args.get("year") or date.today().year)
    mes_raw = request.args.get("mes") or ""
    mes_cf = int(mes_raw) if mes_raw.isdigit() and 1 <= int(mes_raw) <= 12 else None
    compare_raw = request.args.get("compare") or ""
    compare_cf = int(compare_raw) if compare_raw.isdigit() else None

    # UNA sola conexión por request (antes se abrían dos). `flujo_serie` se
    # eliminó: alimentaba el antiguo gráfico de barras, ya sustituido por el
    # cashflow (serie_real_previsto), así que era una consulta muerta.
    with db.connect() as conn:
        cuentas = cuentas_mod.listar_cuentas(conn)
        kpis_mes = mov_mod.kpis_mes_actual_global(conn)
        # Analítica lateral (sparkline + último mov + presupuesto + pendientes) de
        # TODAS las cuentas en 5 consultas agrupadas (antes ~5 por cuenta = N+1).
        analitica = mov_mod.analitica_lateral_lote(conn, cuentas)
        saldo_consol = kpis_mod.saldo_consolidado(conn, cuentas)
        pareja = kpis_mod.panel_pareja(conn, year_cf, mes_cf)
        cashflow = kpis_mod.serie_real_previsto(conn, year_cf)
        cashflow_compare = kpis_mod.serie_real_previsto(conn, compare_cf) if compare_cf else None
        years_cf = forecast_mod.years_disponibles(conn)

    total = cuentas_mod.saldo_total(cuentas)
    kpis = {
        "entradas": kpis_mes["entradas"],
        "salidas": kpis_mes["salidas"],
        "saldo_mes": kpis_mes["saldo_mes"],
        "saldo_total": total,
        "saldo_consolidado": saldo_consol,
        "pareja": pareja,
    }
    return render_template(
        "cuentas.html",
        active_nav=("tesoreria", "cuentas"),
        cuentas=cuentas,
        kpis=kpis,
        analitica=analitica,
        cashflow=cashflow,
        cashflow_compare=cashflow_compare,
        year_cf=year_cf,
        mes_cf=mes_cf,
        compare_cf=compare_cf,
        meses_cf=forecast_mod.MESES_ES,
        years_cf=years_cf,
    )


@bp.route("/tesoreria/cuentas/api/cashflow")
def cuentas_api_cashflow():
    """Serie mensual ingresos/gastos (real hasta hoy, previsto en adelante) de un
    año, y opcionalmente la de otro año para superponer (comparativa interanual).
    Alimenta el gráfico de barras agrupadas del dashboard."""
    from datetime import date
    try:
        year = int(request.args.get("year") or date.today().year)
    except ValueError:
        return jsonify({"error": "Año inválido"}), 400
    compare_raw = request.args.get("compare") or ""
    compare = int(compare_raw) if compare_raw.isdigit() else None
    with db.connect() as conn:
        serie = kpis_mod.serie_real_previsto(conn, year)
        serie_comp = kpis_mod.serie_real_previsto(conn, compare) if compare else None
    return jsonify({
        "year": year, "serie": serie,
        "compare": compare, "serie_compare": serie_comp,
    })


@bp.route("/tesoreria/cashflow")
def cashflow_view():
    """Antiguo alias — redirige a Forecast."""
    return redirect(url_for("forecast.forecast_view"))


@bp.route("/cuentas/nueva")
def cuenta_nueva_paso1():
    """Paso 1: elegir tipo de cuenta."""
    return render_template("partials/modal_tipo.html")


@bp.route("/cuentas/nueva/<tipo>")
def cuenta_nueva_paso2(tipo: str):
    """Paso 2: formulario específico para el tipo elegido."""
    if tipo not in {"iban", "tarjeta", "prestamo"}:
        return "Tipo desconocido", 400
    with db.connect() as conn:
        owners = cuentas_mod.listar_owners(conn)
        bancos = cuentas_mod.listar_bancos(conn)
    return render_template(
        f"partials/form_{tipo}.html",
        owners=owners,
        bancos=bancos,
    )


@bp.route("/cuentas", methods=["POST"])
def cuenta_crear():
    """Crea la cuenta y redirige a la lista (HX-Redirect)."""
    form = request.form
    tipo_ui = form.get("tipo_ui")  # 'iban', 'tarjeta', 'prestamo'

    tipo_db = {
        "iban": form.get("subtipo", "corriente"),  # corriente o ahorro
        "tarjeta": "tarjeta_credito",
        "prestamo": "prestamo",
    }.get(tipo_ui)

    if not tipo_db:
        return "Tipo no válido", 400

    payload = {
        "alias": form.get("alias", "").strip(),
        "owner_code": form.get("owner_code"),
        "banco_code": form.get("banco_code"),
        "tipo": tipo_db,
        "iban_full": form.get("iban_full"),
        "tarjeta_last4": form.get("tarjeta_last4"),
        "limite": form.get("limite"),
        "dia_cargo": form.get("dia_cargo"),
        "importe_total": form.get("importe_total"),
        "cuota_mensual": form.get("cuota_mensual"),
        "fecha_apertura": form.get("fecha_apertura"),
        "fecha_cierre": form.get("fecha_cierre"),
        "saldo_inicial": form.get("saldo_inicial"),
        "notas": form.get("notas"),
    }

    if not payload["alias"]:
        return "Falta el alias", 400
    if not payload["owner_code"] or not payload["banco_code"]:
        return "Falta owner o banco", 400

    with db.connect() as conn:
        cuentas_mod.crear_cuenta(conn, payload)

    # HTMX: forzar redirect completo (recarga la página con la cuenta nueva).
    response = ("", 204, {"HX-Redirect": url_for("cuentas.cuentas_view")})
    return response


# ---------------------------------------------------------------------------
# Detalle de cuenta
# ---------------------------------------------------------------------------


@bp.route("/cuentas/<int:cuenta_id>")
def cuenta_detalle(cuenta_id: int):
    buscar = request.args.get("buscar", "").strip() or None
    rango = request.args.get("rango", "all")  # Default: todo el historial
    desde_p = request.args.get("desde") or None
    hasta_p = request.args.get("hasta") or None
    tipo_filter = request.args.get("tipo", "todos")
    tag_param = request.args.get("tag_id")
    tag_id_filter: int | None = None
    if tag_param == "sin_tag":
        tag_id_filter = 0
    elif tag_param and tag_param.isdigit():
        tag_id_filter = int(tag_param)

    subtag_param = request.args.get("subtag_id")
    subtag_id_filter: int | None = None
    if subtag_param == "sin_subtag":
        subtag_id_filter = 0
    elif subtag_param and subtag_param.isdigit():
        subtag_id_filter = int(subtag_param)

    solo_sugeridos = request.args.get("solo_sugeridos") == "1"
    solo_pendientes = request.args.get("pendientes") == "1"
    ver_duplicados = request.args.get("ver") == "duplicados"
    orden = request.args.get("orden") or None
    if orden not in ("fecha", "descripcion", "tags", "cantidad"):
        orden = None
    direccion = request.args.get("dir", "desc")
    if direccion not in ("asc", "desc"):
        direccion = "desc"

    desde, hasta = _resolver_rango(rango, desde_p, hasta_p)

    with db.connect() as conn:
        cuenta = cuentas_mod.obtener_cuenta(conn, cuenta_id)
        if not cuenta:
            abort(404)
        if ver_duplicados:
            # Aísla y empareja los posibles duplicados (original + sospechosos).
            movs = mov_mod.listar_posibles_duplicados(conn, cuenta_id)
        else:
            movs = mov_mod.listar_movimientos(
                conn, cuenta_id,
                limit=2000, desde=desde, hasta=hasta, buscar=buscar,
                solo_ingresos=(tipo_filter == "ingresos"),
                solo_gastos=(tipo_filter == "gastos"),
                tag_id=tag_id_filter,
                subtag_id=subtag_id_filter,
                solo_sugeridos=solo_sugeridos,
                solo_pendientes=solo_pendientes,
                orden=orden,
                direccion=direccion,
            )
        resumen = mov_mod.resumen_cuenta(conn, cuenta_id)
        n_sospechosos = mov_mod.contar_sospechosos(conn, cuenta_id)
        saldo_banco = mov_mod.saldo_ultimo_movimiento(conn, cuenta_id)
        rango_fechas = mov_mod.rango_fechas_cuenta(conn, cuenta_id)
        tags = tags_mod.listar_tags(conn)
        tags_padres = tags_mod.listar_tags_padres(conn)
        subtags_por_parent = tags_mod.listar_subtags_por_parent(conn)
        # Análisis de gastos por tag (respeta los filtros excepto tag_id)
        analisis = mov_mod.analisis_gastos_por_tag(
            conn, cuenta_id,
            desde=desde, hasta=hasta, buscar=buscar,
            solo_ingresos=(tipo_filter == "ingresos"),
            solo_gastos=(tipo_filter == "gastos"),
        )

    # ----- Pre-cálculo de URLs para los buckets (filtros preservados) -----
    base_args = {
        "cuenta_id": cuenta_id,
        "rango": rango,
        "desde": desde_p,
        "hasta": hasta_p,
        "buscar": buscar,
        "tipo": tipo_filter,
        "solo_sugeridos": "1" if solo_sugeridos else None,
        "pendientes": "1" if solo_pendientes else None,
        "orden": orden,
        "dir": direccion if orden else None,
    }
    base_args = {k: v for k, v in base_args.items() if v}  # quitar None/empty

    def _url_para_tag(tag_value: str | None) -> str:
        args = dict(base_args)
        if tag_value:
            args["tag_id"] = tag_value
        return url_for("cuentas.cuenta_detalle", **args)

    for b in analisis["buckets"]:
        if b["tag_id"] is None:
            b["url"] = _url_para_tag("sin_tag")
            b["param_value"] = "sin_tag"
        else:
            b["url"] = _url_para_tag(str(b["tag_id"]))
            b["param_value"] = str(b["tag_id"])
        # ¿Este bucket es el filtro activo?
        b["is_active"] = (tag_param == b["param_value"])

    url_quitar_filtro = _url_para_tag(None)
    # Display name del filtro activo (para el banner "Quitar filtro: X")
    tag_filtro_display = None
    if tag_param:
        for b in analisis["buckets"]:
            if b["param_value"] == tag_param:
                tag_filtro_display = b["tag_display"]
                break

    # Saldo "oficial": último saldo_post del banco. Fallback: inicial + neto.
    if saldo_banco is not None:
        saldo_actual = saldo_banco
    else:
        saldo_actual = (cuenta["saldo_inicial"] or 0) + (resumen.get("neto") or 0)

    # Resumen del rango filtrado (para el panel lateral)
    resumen_rango = {
        "n_tx": len(movs),
        "entradas": sum(m.importe for m in movs if m.importe > 0),
        "salidas": sum(-m.importe for m in movs if m.importe < 0),
    }

    return render_template(
        "cuenta_detalle.html",
        active_nav=("tesoreria", "cuentas"),
        cuenta=cuenta,
        movimientos=movs,
        resumen=resumen,
        resumen_rango=resumen_rango,
        n_sospechosos=n_sospechosos,
        saldo_actual=saldo_actual,
        saldo_es_oficial=(saldo_banco is not None),
        rango_fechas=rango_fechas,
        tags=tags,
        tags_padres=tags_padres,
        subtags_por_parent=subtags_por_parent,
        analisis=analisis,
        url_quitar_filtro=url_quitar_filtro,
        tag_filtro_display=tag_filtro_display,
        filtros={
            "buscar": buscar or "",
            "rango": rango,
            "desde": desde_p or "",
            "hasta": hasta_p or "",
            "tipo": tipo_filter,
            "tag_id": tag_param or "",
            "subtag_id": subtag_param or "",
            "solo_sugeridos": solo_sugeridos,
            "pendientes": solo_pendientes,
            "ver_duplicados": ver_duplicados,
            "orden": orden or "",
            "dir": direccion,
        },
    )


# ----- Tags: API ligera -----


@bp.route("/movimientos/<int:tx_id>/tag", methods=["POST"])
def tx_set_tag(tx_id: int):
    """Asigna un tag manualmente. Propaga a transacciones similares para
    evitar tener que ir una por una."""
    from src import learner
    tag_id_raw = request.form.get("tag_id")
    tag_id: int | None = None
    if tag_id_raw and tag_id_raw not in ("0", "", "null"):
        try:
            tag_id = int(tag_id_raw)
        except ValueError:
            return ("tag_id inválido", 400)
    with db.connect() as conn:
        tags_mod.asignar_tag(conn, tx_id, tag_id)
        prop = (
            learner.propagar_tag_a_similares(conn, tx_id)
            if tag_id is not None else {"aplicadas": 0}
        )
        from src import deudas
        # Reverso primero (si se quitó/cambió el tag de una deuda, deshace el pago)
        # y luego reconcilia (si ahora cuadra con una deuda, lo registra).
        deudas.revertir_pago_si_existe(conn, tx_id)
        deudas.conciliar_pago_si_coincide(conn, tx_id)
    # Devuelve el contador en cabecera por si el front lo quiere mostrar.
    return ("", 204, {"X-Propagated": str(prop["aplicadas"])})


@bp.route("/movimientos/<int:tx_id>/subtag", methods=["POST"])
def tx_set_subtag(tx_id: int):
    """Asigna sólo el subtag. El parent se ajusta automáticamente."""
    from src import learner
    subtag_id_raw = request.form.get("subtag_id")
    subtag_id: int | None = None
    if subtag_id_raw and subtag_id_raw not in ("0", "", "null"):
        try:
            subtag_id = int(subtag_id_raw)
        except ValueError:
            return ("subtag_id inválido", 400)
    with db.connect() as conn:
        tags_mod.asignar_subtag(conn, tx_id, subtag_id)
        prop = (
            learner.propagar_tag_a_similares(conn, tx_id)
            if subtag_id is not None else {"aplicadas": 0}
        )
        from src import deudas
        deudas.revertir_pago_si_existe(conn, tx_id)
        deudas.conciliar_pago_si_coincide(conn, tx_id)
    return ("", 204, {"X-Propagated": str(prop["aplicadas"])})


@bp.route("/movimientos/<int:tx_id>/tag/aprobar", methods=["POST"])
def tx_aprobar_tag(tx_id: int):
    """Aprueba la sugerencia de un movimiento y propaga el tag a similares."""
    from src import learner
    with db.connect() as conn:
        ok = tags_mod.aprobar_sugerencia(conn, tx_id)
        if not ok:
            return ({"ok": False, "error": "falta_subtag",
                     "msg": "Asigna un sub tag para poder aprobar este movimiento."}, 422)
        prop = learner.propagar_tag_a_similares(conn, tx_id)
        from src import deudas
        deudas.conciliar_pago_si_coincide(conn, tx_id)
    return ("", 204, {"X-Propagated": str(prop["aplicadas"])})


@bp.route("/movimientos/<int:tx_id>/tag/rechazar", methods=["POST"])
def tx_rechazar_tag(tx_id: int):
    with db.connect() as conn:
        tags_mod.rechazar_sugerencia(conn, tx_id)   # pone tag_id = NULL
        # Si ese movimiento había alimentado una deuda, deshacer el pago.
        from src import deudas
        deudas.revertir_pago_si_existe(conn, tx_id)
    return ("", 204)


@bp.route("/cuentas/<int:cuenta_id>/sugerencias/aprobar-todas", methods=["POST"])
def aprobar_todas_sugerencias(cuenta_id: int):
    """Aprueba en bloque todas las sugerencias pendientes y dispara el
    aprendizaje (extiende las decisiones a transacciones similares)."""
    from src import learner, deudas
    with db.connect() as conn:
        # Ids que se van a aprobar (para conciliar deudas después).
        ids = [r["id"] for r in conn.execute(
            f"SELECT id FROM transactions WHERE cuenta_id = ? "
            f"AND tag_status = 'sugerido' AND {tags_mod.SQL_APROBABLE}", (cuenta_id,),
        ).fetchall()]
        cur = conn.execute(
            f"UPDATE transactions SET tag_status = 'aprobado' "
            f"WHERE cuenta_id = ? AND tag_status = 'sugerido' AND {tags_mod.SQL_APROBABLE}",
            (cuenta_id,),
        )
        conn.commit()
        n_aprobadas = cur.rowcount
        for tx_id in ids:
            deudas.conciliar_pago_si_coincide(conn, tx_id)
        # Re-aprender de la base ampliada
        res = learner.aprender_y_aplicar(conn, cuenta_id=cuenta_id)
    return {"aprobadas": n_aprobadas, **{f"learn_{k}": v for k, v in res.items()}}


@bp.route("/cuentas/<int:cuenta_id>/sugerencias/aprobar-seleccionadas", methods=["POST"])
def aprobar_sugerencias_seleccionadas(cuenta_id: int):
    """Aprueba en bloque SOLO las sugerencias de los movimientos seleccionados
    (checkboxes). Propaga cada decisión a similares."""
    from src import learner
    raw_ids = request.form.getlist("ids")
    ids = [int(x) for x in raw_ids if str(x).isdigit()]
    if not ids:
        return {"aprobadas": 0}
    placeholders = ",".join("?" * len(ids))
    with db.connect() as conn:
        cur = conn.execute(
            f"UPDATE transactions SET tag_status = 'aprobado' "
            f"WHERE cuenta_id = ? AND tag_status = 'sugerido' "
            f"AND {tags_mod.SQL_APROBABLE} AND id IN ({placeholders})",
            [cuenta_id, *ids],
        )
        conn.commit()
        n = cur.rowcount
        from src import deudas
        # Propagar cada aprobación a movimientos similares + conciliar deudas.
        for tx_id in ids:
            learner.propagar_tag_a_similares(conn, tx_id)
            deudas.conciliar_pago_si_coincide(conn, tx_id)
    return {"aprobadas": n}


# ============================================================================
# Buzón de sugerencias / feedback + Configuración
# ============================================================================


@bp.route("/cuentas/<int:cuenta_id>/editar")
def cuenta_editar_form(cuenta_id: int):
    with db.connect() as conn:
        cuenta = cuentas_mod.obtener_cuenta(conn, cuenta_id)
        if not cuenta:
            abort(404)
        owners = cuentas_mod.listar_owners(conn)
        bancos = cuentas_mod.listar_bancos(conn)
    return render_template(
        "partials/form_editar.html",
        cuenta=cuenta, owners=owners, bancos=bancos,
    )


@bp.route("/cuentas/<int:cuenta_id>", methods=["POST"])
def cuenta_actualizar(cuenta_id: int):
    form = request.form
    payload = {
        "alias": form.get("alias", "").strip() or None,
        "owner_code": form.get("owner_code"),
        "banco_code": form.get("banco_code"),
        "subtipo": form.get("subtipo"),  # 'corriente' | 'ahorro' (solo cuentas IBAN)
        "iban_full": form.get("iban_full"),
        "tarjeta_last4": form.get("tarjeta_last4"),
        "limite": form.get("limite"),
        "dia_cargo": form.get("dia_cargo"),
        "importe_total": form.get("importe_total"),
        "cuota_mensual": form.get("cuota_mensual"),
        "fecha_apertura": form.get("fecha_apertura"),
        "fecha_cierre": form.get("fecha_cierre"),
        "saldo_inicial": form.get("saldo_inicial"),
        "notas": form.get("notas"),
    }
    with db.connect() as conn:
        cuentas_mod.actualizar_cuenta(conn, cuenta_id, payload)
    return ("", 204, {"HX-Redirect": url_for("cuentas.cuenta_detalle", cuenta_id=cuenta_id)})


# ----- Importar movimientos -----


@bp.route("/cuentas/<int:cuenta_id>/importar")
def cuenta_importar_form(cuenta_id: int):
    with db.connect() as conn:
        cuenta = cuentas_mod.obtener_cuenta(conn, cuenta_id)
        if not cuenta:
            abort(404)
    formatos = [
        ("BBVA", "BBVA (.xlsx)"),
        ("CaixaBank / ImaginBank", "CaixaBank / ImaginBank (.xls)"),
        ("PDF", "Extracto en PDF (CaixaBank / ImaginBank y compatibles)"),
        ("CSV genérico", "CSV genérico (.csv)"),
    ]
    return render_template(
        "partials/form_importar.html",
        cuenta=cuenta, formatos=formatos,
    )


@bp.route("/cuentas/<int:cuenta_id>/importar", methods=["POST"])
def cuenta_importar(cuenta_id: int):
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return _render_import_result(cuenta_id, error="No se ha seleccionado ningún archivo.")

    suffix = Path(upload.filename).suffix.lower()
    if suffix not in (".csv", ".xlsx", ".xls", ".pdf"):
        return _render_import_result(cuenta_id, error=f"Formato no soportado: {suffix}")

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        upload.save(tmp.name)
        tmp_path = Path(tmp.name)

    adapter = detect_adapter(tmp_path)
    if adapter is None:
        tmp_path.unlink(missing_ok=True)
        return _render_import_result(
            cuenta_id,
            error="No se ha podido detectar el formato del archivo. Comprueba que sea un extracto de BBVA, CaixaBank, ImaginBank o un CSV.",
        )

    try:
        txs = adapter.parse(tmp_path)
    except Exception as e:
        tmp_path.unlink(missing_ok=True)
        return _render_import_result(cuenta_id, error=f"Error al leer el archivo: {e}")
    finally:
        tmp_path.unlink(missing_ok=True)

    with db.connect() as conn:
        res = mov_mod.insertar_movimientos(conn, cuenta_id, txs)
        # Escenario A: sugerir tags automáticamente sobre lo recién importado.
        try:
            from src.sugeridor import aplicar_motor
            aplicar_motor(conn, cuenta_id=cuenta_id, solo_sin_tag=True)
        except Exception:
            pass
        # Escenario A.2 · Pago de deudas 100% automático: en cuanto un movimiento
        # recibe el tag de una deuda (por el auto-tagueador), si su importe cuadra
        # con la cuota se registra el pago 'auto' sin pasos manuales. Idempotente.
        try:
            from src import deudas as _deudas_mod
            _deudas_mod.conciliar_pagos_cuenta(conn, cuenta_id)
        except Exception:
            pass

    return _render_import_result(
        cuenta_id,
        adapter_name=adapter.DISPLAY_NAME,
        total=len(txs),
        insertados=res["insertados"],
        sospechosos=res["sospechosos"],
        sospechosos_list=res["sospechosos_list"],
        errores=res["errores"],
    )


def _render_import_result(cuenta_id, **ctx):
    return render_template("partials/import_result.html", cuenta_id=cuenta_id, **ctx)


# ----- Revisión de duplicados sospechosos -----


@bp.route("/movimiento/aprobar/<int:tx_id>", methods=["POST"])
def movimiento_aprobar(tx_id: int):
    """'No es duplicado': confirma el movimiento (se integra al balance normal)."""
    with db.connect() as conn:
        res = mov_mod.aprobar_importacion(conn, tx_id)
    return {"ok": True, "id": tx_id, "accion": "aprobado", "confirmados": res["confirmados"]}


@bp.route("/cuentas/<int:cuenta_id>/duplicados/eliminar-todos", methods=["POST"])
def duplicados_eliminar_todos(cuenta_id: int):
    """Elimina de golpe TODOS los duplicados sospechosos (conserva los originales)."""
    with db.connect() as conn:
        n = mov_mod.eliminar_sospechosos(conn, cuenta_id)
    return {"ok": True, "eliminados": n}


@bp.route("/cuentas/<int:cuenta_id>/duplicados/aprobar-todos", methods=["POST"])
def duplicados_aprobar_todos(cuenta_id: int):
    """Confirma de golpe TODOS los sospechosos (no son duplicados: conserva ambos)."""
    with db.connect() as conn:
        n = mov_mod.aprobar_sospechosos(conn, cuenta_id)
    return {"ok": True, "confirmados": n}


@bp.route("/movimiento/eliminar/<int:tx_id>", methods=["POST"])
def movimiento_eliminar(tx_id: int):
    """'Es duplicado': borra el movimiento. Si su pareja queda sola, la confirma
    automáticamente (seguro anti-borrado-doble)."""
    with db.connect() as conn:
        res = mov_mod.eliminar_movimiento(conn, tx_id)
    return {"ok": True, "id": tx_id, "accion": "eliminado", "confirmados": res["confirmados"]}


# ----- Eliminar cuenta -----


@bp.route("/cuentas/<int:cuenta_id>/eliminar", methods=["POST"])
def cuenta_eliminar(cuenta_id: int):
    with db.connect() as conn:
        cuentas_mod.eliminar_cuenta(conn, cuenta_id)
    return redirect(url_for("cuentas.cuentas_view"))


# ----- Eliminar movimientos seleccionados -----


@bp.route("/cuentas/<int:cuenta_id>/movimientos/eliminar", methods=["POST"])
def movimientos_eliminar(cuenta_id: int):
    raw_ids = request.form.getlist("ids")
    try:
        ids = [int(x) for x in raw_ids if str(x).isdigit()]
    except ValueError:
        ids = []
    with db.connect() as conn:
        n = mov_mod.eliminar_movimientos(conn, cuenta_id, ids)
    return {"eliminados": n}


# ----- Etiquetado masivo (bulk tag) -----


@bp.route("/api/movimientos/bulk-tag", methods=["POST"])
def movimientos_bulk_tag():
    """Asigna el mismo tag (+ subtag opcional) a varios movimientos de golpe.

    Payload JSON: {transaction_ids: [..], tag_id: int, subtag_id: int|null}.
    Hace UNA sola UPDATE con `id IN (?,?,...)` (sin N+1), con parámetros
    enlazados (anti-inyección)."""
    data = request.get_json(silent=True) or {}

    # IDs válidos y únicos.
    ids = []
    for x in (data.get("transaction_ids") or []):
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            continue
    ids = list(dict.fromkeys(ids))
    if not ids:
        return {"ok": False, "error": "No hay movimientos seleccionados."}, 400

    def _intornone(v):
        try:
            return int(v) if v not in (None, "", "0", 0) else None
        except (TypeError, ValueError):
            return None

    tag_id = _intornone(data.get("tag_id"))
    subtag_id = _intornone(data.get("subtag_id"))
    if tag_id is None:
        return {"ok": False, "error": "Falta el tag principal."}, 400

    with db.connect() as conn:
        # El tag debe ser de primer nivel.
        padre = conn.execute(
            "SELECT id, parent_id FROM tags WHERE id = ?", (tag_id,)).fetchone()
        if not padre or padre["parent_id"] is not None:
            return {"ok": False, "error": "El tag debe ser de primer nivel."}, 400
        # El subtag debe colgar de ese tag; si no, se descarta.
        if subtag_id is not None:
            sub = conn.execute(
                "SELECT parent_id FROM tags WHERE id = ?", (subtag_id,)).fetchone()
            if not sub or sub["parent_id"] != tag_id:
                subtag_id = None

        # UPDATE masivo único (parámetros enlazados → seguro).
        ph = ",".join("?" * len(ids))
        cur = conn.execute(
            f"UPDATE transactions SET tag_id = ?, subtag_id = ?, "
            f"tag_status = 'aprobado' WHERE id IN ({ph})",
            [tag_id, subtag_id, *ids],
        )
        conn.commit()
        actualizados = cur.rowcount

    return {"ok": True, "actualizados": actualizados,
            "tag_id": tag_id, "subtag_id": subtag_id}


# ----- Descargar extracto CSV -----


@bp.route("/cuentas/<int:cuenta_id>/descargar")
def cuenta_descargar(cuenta_id: int):
    with db.connect() as conn:
        cuenta = cuentas_mod.obtener_cuenta(conn, cuenta_id)
        if not cuenta:
            abort(404)
        movs = mov_mod.listar_movimientos(conn, cuenta_id, limit=100000)

    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["fecha_operacion", "fecha_valor", "concepto", "observaciones",
                "importe", "saldo_post", "tipo"])
    for m in movs:
        w.writerow([
            m.fecha_operacion, m.fecha_valor or "", m.concepto,
            m.observaciones or "", f"{m.importe:.2f}".replace(".", ","),
            f"{m.saldo_post:.2f}".replace(".", ",") if m.saldo_post is not None else "",
            m.tipo or "",
        ])
    csv_text = "﻿" + buf.getvalue()  # BOM para Excel ES

    alias = (cuenta["alias"] or f"cuenta-{cuenta_id}").replace(" ", "_")
    filename = f"extracto_{alias}.csv"
    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@bp.route("/movimientos/<int:tx_id>/desglosar", methods=["POST"])
def movimiento_desglosar(tx_id: int):
    """Desglosa un recibo agrupado en N movimientos reales (split). El original se
    oculta (estado 'desglosado', importe 0) y nacen las líneas con sus tags. La
    suma de las líneas debe cuadrar EXACTAMENTE con el importe original."""
    import uuid
    data = request.get_json(silent=True) or {}
    lineas = data.get("lineas")
    if not isinstance(lineas, list) or len(lineas) < 2:
        return jsonify({"error": "Indica al menos 2 líneas de desglose."}), 400

    with db.connect() as conn:
        orig = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not orig:
            return jsonify({"error": "Movimiento inexistente."}), 404
        if orig["tiene_hijos"]:
            return jsonify({"error": "Este movimiento ya está desglosado."}), 400

        parsed, total = [], 0.0
        for ln in lineas:
            try:
                imp = round(float(str(ln.get("importe")).replace(",", ".")), 2)
            except (TypeError, ValueError):
                return jsonify({"error": "Hay una línea con importe inválido."}), 400
            if imp == 0:
                return jsonify({"error": "Hay una línea con importe 0."}), 400
            desc = (ln.get("descripcion") or "").strip() or orig["concepto"]
            tid = ln.get("tag_id")
            sid = ln.get("subtag_id")
            tid = int(tid) if str(tid or "").isdigit() else None
            sid = int(sid) if str(sid or "").isdigit() else None
            if tid is not None:
                p = conn.execute("SELECT parent_id FROM tags WHERE id = ?", (tid,)).fetchone()
                if not p or p["parent_id"] is not None:
                    return jsonify({"error": "Una línea tiene un tag inválido."}), 400
            if sid is not None:
                s = conn.execute("SELECT parent_id FROM tags WHERE id = ?", (sid,)).fetchone()
                if not s or s["parent_id"] != tid:
                    sid = None
            parsed.append((desc, imp, tid, sid))
            total += imp

        orig_imp = round(float(orig["importe"]), 2)
        if abs(total - orig_imp) > 0.005:
            return jsonify({"error": f"La suma de las líneas ({total:.2f} €) no coincide "
                                     f"con el importe original ({orig_imp:.2f} €)."}), 400

        # Insertar las líneas (heredan fecha y cuenta del original).
        for desc, imp, tid, sid in parsed:
            conn.execute(
                """INSERT INTO transactions
                    (cuenta_id, fecha_operacion, fecha_valor, concepto, observaciones,
                     importe, tipo, hash_dedup, tag_id, subtag_id, tag_status,
                     estado_importacion, split_de)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmado', ?)""",
                (orig["cuenta_id"], orig["fecha_operacion"], orig["fecha_valor"], desc,
                 f"Desglose de #{tx_id}", imp, orig["tipo"], "split-" + uuid.uuid4().hex,
                 tid, sid, ("aprobado" if tid else None), tx_id),
            )

        # Modelo Padre/Hijos: el ORIGINAL se mantiene INTACTO (importe, fecha,
        # descripción, tag); solo se marca como padre. Sus importes se ignoran en
        # las agregaciones (que leen los hijos), evitando duplicar.
        conn.execute(
            "UPDATE transactions SET tiene_hijos = 1 WHERE id = ?", (tx_id,)
        )
    return jsonify({"ok": True, "n": len(parsed)})


@bp.route("/movimientos/<int:tx_id>/quitar-desglose", methods=["POST"])
def movimiento_quitar_desglose(tx_id: int):
    """Deshace un desglose: borra las líneas hijas y restaura el movimiento
    original como un único movimiento con su tag (no se toca importe/fecha/tag del
    padre, solo se quita la marca tiene_hijos)."""
    with db.connect() as conn:
        orig = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if not orig:
            return jsonify({"error": "Movimiento inexistente."}), 404
        if not orig["tiene_hijos"]:
            return jsonify({"error": "Este movimiento no está desglosado."}), 400
        n = conn.execute(
            "DELETE FROM transactions WHERE split_de = ?", (tx_id,)
        ).rowcount
        conn.execute(
            "UPDATE transactions SET tiene_hijos = 0 WHERE id = ?", (tx_id,)
        )
    return jsonify({"ok": True, "n": n})
