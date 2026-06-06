from __future__ import annotations

from flask import (Blueprint, render_template, request, redirect, url_for, abort)

from src import db
from src import tags as tags_mod

bp = Blueprint("retos", __name__)


@bp.route("/tesoreria/retos/<int:reto_id>/editar")
def retos_editar_form(reto_id: int):
    from src import retos as retos_mod
    with db.connect() as conn:
        reto = retos_mod.obtener_reto(conn, reto_id)
        if not reto:
            abort(404)
        owners = conn.execute(
            "SELECT id, code, display_name FROM owners "
            "WHERE code IN ('ALBA', 'FRANCO') ORDER BY sort_order"
        ).fetchall()
        tags_padres = tags_mod.listar_tags_padres(conn)
        subtags_por_parent = tags_mod.listar_subtags_por_parent(conn)
    return render_template(
        "retos_form.html",
        active_nav=("tesoreria", "retos"),
        owners=[dict(o) for o in owners],
        tags_padres=tags_padres,
        subtags_por_parent=subtags_por_parent,
        reto=reto,
    )


@bp.route("/tesoreria/retos/<int:reto_id>", methods=["POST"])
def retos_actualizar(reto_id: int):
    from src import retos as retos_mod
    form = request.form
    payload = {
        "nombre": form.get("nombre", "").strip(),
        "descripcion": form.get("descripcion") or "",
        "icono": form.get("icono") or None,
        "color": form.get("color") or "#3b82f6",
        "precio_total": float(form.get("precio_total", "0").replace(",", ".")),
        "fecha_objetivo": form.get("fecha_objetivo") or None,
        "reparto_conjunto": form.get("reparto_conjunto") or None,
        "ahorrado_individual": float((form.get("ahorrado_individual") or "0").replace(",", ".")),
        "ahorrado_alba": float((form.get("ahorrado_alba") or "0").replace(",", ".")),
        "ahorrado_franco": float((form.get("ahorrado_franco") or "0").replace(",", ".")),
        "tag_id": int(form["tag_id"]) if form.get("tag_id") else None,
        "subtag_id": int(form["subtag_id"]) if form.get("subtag_id") else None,
        "palabras_clave": form.get("palabras_clave") or None,
    }
    with db.connect() as conn:
        retos_mod.actualizar_reto(conn, reto_id, payload)
    return redirect(url_for("retos.retos_view"))


@bp.route("/tesoreria/retos")
def retos_view():
    from src import retos as retos_mod
    filtro = request.args.get("tipo")  # 'individual' | 'conjunto' | None
    tipo = filtro if filtro in ("individual", "conjunto") else None
    incluir_completados = request.args.get("completados", "1") == "1"
    with db.connect() as conn:
        retos = retos_mod.listar_retos(conn, tipo=tipo, incluir_completados=incluir_completados)
        owners = conn.execute("SELECT id, code, display_name FROM owners ORDER BY sort_order").fetchall()
    return render_template(
        "retos.html",
        active_nav=("tesoreria", "retos"),
        retos=retos,
        owners=[dict(o) for o in owners],
        filtro_tipo=filtro or "",
    )


@bp.route("/tesoreria/retos/nuevo")
def retos_nuevo_form():
    with db.connect() as conn:
        owners = conn.execute(
            "SELECT id, code, display_name FROM owners "
            "WHERE code IN ('ALBA', 'FRANCO') ORDER BY sort_order"
        ).fetchall()
        tags_padres = tags_mod.listar_tags_padres(conn)
        subtags_por_parent = tags_mod.listar_subtags_por_parent(conn)
    return render_template(
        "retos_form.html",
        active_nav=("tesoreria", "retos"),
        owners=[dict(o) for o in owners],
        tags_padres=tags_padres,
        subtags_por_parent=subtags_por_parent,
        reto=None,
    )


@bp.route("/tesoreria/retos", methods=["POST"])
def retos_crear():
    from src import retos as retos_mod
    form = request.form
    tipo = form.get("tipo_reto", "individual")
    try:
        creador = int(form.get("creado_por_owner_id"))
    except (TypeError, ValueError):
        return ("Falta owner", 400)
    payload = {
        "nombre": form.get("nombre", "").strip(),
        "descripcion": form.get("descripcion") or "",
        "icono": form.get("icono") or None,
        "color": form.get("color") or "#3b82f6",
        "precio_total": float(form.get("precio_total", "0").replace(",", ".")),
        "fecha_objetivo": form.get("fecha_objetivo") or None,
        "tipo_reto": tipo,
        "creado_por_owner_id": creador,
        "reparto_conjunto": form.get("reparto_conjunto") if tipo == "conjunto" else None,
        "ahorrado_individual": float((form.get("ahorrado_individual") or "0").replace(",", ".")),
        "ahorrado_alba": float((form.get("ahorrado_alba") or "0").replace(",", ".")),
        "ahorrado_franco": float((form.get("ahorrado_franco") or "0").replace(",", ".")),
        "tag_id": form.get("tag_id") or None,
        "subtag_id": form.get("subtag_id") or None,
        "palabras_clave": form.get("palabras_clave") or None,
    }
    if not payload["nombre"]:
        return ("Falta nombre", 400)
    with db.connect() as conn:
        retos_mod.crear_reto(conn, payload)
    return redirect(url_for("retos.retos_view"))


@bp.route("/tesoreria/retos/<int:reto_id>/aportar", methods=["POST"])
def retos_aportar(reto_id: int):
    from src import retos as retos_mod
    importe = float((request.form.get("importe") or "0").replace(",", "."))
    quien = request.form.get("quien", "individual")
    if importe <= 0:
        return redirect(url_for("retos.retos_view"))
    with db.connect() as conn:
        retos_mod.aportar(conn, reto_id, importe, quien=quien)
    return redirect(url_for("retos.retos_view"))


@bp.route("/tesoreria/retos/<int:reto_id>/eliminar", methods=["POST"])
def retos_eliminar(reto_id: int):
    from src import retos as retos_mod
    with db.connect() as conn:
        retos_mod.eliminar_reto(conn, reto_id)
    return redirect(url_for("retos.retos_view"))


@bp.route("/tesoreria/retos/matcher", methods=["POST"])
def retos_run_matcher():
    """Dispara el matcher de retos: busca en transacciones reales conceptos
    que matcheen con palabras_clave de retos activos y los marca completados."""
    from src import retos as retos_mod
    with db.connect() as conn:
        res = retos_mod.verificar_completados(conn)
    return res


# Compatibilidad: el enlace antiguo /tesoreria/pagos-cobros redirige a retos
