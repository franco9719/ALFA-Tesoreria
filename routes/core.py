from __future__ import annotations

import io

from flask import (Blueprint, render_template, request, redirect, url_for, Response)

from src import db

bp = Blueprint("core", __name__)


@bp.route("/")
def home():
    return redirect(url_for("core.inicio_view"))


def _mes_anterior(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


@bp.route("/inicio")
def inicio_view():
    """Centro de mandos: salud rápida, accesos directos y radar de atención."""
    from datetime import date
    from src import cuentas as cuentas_mod
    from src import tesoreria_kpis as kpis_mod
    from src import forecast_drill

    hoy = date.today()
    ym_act = f"{hoy.year:04d}-{hoy.month:02d}"
    y_prev, m_prev = _mes_anterior(hoy.year, hoy.month)
    ym_prev = f"{y_prev:04d}-{m_prev:02d}"
    MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
             "agosto", "septiembre", "octubre", "noviembre", "diciembre"]

    with db.connect() as conn:
        cuentas = cuentas_mod.listar_cuentas(conn)
        saldo_consol = kpis_mod.saldo_consolidado(conn, cuentas)

        # Cuentas técnicas (ajustes) fuera de los KPIs de dinero real.
        tecnicas = [r["id"] for r in conn.execute(
            "SELECT id FROM cuentas WHERE notas = '__ajustes_tecnicos__'").fetchall()]
        ph = ",".join("?" * len(tecnicas)) if tecnicas else ""
        excl = f" AND t.cuenta_id NOT IN ({ph})" if tecnicas else ""

        # --- Gasto del mes actual vs anterior (salidas reales) ---
        filas = conn.execute(
            f"""
            SELECT substr(t.fecha_operacion,1,7) AS ym,
                   COALESCE(SUM(CASE WHEN t.importe < 0 THEN -t.importe END),0) AS salidas
            FROM transactions t
            WHERE substr(t.fecha_operacion,1,7) IN (?, ?)
              AND COALESCE(t.tiene_hijos,0) = 0{excl}
            GROUP BY ym
            """,
            [ym_act, ym_prev, *tecnicas],
        ).fetchall()
        gmap = {r["ym"]: float(r["salidas"]) for r in filas}
        gasto_actual = round(gmap.get(ym_act, 0.0), 2)
        gasto_prev = round(gmap.get(ym_prev, 0.0), 2)
        if gasto_prev > 0:
            gasto_delta = round((gasto_actual - gasto_prev) / gasto_prev * 100)
        else:
            gasto_delta = None

        # --- Últimos 5 movimientos detectados ---
        recientes = conn.execute(
            f"""
            SELECT t.id, t.fecha_operacion, t.concepto, t.importe,
                   c.alias AS cuenta_alias, b.color AS banco_color, b.initial AS banco_initial,
                   tg.display_name AS tag_name, tg.color AS tag_color
            FROM transactions t
            JOIN cuentas c ON c.id = t.cuenta_id
            JOIN bancos b ON b.id = c.banco_id
            LEFT JOIN tags tg ON tg.id = COALESCE(t.subtag_id, t.tag_id)
            WHERE COALESCE(t.tiene_hijos,0) = 0 AND c.estado = 'activa'{excl}
            ORDER BY t.fecha_operacion DESC, t.id DESC
            LIMIT 5
            """,
            list(tecnicas),
        ).fetchall()
        ultimos = [dict(r) for r in recientes]

        # --- Próximos cobros (radar de tesorería): 3 pendientes más cercanos ---
        teso = forecast_drill.previsiones_tesoreria(conn, dias=10)

        # --- Margen de Disfrute del mes en curso ---
        from src import pocket as pocket_mod
        pocket = pocket_mod.margen_disfrute(conn, hoy.year, hoy.month)

    proximos = []
    for g in teso.get("grupos", []):
        for card in g["cuentas"]:
            for it in (card.get("deudas", []) + card.get("programados", [])):
                if it.get("estado") == "pendiente" and it.get("fecha", "") >= hoy.isoformat():
                    proximos.append({**it, "cuenta_alias": card["alias"]})
    proximos.sort(key=lambda x: x["fecha"])
    proximos = proximos[:3]

    return render_template(
        "inicio.html",
        active_nav=("inicio", None),
        saldo_consolidado=saldo_consol,
        n_cuentas=len(cuentas),
        gasto_actual=gasto_actual,
        gasto_prev=gasto_prev,
        gasto_delta=gasto_delta,
        mes_actual_nombre=MESES[hoy.month - 1],
        mes_prev_nombre=MESES[m_prev - 1],
        ultimos=ultimos,
        proximos=proximos,
        pocket=pocket,
    )


@bp.route("/tesoreria/pagos-cobros")
def pagos_cobros_view():
    return redirect(url_for("retos.retos_view"))


# ============================================================================
# DEUDAS — Gestión y amortización de pasivos (espejo invertido de Retos)
# ============================================================================


@bp.route("/feedback", methods=["POST"])
def feedback_crear():
    """Guarda una nota del buzón de sugerencias flotante. Acepta JSON o form."""
    data = request.get_json(silent=True) or request.form
    texto = (data.get("texto") or "").strip()
    contexto = (data.get("contexto") or "").strip() or None
    if not texto:
        return {"ok": False, "error": "vacío"}, 400
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO feedback (texto, contexto) VALUES (?, ?)",
            (texto, contexto),
        )
        conn.commit()
    return {"ok": True}


def _listar_feedback(conn, estado: str):
    """Devuelve filas de feedback según el filtro de estado."""
    where = ""
    if estado == "activos":
        where = "WHERE archivado = 0"
    elif estado == "archivados":
        where = "WHERE archivado = 1"
    return conn.execute(
        f"SELECT id, texto, contexto, archivado, created_at "
        f"FROM feedback {where} ORDER BY archivado ASC, created_at DESC"
    ).fetchall()


@bp.route("/sugerencias")
def sugerencias_view():
    estado = request.args.get("ver", "activos")  # 'activos' | 'archivados' | 'todos'
    with db.connect() as conn:
        rows = _listar_feedback(conn, estado)
        n_activos = conn.execute(
            "SELECT COUNT(*) FROM feedback WHERE archivado = 0"
        ).fetchone()[0]
    return render_template(
        "sugerencias.html",
        active_nav=("mas", "sugerencias"),
        feedback=[dict(r) for r in rows],
        ver=estado,
        n_activos=n_activos,
    )


# Alias antiguo por compatibilidad con marcadores guardados.


@bp.route("/configuracion")
def configuracion_view():
    return redirect(url_for("core.sugerencias_view"))


def _fmt_fecha(s: str) -> str:
    """'2026-05-29 19:19:00' -> '29/05/2026 19:19'."""
    if not s:
        return ""
    return f"{s[8:10]}/{s[5:7]}/{s[0:4]} {s[11:16]}".strip()


@bp.route("/sugerencias/export.xlsx")
def sugerencias_export_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    estado = request.args.get("ver", "todos")
    with db.connect() as conn:
        rows = _listar_feedback(conn, estado)

    wb = Workbook()
    ws = wb.active
    ws.title = "Sugerencias"
    headers = ["Fecha", "Sugerencia", "Pantalla", "Estado"]
    ws.append(headers)
    head_fill = PatternFill("solid", fgColor="2563EB")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
        c.alignment = Alignment(vertical="center")
    for r in rows:
        ws.append([
            _fmt_fecha(r["created_at"]),
            r["texto"],
            r["contexto"] or "",
            "Archivada" if r["archivado"] else "Activa",
        ])
    widths = [18, 70, 22, 12]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[chr(64 + i)].width = w
    for row in ws.iter_rows(min_row=2):
        row[1].alignment = Alignment(wrap_text=True, vertical="top")

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return Response(
        buf.getvalue(),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="sugerencias_alfa.xlsx"'},
    )


@bp.route("/sugerencias/export.pdf")
def sugerencias_export_pdf():
    from fpdf import FPDF
    estado = request.args.get("ver", "todos")
    with db.connect() as conn:
        rows = _listar_feedback(conn, estado)

    def latin(s: str) -> str:
        """fpdf2 con fuentes core usa latin-1: conserva acentos, sustituye € y
        cualquier carácter fuera de rango (emojis) por equivalentes seguros."""
        s = (s or "").replace("€", "EUR").replace("•", "-").replace("→", "->")
        return s.encode("latin-1", "replace").decode("latin-1")

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, latin("ALFA · Buzón de sugerencias"), ln=True)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(120, 120, 120)
    pdf.cell(0, 6, latin(f"{len(rows)} sugerencia(s) · exportado desde ALFA-Tesorería"), ln=True)
    pdf.ln(3)

    for i, r in enumerate(rows, start=1):
        meta = _fmt_fecha(r["created_at"])
        if r["contexto"]:
            meta += f"  ·  {r['contexto']}"
        if r["archivado"]:
            meta += "  ·  (archivada)"
        pdf.set_text_color(150, 150, 150)
        pdf.set_font("Helvetica", "", 8)
        pdf.cell(0, 5, latin(f"#{i}   {meta}"), ln=True)
        pdf.set_text_color(20, 20, 20)
        pdf.set_font("Helvetica", "", 11)
        pdf.multi_cell(0, 6, latin(r["texto"]))
        pdf.ln(1)
        pdf.set_draw_color(225, 230, 235)
        y = pdf.get_y()
        pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
        pdf.ln(2)

    out = pdf.output()  # bytearray en fpdf2 >= 2.7
    return Response(
        bytes(out),
        mimetype="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="sugerencias_alfa.pdf"'},
    )


@bp.route("/feedback/<int:fb_id>/archivar", methods=["POST"])
def feedback_archivar(fb_id: int):
    nuevo = 0 if request.form.get("desarchivar") == "1" else 1
    with db.connect() as conn:
        conn.execute("UPDATE feedback SET archivado = ? WHERE id = ?", (nuevo, fb_id))
        conn.commit()
    return redirect(url_for("core.sugerencias_view"))


@bp.route("/feedback/<int:fb_id>/eliminar", methods=["POST"])
def feedback_eliminar(fb_id: int):
    with db.connect() as conn:
        conn.execute("DELETE FROM feedback WHERE id = ?", (fb_id,))
        conn.commit()
    return redirect(url_for("core.sugerencias_view"))


@bp.route("/admin/reanalizar-historico", methods=["POST"])
def reanalizar_historico():
    """Escenario B: re-aplica el motor de sugerencias (3 capas) sobre TODOS los
    movimientos sin etiqueta, usando el conocimiento acumulado (keywords + tags
    aprobados). Opcional ?cuenta_id= para limitarlo a una cuenta."""
    from src.sugeridor import aplicar_motor
    cuenta_id = request.args.get("cuenta_id") or request.form.get("cuenta_id")
    cid = int(cuenta_id) if cuenta_id and str(cuenta_id).isdigit() else None
    with db.connect() as conn:
        res = aplicar_motor(conn, cuenta_id=cid, solo_sin_tag=True)
    return res


@bp.route("/aprender", methods=["POST"])
def aprender_global():
    """Dispara aprendizaje global desde todas las transacciones aprobadas."""
    from src import learner
    with db.connect() as conn:
        res = learner.aprender_y_aplicar(conn, cuenta_id=None)
    return res


@bp.route("/tags/reset", methods=["POST"])
def reset_tags_global():
    """Limpia tag_id/subtag_id/tag_status de TODAS las transacciones y
    re-aplica el sugeridor. Útil cuando la jerarquía de tags cambia y
    quieres re-categorizar desde cero con las nuevas reglas.

    Devuelve {reset: N, sugeridas: M}.
    """
    from src.tag_suggester import aplicar_sugerencias
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE transactions SET tag_id = NULL, subtag_id = NULL, "
            "tag_status = NULL"
        )
        n_reset = cur.rowcount
        conn.commit()
        res = aplicar_sugerencias(conn, cuenta_id=None, solo_sin_tag=True)
    return {"reset": n_reset, **res}


# ----- Editar cuenta -----
