"""Retos = objetivos de ahorro de la pareja.

Cada reto puede ser:
- INDIVIDUAL: lo crea uno de los miembros (Alba o Franco). Solo él aporta y
  ve el ahorro. Útil para regalos sorpresa o gastos personales.
- CONJUNTO:   meta común de la pareja. Ambos aportan según el reparto
  elegido (50/50, proporcional al sueldo, libre).

Cálculo de cuota mensual:
  - Individual: (precio - ahorrado) / meses_restantes
  - Conjunto:   (precio - (ahorrado_alba + ahorrado_franco)) / meses
                ↳ Si reparto = 50_50, cada uno aporta cuota / 2.
                ↳ Si reparto = libre, el usuario decide al aportar.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from src import db   # para db.IntegrityError (unificado SQLite/Postgres)


@dataclass
class CuotaCalculo:
    """Resultado del cálculo de cuota mensual de un reto."""
    falta: float                       # precio - lo ya ahorrado
    meses_restantes: int               # nunca menor que 1
    cuota_total: float                 # lo que hay que ahorrar por mes (total)
    cuota_alba: float | None           # solo para conjunto
    cuota_franco: float | None         # solo para conjunto
    pct_completado: float              # 0–100+
    completado: bool                   # falta <= 0


def _meses_hasta(fecha_objetivo: str | None, fecha_inicio: str | None = None) -> int:
    """Meses calendario entre hoy (o fecha_inicio) y fecha_objetivo.

    Mínimo 1 para evitar división por cero. Si no hay fecha_objetivo, devuelve 1
    (interpreta como 'asumimos un mes para visualizar').
    """
    if not fecha_objetivo:
        return 1
    try:
        obj = date.fromisoformat(fecha_objetivo)
    except ValueError:
        return 1
    ini = date.today()
    if fecha_inicio:
        try:
            ini = max(date.fromisoformat(fecha_inicio), ini)
        except ValueError:
            pass
    months = (obj.year - ini.year) * 12 + (obj.month - ini.month)
    if obj.day < ini.day:
        months -= 1  # no ha llegado el día del mes objetivo
    return max(1, months)


def calcular_cuota(reto: dict) -> CuotaCalculo:
    """Calcula los importes derivados de un reto."""
    precio = float(reto["precio_total"])
    meses = _meses_hasta(reto.get("fecha_objetivo"), reto.get("fecha_inicio"))

    # Aportaciones automáticas detectadas por el matcher tolerante (suman en
    # cualquier tipo de reto, además del ahorro manual).
    auto = float(reto.get("ahorrado_auto") or 0)

    if reto["tipo_reto"] == "individual":
        ahorrado = float(reto.get("ahorrado_individual") or 0) + auto
        falta = precio - ahorrado
        cuota = max(0.0, falta) / meses
        return CuotaCalculo(
            falta=falta,
            meses_restantes=meses,
            cuota_total=cuota,
            cuota_alba=None,
            cuota_franco=None,
            pct_completado=(ahorrado / precio * 100) if precio > 0 else 0,
            completado=falta <= 0,
        )

    # CONJUNTO
    a = float(reto.get("ahorrado_alba") or 0)
    b = float(reto.get("ahorrado_franco") or 0)
    ahorrado = a + b + auto
    falta = precio - ahorrado
    cuota_total = max(0.0, falta) / meses

    reparto = reto.get("reparto_conjunto") or "50_50"
    cuota_a: float | None
    cuota_b: float | None
    if reparto == "50_50":
        cuota_a = cuota_total / 2
        cuota_b = cuota_total / 2
    elif reparto == "proporcional":
        # Sin datos de ingresos sólidos. Por defecto usa 50/50 con nota.
        # Más adelante se podría calcular leyendo ingresos del mes actual.
        cuota_a = cuota_total / 2
        cuota_b = cuota_total / 2
    else:  # libre — el usuario decide al aportar
        cuota_a = None
        cuota_b = None

    return CuotaCalculo(
        falta=falta,
        meses_restantes=meses,
        cuota_total=cuota_total,
        cuota_alba=cuota_a,
        cuota_franco=cuota_b,
        pct_completado=(ahorrado / precio * 100) if precio > 0 else 0,
        completado=falta <= 0,
    )


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------
def crear_reto(conn: sqlite3.Connection, payload: dict) -> int:
    cur = conn.execute(
        """
        INSERT INTO retos (
            nombre, descripcion, icono, color, precio_total, fecha_objetivo,
            tipo_reto, creado_por_owner_id, reparto_conjunto,
            ahorrado_individual, ahorrado_alba, ahorrado_franco,
            tag_id, subtag_id, palabras_clave
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload["nombre"].strip(),
            (payload.get("descripcion") or "").strip() or None,
            payload.get("icono") or None,
            payload.get("color") or "#3b82f6",
            float(payload["precio_total"]),
            payload.get("fecha_objetivo") or None,
            payload["tipo_reto"],
            int(payload["creado_por_owner_id"]),
            payload.get("reparto_conjunto") if payload["tipo_reto"] == "conjunto" else None,
            float(payload.get("ahorrado_individual") or 0),
            float(payload.get("ahorrado_alba") or 0),
            float(payload.get("ahorrado_franco") or 0),
            int(payload["tag_id"]) if payload.get("tag_id") else None,
            int(payload["subtag_id"]) if payload.get("subtag_id") else None,
            (payload.get("palabras_clave") or "").strip() or None,
        ),
    )
    conn.commit()
    return cur.lastrowid


# ---------------------------------------------------------------------------
# Matcher: detectar retos completados en transacciones reales
# ---------------------------------------------------------------------------
def verificar_completados(conn: sqlite3.Connection) -> dict:
    """Matcher TOLERANTE A ERRATAS de retos.

    Recorre los retos activos y busca en los movimientos reales aportaciones que
    encajen con sus palabras clave (o su nombre), tolerando faltas de ortografía:
    "Tulum" empareja con "tulum", "tuulum", "tuluum", "tulumm", etc. (usa
    `src.similares.concepto_contiene_clave`, basado en difflib).

    Comportamiento:
      - Cada movimiento que coincide se registra como APORTACIÓN del reto
        (tabla reto_aportaciones, idempotente: nunca suma dos veces el mismo
        movimiento) y su importe (en valor absoluto) se suma a `ahorrado_auto`.
      - Cuando el ahorro total (manual + automático) alcanza el precio, el reto
        pasa a estado 'completado' y se devuelve su nombre para felicitar al
        usuario.
      - Solo considera movimientos a partir de fecha_inicio del reto.

    Devuelve:
      {procesados, aportaciones_nuevas, importe_sumado,
       completados, completados_nombres: [str, ...]}
    """
    from src.similares import concepto_contiene_clave

    retos = conn.execute(
        "SELECT id, nombre, palabras_clave, fecha_inicio, precio_total, "
        "tipo_reto, ahorrado_individual, ahorrado_alba, ahorrado_franco, "
        "ahorrado_auto, estado FROM retos WHERE estado = 'activo'"
    ).fetchall()

    aportaciones_nuevas = 0
    importe_sumado = 0.0
    completados = 0
    completados_nombres: list[str] = []

    for reto in retos:
        keywords_raw = reto["palabras_clave"] or reto["nombre"]
        keywords = [k.strip() for k in keywords_raw.split(",") if k.strip()]
        if not keywords:
            continue

        # Candidatos: movimientos desde fecha_inicio que NO se hayan contado ya
        # para este reto. Se evalúan en Python por la similitud difusa.
        candidatos = conn.execute(
            """
            SELECT id, fecha_operacion, concepto, importe
            FROM transactions
            WHERE fecha_operacion >= ?
              AND id NOT IN (
                  SELECT transaction_id FROM reto_aportaciones WHERE reto_id = ?
              )
            ORDER BY fecha_operacion ASC, id ASC
            """,
            (reto["fecha_inicio"], reto["id"]),
        ).fetchall()

        ultimo_tx = None
        for tx in candidatos:
            if not any(concepto_contiene_clave(tx["concepto"], kw) for kw in keywords):
                continue
            importe_abs = abs(float(tx["importe"]))
            if importe_abs <= 0:
                continue
            # Registrar la aportación (idempotente por UNIQUE(reto,tx)).
            try:
                conn.execute(
                    "INSERT INTO reto_aportaciones "
                    "(reto_id, transaction_id, importe, fecha_match) "
                    "VALUES (?, ?, ?, ?)",
                    (reto["id"], tx["id"], importe_abs, tx["fecha_operacion"]),
                )
            except db.IntegrityError:
                continue  # ya estaba (carrera) — no sumar
            conn.execute(
                "UPDATE retos SET ahorrado_auto = ahorrado_auto + ? WHERE id = ?",
                (importe_abs, reto["id"]),
            )
            aportaciones_nuevas += 1
            importe_sumado += importe_abs
            ultimo_tx = tx

        # ¿Se ha alcanzado el objetivo con el ahorro total?
        manual = (
            float(reto["ahorrado_individual"] or 0)
            if reto["tipo_reto"] == "individual"
            else float(reto["ahorrado_alba"] or 0) + float(reto["ahorrado_franco"] or 0)
        )
        # Releer ahorrado_auto actualizado.
        nuevo_auto = conn.execute(
            "SELECT ahorrado_auto FROM retos WHERE id = ?", (reto["id"],)
        ).fetchone()["ahorrado_auto"]
        total = manual + float(nuevo_auto or 0)

        if total >= float(reto["precio_total"]) and float(reto["precio_total"]) > 0:
            fecha_comp = ultimo_tx["fecha_operacion"] if ultimo_tx else date.today().isoformat()
            tx_id = ultimo_tx["id"] if ultimo_tx else None
            conn.execute(
                "UPDATE retos SET estado = 'completado', "
                "fecha_completado = ?, transaction_id_match = ? WHERE id = ?",
                (fecha_comp, tx_id, reto["id"]),
            )
            completados += 1
            completados_nombres.append(reto["nombre"])

    conn.commit()
    return {
        "procesados": len(retos),
        "aportaciones_nuevas": aportaciones_nuevas,
        "importe_sumado": round(importe_sumado, 2),
        "completados": completados,
        "completados_nombres": completados_nombres,
    }


# ---------------------------------------------------------------------------
# Inyección de cuotas en el Forecast
# ---------------------------------------------------------------------------
def retos_aportaciones_mensuales(conn: sqlite3.Connection, year: int) -> dict:
    """Devuelve dos diccionarios que el Forecast consume:

      previsto_extra: {(tag_id, subtag_id_or_None, month): cuota_mensual}
        Cuotas a sumar al "previsto" para retos activos en sus meses de
        amortización (entre fecha_inicio y fecha_objetivo, inclusive).

      compensaciones: list[{nombre, tag_id, subtag_id, month, importe}]
        Para retos completados, el importe total se "inyecta" como ingreso
        virtual en el mes de fecha_completado para netear el gasto real.
    """
    previsto_extra: dict[tuple[int, int | None, int], float] = {}
    compensaciones: list[dict] = []

    rows = conn.execute(
        """
        SELECT id, nombre, tag_id, subtag_id, precio_total,
               fecha_inicio, fecha_objetivo, fecha_completado, estado,
               tipo_reto, ahorrado_individual, ahorrado_alba, ahorrado_franco,
               ahorrado_auto, reparto_conjunto
        FROM retos
        WHERE tag_id IS NOT NULL
        """
    ).fetchall()

    for r in rows:
        # ----- Previsto: solo retos activos en meses dentro del año -----
        if r["estado"] == "activo" and r["fecha_objetivo"]:
            try:
                from datetime import date
                ini = date.fromisoformat(r["fecha_inicio"])
                fin = date.fromisoformat(r["fecha_objetivo"])
            except (ValueError, TypeError):
                continue

            # Calculamos cuota mensual igual que calcular_cuota
            d = dict(r)
            d["fecha_inicio"] = r["fecha_inicio"]
            d["fecha_objetivo"] = r["fecha_objetivo"]
            cuota = calcular_cuota(d).cuota_total

            # Recorremos los meses del año que caen dentro del periodo del reto
            for m in range(1, 13):
                # Primer día del mes m del año `year`
                from datetime import date as _date
                mes_inicio = _date(year, m, 1)
                # Último día aproximado: día 28 sirve para comparar inclusión
                if mes_inicio >= ini and mes_inicio <= fin:
                    key = (r["tag_id"], r["subtag_id"], m)
                    previsto_extra[key] = previsto_extra.get(key, 0) + cuota

        # ----- Compensación: reto completado, generar ingreso virtual -----
        if r["estado"] == "completado" and r["fecha_completado"]:
            try:
                from datetime import date as _date
                d_comp = _date.fromisoformat(r["fecha_completado"])
            except (ValueError, TypeError):
                continue
            if d_comp.year == year:
                compensaciones.append({
                    "reto_id": r["id"],
                    "nombre": r["nombre"],
                    "tag_id": r["tag_id"],
                    "subtag_id": r["subtag_id"],
                    "month": d_comp.month,
                    "importe": float(r["precio_total"]),
                })

    return {
        "previsto_extra": previsto_extra,
        "compensaciones": compensaciones,
    }


def actualizar_reto(conn: sqlite3.Connection, reto_id: int, payload: dict) -> None:
    """Actualiza campos editables del reto."""
    cols = [
        "nombre", "descripcion", "icono", "color", "precio_total",
        "fecha_objetivo", "reparto_conjunto",
        "ahorrado_individual", "ahorrado_alba", "ahorrado_franco", "estado",
    ]
    sets, vals = [], []
    for c in cols:
        if c in payload:
            sets.append(f"{c} = ?")
            vals.append(payload[c])
    if not sets:
        return
    vals.append(reto_id)
    conn.execute(f"UPDATE retos SET {', '.join(sets)} WHERE id = ?", vals)
    conn.commit()


def aportar(
    conn: sqlite3.Connection,
    reto_id: int,
    importe: float,
    quien: str = "individual",  # 'individual', 'alba', 'franco'
) -> None:
    """Suma un aporte al reto. Si el total alcanza el precio, marca completado."""
    columna = {
        "individual": "ahorrado_individual",
        "alba":       "ahorrado_alba",
        "franco":     "ahorrado_franco",
    }.get(quien, "ahorrado_individual")

    conn.execute(
        f"UPDATE retos SET {columna} = {columna} + ? WHERE id = ?",
        (float(importe), reto_id),
    )
    # ¿Se ha alcanzado el objetivo?
    r = conn.execute("SELECT * FROM retos WHERE id = ?", (reto_id,)).fetchone()
    if r:
        d = dict(r)
        if d["tipo_reto"] == "individual":
            total = float(d["ahorrado_individual"])
        else:
            total = float(d["ahorrado_alba"]) + float(d["ahorrado_franco"])
        if total >= float(d["precio_total"]) and d["estado"] == "activo":
            conn.execute("UPDATE retos SET estado = 'completado' WHERE id = ?", (reto_id,))
    conn.commit()


def eliminar_reto(conn: sqlite3.Connection, reto_id: int) -> None:
    conn.execute("DELETE FROM retos WHERE id = ?", (reto_id,))
    conn.commit()


def listar_retos(
    conn: sqlite3.Connection,
    tipo: str | None = None,           # 'individual' | 'conjunto' | None=todos
    creado_por: int | None = None,
    incluir_completados: bool = True,
) -> list[dict]:
    where = ["1=1"]
    params: list = []
    if tipo:
        where.append("r.tipo_reto = ?")
        params.append(tipo)
    if creado_por:
        where.append("r.creado_por_owner_id = ?")
        params.append(creado_por)
    if not incluir_completados:
        where.append("r.estado != 'completado'")

    rows = conn.execute(
        f"""
        SELECT r.*, o.code AS creador_code, o.display_name AS creador_display
        FROM retos r
        JOIN owners o ON o.id = r.creado_por_owner_id
        WHERE {' AND '.join(where)}
        ORDER BY r.estado = 'completado' ASC, r.created_at DESC
        """,
        params,
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["calculo"] = calcular_cuota(d)
        out.append(d)
    return out


def obtener_reto(conn: sqlite3.Connection, reto_id: int) -> dict | None:
    r = conn.execute(
        """
        SELECT r.*, o.code AS creador_code, o.display_name AS creador_display
        FROM retos r
        JOIN owners o ON o.id = r.creado_por_owner_id
        WHERE r.id = ?
        """,
        (reto_id,),
    ).fetchone()
    if not r:
        return None
    d = dict(r)
    d["calculo"] = calcular_cuota(d)
    return d
