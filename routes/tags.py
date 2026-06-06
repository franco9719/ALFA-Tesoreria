from __future__ import annotations

from flask import (Blueprint, render_template, request, redirect, url_for, jsonify)

from src import db
from src import tags as tags_mod

bp = Blueprint("tags", __name__)


@bp.route("/tags/admin")
def tags_admin():
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT
                t.id, t.code, t.display_name, t.color,
                t.parent_id, t.is_visible, t.es_ingreso, t.es_gasto, t.keywords,
                p.display_name AS parent_display,
                (SELECT COUNT(*) FROM transactions tx
                 WHERE tx.tag_id = t.id OR tx.subtag_id = t.id) AS n_tx
            FROM tags t
            LEFT JOIN tags p ON p.id = t.parent_id
            ORDER BY
                COALESCE(p.display_name, t.display_name) ASC,
                t.parent_id IS NULL DESC,
                t.display_name ASC
            """
        ).fetchall()
        tags_list = [dict(r) for r in rows]

    stats = {
        "visibles": sum(1 for t in tags_list if t["parent_id"] is None and t["is_visible"]),
        "ocultos":  sum(1 for t in tags_list if t["parent_id"] is None and not t["is_visible"]),
        "subtags":  sum(1 for t in tags_list if t["parent_id"] is not None),
    }
    return render_template(
        "tags_admin.html",
        active_nav=("mas", "tags"),
        tags=tags_list,
        stats=stats,
    )


@bp.route("/tags/<int:tag_id>/visible", methods=["POST"])
def tag_toggle_visible(tag_id: int):
    """Toggle de visibilidad ("Activo")."""
    valor = 1 if request.form.get("is_visible", "0") == "1" else 0
    with db.connect() as conn:
        conn.execute(
            "UPDATE tags SET is_visible = ? WHERE id = ?",
            (valor, tag_id),
        )
        conn.commit()
    return redirect(url_for("tags.tags_admin"))


@bp.route("/tags/<int:tag_id>/es-gasto", methods=["POST"])
def tag_toggle_es_gasto(tag_id: int):
    """Toggle del flag es_gasto."""
    valor = 1 if request.form.get("es_gasto", "0") == "1" else 0
    with db.connect() as conn:
        conn.execute(
            "UPDATE tags SET es_gasto = ? WHERE id = ?",
            (valor, tag_id),
        )
        conn.commit()
    return redirect(url_for("tags.tags_admin"))


@bp.route("/tags/crear", methods=["POST"])
def tag_crear():
    """Crea un nuevo tag (parent o subtag) desde el formulario de /tags/admin.

    Form fields:
      - display_name (required)
      - color (hex)
      - parent_id (vacío para parent, o id de otro tag para subtag)
      - es_ingreso, es_gasto, is_visible (checkboxes)
    """
    from src.tags import _slugify
    name = (request.form.get("display_name") or "").strip()
    if not name:
        return redirect(url_for("tags.tags_admin"))

    color = request.form.get("color") or "#94a3b8"
    parent_id_raw = request.form.get("parent_id") or ""
    parent_id: int | None = None
    if parent_id_raw.isdigit():
        parent_id = int(parent_id_raw)

    es_ingreso = 1 if request.form.get("es_ingreso") else 0
    es_gasto = 1 if request.form.get("es_gasto") else 0
    is_visible = 1 if request.form.get("is_visible", "1") else 0

    code = _slugify(name)
    with db.connect() as conn:
        # Si es subtag y el parent es Ingreso, heredamos el color del parent
        if parent_id:
            p = conn.execute(
                "SELECT color FROM tags WHERE id = ?", (parent_id,)
            ).fetchone()
            if p and p["color"]:
                color = p["color"]
        # Si el code ya existe, no creamos duplicado
        existing = conn.execute(
            "SELECT id FROM tags WHERE code = ?", (code,)
        ).fetchone()
        if existing:
            return redirect(url_for("tags.tags_admin"))
        conn.execute(
            """
            INSERT INTO tags (code, display_name, color, parent_id,
                              es_ingreso, es_gasto, is_visible, is_default)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (code, name, color, parent_id, es_ingreso, es_gasto, is_visible),
        )
        conn.commit()
    return redirect(url_for("tags.tags_admin"))


@bp.route("/tags/<int:tag_id>/actualizar", methods=["POST"])
def tag_actualizar(tag_id: int):
    """Edición en caliente de un tag: nombre, color y tag general (parent).
    Recibe JSON, valida (sin ciclos en la jerarquía) y devuelve el tag
    actualizado para refrescar la fila sin recargar la página."""
    data = request.get_json(silent=True) or {}
    nombre = (data.get("display_name") or "").strip()
    color = (data.get("color") or "").strip() or "#94a3b8"
    parent_raw = data.get("parent_id")
    parent_id = int(parent_raw) if str(parent_raw or "").isdigit() else None

    if not nombre:
        return jsonify({"error": "El nombre no puede estar vacío."}), 400
    if parent_id == tag_id:
        return jsonify({"error": "Un tag no puede ser su propio padre."}), 400

    with db.connect() as conn:
        actual = conn.execute("SELECT id FROM tags WHERE id = ?", (tag_id,)).fetchone()
        if not actual:
            return jsonify({"error": "Tag inexistente."}), 404
        if parent_id is not None:
            padre = conn.execute(
                "SELECT id, parent_id FROM tags WHERE id = ?", (parent_id,)
            ).fetchone()
            if not padre:
                return jsonify({"error": "El tag general indicado no existe."}), 400
            # El padre debe ser de primer nivel (evita jerarquías de 3 niveles)
            if padre["parent_id"] is not None:
                return jsonify({"error": "El tag general debe ser de primer nivel."}), 400
            # Evitar ciclo: el nuevo padre no puede ser un hijo del propio tag
            hijos = {r["id"] for r in conn.execute(
                "SELECT id FROM tags WHERE parent_id = ?", (tag_id,)
            ).fetchall()}
            if parent_id in hijos:
                return jsonify({"error": "Esa reasignación crearía un ciclo."}), 400

        conn.execute(
            "UPDATE tags SET display_name = ?, color = ?, parent_id = ? WHERE id = ?",
            (nombre, color, parent_id, tag_id),
        )
        parent_display = None
        if parent_id is not None:
            p = conn.execute(
                "SELECT display_name FROM tags WHERE id = ?", (parent_id,)
            ).fetchone()
            parent_display = p["display_name"] if p else None
        conn.commit()

    return jsonify({"ok": True, "tag": {
        "id": tag_id, "display_name": nombre, "color": color,
        "parent_id": parent_id, "parent_display": parent_display,
    }})


@bp.route("/tags/<int:tag_id>/eliminar", methods=["POST"])
def tag_eliminar(tag_id: int):
    """Elimina un tag SI no tiene transacciones asociadas (y borra subtags
    hijos también, también solo si están vacíos)."""
    with db.connect() as conn:
        n_tx = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE tag_id = ? OR subtag_id = ?",
            (tag_id, tag_id),
        ).fetchone()[0]
        if n_tx > 0:
            # No borrar — tiene movimientos asociados
            return redirect(url_for("tags.tags_admin"))
        # Eliminar subtags hijos que no tengan transacciones tampoco
        hijos = conn.execute(
            "SELECT id FROM tags WHERE parent_id = ?", (tag_id,)
        ).fetchall()
        for h in hijos:
            n_h = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE tag_id = ? OR subtag_id = ?",
                (h["id"], h["id"]),
            ).fetchone()[0]
            if n_h == 0:
                conn.execute("DELETE FROM tags WHERE id = ?", (h["id"],))
        conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
        conn.commit()
    return redirect(url_for("tags.tags_admin"))


# ============================================================================
# RETOS — Objetivos de ahorro (individuales o en pareja)
# ============================================================================


@bp.route("/tags", methods=["GET"])
def tags_list():
    with db.connect() as conn:
        return {"tags": tags_mod.listar_tags(conn)}


@bp.route("/tags", methods=["POST"])
def tag_create():
    name = (request.form.get("display_name") or "").strip()
    color = request.form.get("color") or None
    if not name:
        return ("Nombre vacío", 400)
    with db.connect() as conn:
        tag = tags_mod.crear_tag(conn, name, color)
    return tag


@bp.route("/tags/<int:tag_id>/keywords", methods=["POST"])
def tag_keywords(tag_id: int):
    """Guarda las palabras clave / sinónimos de un tag (motor semántico)."""
    kw = (request.form.get("keywords") or "").strip() or None
    with db.connect() as conn:
        conn.execute("UPDATE tags SET keywords = ? WHERE id = ?", (kw, tag_id))
        conn.commit()
    return redirect(url_for("tags.tags_admin"))


# ============================================================================
# API JSON · Auditoría de un tag (drill-down de movimientos + edición inline)
# ============================================================================
@bp.route("/tags/<int:tag_id>/movimientos")
def tag_movimientos(tag_id: int):
    """Lista TODOS los movimientos reales (de cualquier cuenta) asignados a este
    tag o subtag, + las opciones de tag/subtag para el selector de edición."""
    with db.connect() as conn:
        tag = conn.execute(
            "SELECT id, display_name, es_transferencia FROM tags WHERE id = ?", (tag_id,)
        ).fetchone()
        if not tag:
            return jsonify({"error": "Tag inexistente"}), 404

        # Tags (parents) y subtags por parent → para los DOS selectores en cascada
        # (mismo esquema que el tagueo de movimientos en Cuentas).
        tdefs = conn.execute(
            "SELECT id, display_name, parent_id FROM tags WHERE is_visible = 1 "
            "ORDER BY display_name"
        ).fetchall()
        parents = [{"id": t["id"], "display_name": t["display_name"]}
                   for t in tdefs if t["parent_id"] is None]
        subtags_por_parent: dict[int, list] = {}
        for t in tdefs:
            if t["parent_id"] is not None:
                subtags_por_parent.setdefault(t["parent_id"], []).append(
                    {"id": t["id"], "display_name": t["display_name"]})

        rows = conn.execute(
            """SELECT t.id, t.fecha_operacion, t.concepto, t.importe,
                      c.alias AS cuenta, t.tag_id, t.subtag_id
               FROM transactions t JOIN cuentas c ON c.id = t.cuenta_id
               WHERE t.tag_id = ? OR t.subtag_id = ?
               ORDER BY t.fecha_operacion DESC, t.id DESC
               LIMIT 1000""",
            (tag_id, tag_id),
        ).fetchall()
        movimientos = [{
            "id": r["id"], "fecha": r["fecha_operacion"], "concepto": r["concepto"],
            "cuenta": r["cuenta"], "importe": round(float(r["importe"]), 2),
            "tag_id": r["tag_id"], "subtag_id": r["subtag_id"],
        } for r in rows]

    return jsonify({
        "tag": {"id": tag["id"], "display_name": tag["display_name"],
                "es_transferencia": bool(tag["es_transferencia"])},
        "count": len(movimientos),
        "parents": parents,
        "subtags_por_parent": subtags_por_parent,
        "movimientos": movimientos,
    })


@bp.route("/tags/movimiento/<int:tx_id>/asignar", methods=["POST"])
def tag_movimiento_asignar(tx_id: int):
    """Reasigna tag + subtag de UN movimiento (edición inline del modal, dos
    campos). Recibe JSON {tag_id, subtag_id}; valida la jerarquía."""
    data = request.get_json(silent=True) or {}

    def _intornone(v):
        if v in (None, "", "0", 0):
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    tag_id = _intornone(data.get("tag_id"))
    subtag_id = _intornone(data.get("subtag_id"))

    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM transactions WHERE id = ?", (tx_id,)).fetchone():
            return jsonify({"error": "Movimiento inexistente"}), 404

        if tag_id is None:
            conn.execute(
                "UPDATE transactions SET tag_id = NULL, subtag_id = NULL, tag_status = NULL "
                "WHERE id = ?", (tx_id,))
            return jsonify({"ok": True})

        padre = conn.execute("SELECT id, parent_id FROM tags WHERE id = ?", (tag_id,)).fetchone()
        if not padre or padre["parent_id"] is not None:
            return jsonify({"error": "El tag debe ser de primer nivel."}), 400

        if subtag_id is not None:
            sub = conn.execute("SELECT parent_id FROM tags WHERE id = ?", (subtag_id,)).fetchone()
            if not sub or sub["parent_id"] != tag_id:
                subtag_id = None   # subtag no pertenece a ese tag → lo descartamos

        conn.execute(
            "UPDATE transactions SET tag_id = ?, subtag_id = ?, tag_status = 'aprobado' "
            "WHERE id = ?", (tag_id, subtag_id, tx_id))
    return jsonify({"ok": True})
