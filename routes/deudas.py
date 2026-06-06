from __future__ import annotations

from flask import (Blueprint, render_template, request, redirect, url_for, abort)

from src import db
from src import cuentas as cuentas_mod
from src import tags as tags_mod

bp = Blueprint("deudas", __name__)


@bp.route("/tesoreria/deudas")
def deudas_view():
    from src import deudas as deudas_mod
    filtro = request.args.get("estado")  # 'activa' | 'liquidada' | None
    estado = filtro if filtro in ("activa", "liquidada") else None
    with db.connect() as conn:
        deudas = deudas_mod.listar_deudas(conn, estado=estado)
    return render_template(
        "deudas.html",
        active_nav=("tesoreria", "deudas"),
        deudas=deudas,
        filtro_estado=filtro or "",
    )


def _deudas_form_ctx(conn):
    cuentas = cuentas_mod.listar_cuentas(conn)
    return {
        "cuentas": [{"id": c.id, "alias": c.alias, "tipo": c.tipo} for c in cuentas],
        "tags_padres": tags_mod.listar_tags_padres(conn),
        "subtags_por_parent": tags_mod.listar_subtags_por_parent(conn),
    }


@bp.route("/tesoreria/deudas/nueva")
def deudas_nuevo_form():
    with db.connect() as conn:
        ctx = _deudas_form_ctx(conn)
    return render_template("partials/deuda_form_modal.html",
                           active_nav=("tesoreria", "deudas"), deuda=None, **ctx)


@bp.route("/tesoreria/deudas", methods=["POST"])
def deudas_crear():
    from src import deudas as deudas_mod
    form = request.form
    payload = _deuda_payload(form)
    if not payload["nombre_deuda"] or payload["cuota_mensual"] <= 0 or payload["meses_totales"] <= 0:
        return ("Falta nombre, cuota o plazo", 400)
    with db.connect() as conn:
        deudas_mod.crear_deuda(conn, payload)
    return redirect(url_for("deudas.deudas_view"))


@bp.route("/tesoreria/deudas/<int:deuda_id>/editar")
def deudas_editar_form(deuda_id: int):
    from src import deudas as deudas_mod
    with db.connect() as conn:
        deuda = deudas_mod.obtener_deuda(conn, deuda_id)
        if not deuda:
            abort(404)
        ctx = _deudas_form_ctx(conn)
    return render_template("partials/deuda_form_modal.html",
                           active_nav=("tesoreria", "deudas"), deuda=deuda, **ctx)


@bp.route("/tesoreria/deudas/<int:deuda_id>", methods=["POST"])
def deudas_actualizar(deuda_id: int):
    from src import deudas as deudas_mod
    payload = _deuda_payload(request.form)
    with db.connect() as conn:
        deudas_mod.actualizar_deuda(conn, deuda_id, payload)
    return redirect(url_for("deudas.deudas_view"))


@bp.route("/tesoreria/deudas/<int:deuda_id>/pagar", methods=["POST"])
def deudas_pagar(deuda_id: int):
    """Registro manual de un pago / amortización anticipada."""
    from src import deudas as deudas_mod
    importe = float((request.form.get("importe") or "0").replace(",", "."))
    if importe <= 0:
        return redirect(url_for("deudas.deudas_view"))
    with db.connect() as conn:
        deudas_mod.registrar_pago(conn, deuda_id, importe, tipo="manual")
    return redirect(url_for("deudas.deudas_view"))


@bp.route("/tesoreria/deudas/<int:deuda_id>/eliminar", methods=["POST"])
def deudas_eliminar(deuda_id: int):
    from src import deudas as deudas_mod
    with db.connect() as conn:
        deudas_mod.eliminar_deuda(conn, deuda_id)
    return redirect(url_for("deudas.deudas_view"))


@bp.route("/tesoreria/deudas/matcher", methods=["POST"])
def deudas_run_matcher():
    """Propone movimientos cuyo importe coincide con la cuota de cada deuda
    activa (sugiere su tag/subtag para que el usuario los apruebe)."""
    from src import deudas as deudas_mod
    with db.connect() as conn:
        res = deudas_mod.proponer_pagos(conn)
    return res


def _deuda_payload(form) -> dict:
    def _f(v):
        return float((v or "0").replace(",", ".")) if v not in (None, "") else 0.0
    def _i(v):
        try:
            return int(float(str(v).replace(",", "."))) if v not in (None, "") else 0
        except ValueError:
            return 0
    return {
        "nombre_deuda": form.get("nombre_deuda", "").strip(),
        "descripcion": form.get("descripcion") or "",
        "icono": form.get("icono") or None,
        "color": form.get("color") or "#dc2626",
        # Entradas simples: cuota + plazo total + meses ya pagados + inicio.
        "cuota_mensual": _f(form.get("cuota_mensual")),
        "meses_totales": _i(form.get("meses_totales")),
        "meses_pagados": _i(form.get("meses_pagados")),
        "fecha_inicio": form.get("fecha_inicio") or None,
        "cuenta_corriente_id": form.get("cuenta_corriente_id") or None,
        "tag_id": form.get("tag_id") or None,
        "subtag_id": form.get("subtag_id") or None,
    }


# ---------------------------------------------------------------------------
# Modal "Añadir cuenta" — HTMX fragments
# ---------------------------------------------------------------------------
