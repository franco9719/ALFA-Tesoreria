"""Motor de Conciliación de Traspasos Internos (tag «Entre cuentas»).

Empareja matemáticamente cada Salida (negativa) con su Entrada (positiva) para
garantizar que el saldo neto de los traspasos de la pareja es 0. Los vínculos
1:1 se persisten en `transfer_links`.
"""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from src import db
from src import conciliacion as conc

bp = Blueprint("traspasos", __name__)


@bp.route("/api/traspasos/datos")
def traspasos_datos():
    """Carga del modal: parejas casadas + huérfanos, pre-agrupados por vínculo."""
    with db.connect() as conn:
        data = conc.cargar_traspasos(conn)
    return jsonify(data)


@bp.route("/api/traspasos/auto-conciliar", methods=["POST"])
def traspasos_auto_conciliar():
    """Dispara el Auto-Matcher y devuelve la vista ya re-agrupada."""
    with db.connect() as conn:
        res = conc.auto_conciliar(conn)
        data = conc.cargar_traspasos(conn)
    return jsonify({**res, **data})


@bp.route("/api/traspasos/vincular", methods=["POST"])
def traspasos_vincular():
    """Empareja manualmente dos huérfanos (la sugerencia proactiva del modal).
    Payload JSON: {salida_id, entrada_id}. Devuelve la vista re-agrupada."""
    data = request.get_json(silent=True) or {}
    try:
        salida_id = int(data["salida_id"])
        entrada_id = int(data["entrada_id"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"ok": False, "error": "Faltan IDs."}), 400
    with db.connect() as conn:
        try:
            conc.vincular_pareja(conn, salida_id, entrada_id)
            conn.commit()
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        d = conc.cargar_traspasos(conn)
    return jsonify({"ok": True, **d})


@bp.route("/api/traspasos/desvincular/<int:link_id>", methods=["POST"])
def traspasos_desvincular(link_id: int):
    """Deshace una pareja concreta (vuelven a huérfanos)."""
    with db.connect() as conn:
        conc.desvincular(conn, link_id)
        data = conc.cargar_traspasos(conn)
    return jsonify({"ok": True, **data})
