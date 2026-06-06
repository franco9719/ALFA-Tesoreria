"""CRUD y queries de transacciones (extracto de una cuenta)."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from typing import Iterable

# Umbral de similitud de descripción para marcar un movimiento como sospechoso
# de duplicado (además de fecha e importe exactos).
UMBRAL_SIMILITUD_DUP = 0.50


@dataclass
class TxRow:
    id: int
    fecha_operacion: str
    fecha_valor: str | None
    concepto: str
    observaciones: str | None
    importe: float
    saldo_post: float | None
    tipo: str | None
    tag_id: int | None = None
    tag_display: str | None = None
    tag_color: str | None = None
    tag_status: str | None = None
    subtag_id: int | None = None
    subtag_display: str | None = None
    subtag_color: str | None = None
    estado_importacion: str = "confirmado"
    duplicado_de: int | None = None
    split_de: int | None = None       # id del movimiento padre (si es un sub-mov)
    tiene_hijos: int = 0              # 1 si es un movimiento desglosado (padre)
    es_par_dudoso: bool = False   # marca para la vista "posibles duplicados"

    @property
    def es_ingreso(self) -> bool:
        return self.importe > 0

    @property
    def es_sospechoso(self) -> bool:
        return self.estado_importacion == "sospechoso_duplicado"


@dataclass
class CanonicalTx:
    """Una transacción tal y como la devuelve un adapter, lista para insertar."""
    fecha_operacion: date
    fecha_valor: date | None
    concepto: str
    observaciones: str | None
    importe: float
    saldo_post: float | None
    tipo: str | None


# ---------------------------------------------------------------------------
# Normalización de conceptos + deduplicación inteligente
# ---------------------------------------------------------------------------
# Frases de "ruido" que el banco añade y que NO identifican el movimiento.
# Se eliminan antes de comparar para que "Ajuntament la granada" y
# "Ajuntament la granada - Pago con tarjeta" se reconozcan como el mismo gasto.
_RUIDO_RES = [
    re.compile(r"[\-·]?\s*pago con (?:tarjeta|targeta)\b", re.I),
    re.compile(r"[\-·]?\s*compra con (?:tarjeta|targeta)\b", re.I),
    re.compile(r"[\-·]?\s*pago (?:m[oó]vil|con m[oó]vil)\b", re.I),
    re.compile(r"[\-·]?\s*compra en (?:comercio|establecimiento)\b", re.I),
    re.compile(r"\b(?:tarjeta|targeta)\s*\*+\s*\d+\b", re.I),  # "Tarjeta *1234"
    re.compile(r"[\-·]?\s*pago en\b", re.I),
    re.compile(r"\*+\s*\d{3,}"),  # nº de tarjeta enmascarado suelto ("*1234")
]


def normalizar_concepto(concepto: str | None) -> str:
    """Limpia la descripción para comparar duplicados.

    - minúsculas
    - elimina frases de ruido del banco ("- Pago con tarjeta", etc.)
    - colapsa espacios dobles y recorta separadores sobrantes (-, ·) y espacios

    NO toca acentos ni el nombre real del comercio: solo quita lo accesorio,
    para no fusionar conceptos que en realidad son distintos.
    """
    if not concepto:
        return ""
    s = concepto.lower().strip()
    for rx in _RUIDO_RES:
        s = rx.sub(" ", s)
    s = re.sub(r"\s+", " ", s)                 # espacios dobles → uno
    s = re.sub(r"^[\s\-·]+|[\s\-·]+$", "", s)  # separadores al inicio/fin
    return s.strip()


def _dedup_base(
    cuenta_id: int,
    fecha: str,
    concepto: str,
    importe: float,
    saldo_post: float | None = None,
) -> str:
    """Clave base de un movimiento (sin contador de ocurrencia).

    - Si HAY saldo (extractos de banco: PDF, .xls, .xlsx): la clave es
      `cuenta + fecha + importe + SALDO`. El saldo es el identificador REAL de la
      línea según el banco y es idéntico aunque el concepto se redacte distinto
      en cada formato ("Transferència efectuada" en el PDF ≡ "Transferencia
      realizada" en el Excel). Así no se duplican movimientos entre formatos.
    - Si NO hay saldo (CSV genérico): se usa la descripción limpia como respaldo.
    """
    if saldo_post is not None:
        return f"{cuenta_id}|{fecha}|{importe:.2f}|S{saldo_post:.2f}"
    desc = normalizar_concepto(concepto)[:80]
    return f"{cuenta_id}|{fecha}|{desc}|{importe:.2f}"


def _hash_tx(
    cuenta_id: int,
    fecha: str,
    concepto: str,
    importe: float,
    saldo_post: float | None = None,
    ocurrencia: int = 0,
) -> str:
    """Huella para deduplicar al re-importar.

    Clave = (clave base) + Nº de ocurrencia. El "Nº de ocurrencia" es el contador
    de líneas idénticas dentro de la MISMA clave base (0, 1, 2…). Así:
      - Dos movimientos reales idénticos el mismo día (con distinto saldo, porque
        cada uno cambia el balance) → claves base distintas → ambos se importan
        (Caso A: duplicados legítimos).
      - El raro caso de dos líneas con MISMO saldo dentro de un archivo recibe
        ocurrencias 0 y 1 → ambas se conservan.
      - Al re-importar un extracto que solapa días ya cargados, las ocurrencias
        ya existentes chocan con UNIQUE(cuenta, hash_dedup) y se ignoran; solo se
        inserta lo que falta (Caso B: bloquear solapamientos, también entre
        formatos PDF/Excel).
    """
    raw = f"{_dedup_base(cuenta_id, fecha, concepto, importe, saldo_post)}|{ocurrencia}"
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def _clausula_busqueda(
    buscar: str | None,
    col_concepto: str = "concepto",
    col_obs: str = "observaciones",
) -> tuple[str | None, list]:
    """Construye la cláusula SQL de búsqueda MULTITÉRMINO (estilo Excel).

    El texto se separa por comas: cada término es un OR independiente y basta
    con que UNO aparezca en el concepto u observaciones. Así "macdonals, mc,
    macauto" encuentra cualquier movimiento que contenga alguno de los tres.

    Devuelve (fragmento_sql_entre_parentesis | None, params).
    """
    if not buscar:
        return None, []
    terminos = [t.strip().lower() for t in buscar.split(",") if t.strip()]
    if not terminos:
        return None, []
    ors: list[str] = []
    params: list = []
    for t in terminos:
        ors.append(
            f"(LOWER({col_concepto}) LIKE ? OR LOWER(COALESCE({col_obs},'')) LIKE ?)"
        )
        like = f"%{t}%"
        params.extend([like, like])
    return "(" + " OR ".join(ors) + ")", params


# Columnas por las que se puede ordenar la tabla de movimientos (clic en
# cabecera). Mapea el código de la UI a la expresión SQL real.
_ORDEN_COLS = {
    "fecha":       "t.fecha_operacion",
    "descripcion": "LOWER(t.concepto)",
    "tags":        "LOWER(COALESCE(tg.display_name,'')), LOWER(COALESCE(stg.display_name,''))",
    "cantidad":    "t.importe",
}


def listar_movimientos(
    conn: sqlite3.Connection,
    cuenta_id: int,
    limit: int = 500,
    desde: str | None = None,
    hasta: str | None = None,
    buscar: str | None = None,
    solo_ingresos: bool = False,
    solo_gastos: bool = False,
    tag_id: int | None = None,
    subtag_id: int | None = None,
    solo_sugeridos: bool = False,
    solo_pendientes: bool = False,
    orden: str | None = None,
    direccion: str = "desc",
) -> list[TxRow]:
    where = ["t.cuenta_id = ?"]
    params: list = [cuenta_id]
    if desde:
        where.append("t.fecha_operacion >= ?")
        params.append(desde)
    if hasta:
        where.append("t.fecha_operacion <= ?")
        params.append(hasta)
    clausula, busq_params = _clausula_busqueda(buscar, "t.concepto", "t.observaciones")
    if clausula:
        where.append(clausula)
        params.extend(busq_params)
    if solo_ingresos:
        where.append("t.importe > 0")
    if solo_gastos:
        where.append("t.importe < 0")
    if solo_sugeridos:
        where.append("t.tag_status = 'sugerido'")
    if solo_pendientes:
        # Todo lo que NO está completo/aprobado:
        #  1) sin ningún tag,
        #  2) con tag pero sin subtag (cuando ese tag admite subtags),
        #  3) pendiente de autorizar (sugerido).
        where.append(
            "(t.tag_id IS NULL "
            "OR t.tag_status = 'sugerido' "
            "OR (t.subtag_id IS NULL AND t.tag_id IN "
            "(SELECT parent_id FROM tags WHERE parent_id IS NOT NULL)))"
        )
    if tag_id is not None:
        if tag_id == 0:
            where.append("t.tag_id IS NULL")
        else:
            where.append("t.tag_id = ?")
            params.append(tag_id)
    if subtag_id is not None:
        if subtag_id == 0:
            where.append("t.subtag_id IS NULL")
        else:
            where.append("t.subtag_id = ?")
            params.append(subtag_id)

    # ----- Ordenación (clic en cabeceras) -----
    dir_sql = "ASC" if str(direccion).lower() == "asc" else "DESC"
    if orden in _ORDEN_COLS:
        order_sql = f"{_ORDEN_COLS[orden]} {dir_sql}, t.id ASC"
    else:
        # Por defecto: fecha descendente (lo más reciente arriba).
        order_sql = "t.fecha_operacion DESC, t.id ASC"

    rows = conn.execute(
        f"""
        SELECT t.id, t.fecha_operacion, t.fecha_valor, t.concepto, t.observaciones,
               t.importe, t.saldo_post, t.tipo, t.tag_id, t.tag_status,
               tg.display_name AS tag_display, tg.color AS tag_color,
               t.subtag_id,
               stg.display_name AS subtag_display, stg.color AS subtag_color,
               t.estado_importacion, t.duplicado_de, t.split_de, t.tiene_hijos
        FROM transactions t
        LEFT JOIN tags tg  ON tg.id = t.tag_id
        LEFT JOIN tags stg ON stg.id = t.subtag_id
        WHERE {' AND '.join(where)}
        ORDER BY {order_sql}
        LIMIT ?
        """,
        params + [limit],
    ).fetchall()
    movs = [TxRow(**dict(r)) for r in rows]

    # Anidar: cada sub-movimiento (split_de) se coloca justo debajo de su padre,
    # respetando el orden general para los movimientos normales.
    hijos_por_padre: dict[int, list] = {}
    for m in movs:
        if m.split_de:
            hijos_por_padre.setdefault(m.split_de, []).append(m)
    if not hijos_por_padre:
        return movs
    out: list = []
    for m in movs:
        if m.split_de:
            continue  # se emite junto a su padre
        out.append(m)
        out.extend(hijos_por_padre.get(m.id, []))
    return out


def contar_pendientes_tagear(conn: sqlite3.Connection, cuenta_id: int) -> int:
    """Cuenta los movimientos 'pendientes de tagear' de una cuenta:
    sin tag asignado MÁS los que tienen un tag sugerido por aprobar.
    """
    r = conn.execute(
        """
        SELECT COUNT(*) AS n
        FROM transactions
        WHERE cuenta_id = ?
          AND (tag_id IS NULL OR tag_status = 'sugerido')
        """,
        (cuenta_id,),
    ).fetchone()
    return int(r["n"]) if r else 0


def resumen_cuenta(conn: sqlite3.Connection, cuenta_id: int) -> dict:
    r = conn.execute(
        """
        SELECT
            COUNT(*)                                                  AS n_tx,
            COALESCE(SUM(CASE WHEN importe > 0 THEN importe END), 0)  AS entradas,
            COALESCE(SUM(CASE WHEN importe < 0 THEN -importe END), 0) AS salidas,
            COALESCE(SUM(importe), 0)                                 AS neto,
            MAX(fecha_operacion)                                      AS ultima
        FROM transactions WHERE cuenta_id = ?
        """,
        (cuenta_id,),
    ).fetchone()
    return dict(r) if r else {}


def saldo_ultimo_movimiento(conn: sqlite3.Connection, cuenta_id: int) -> float | None:
    """Devuelve el saldo_post del movimiento más reciente que lo tenga.

    Para movimientos de la misma fecha: ordena por id ASC. BBVA y Caixa exportan
    sus xlsx con el más reciente arriba; al parsearlos secuencialmente, el más
    reciente recibe el `id` más bajo. Así que id ASC = más reciente primero
    dentro del mismo día.
    """
    r = conn.execute(
        """
        SELECT saldo_post
        FROM transactions
        WHERE cuenta_id = ? AND saldo_post IS NOT NULL
        ORDER BY fecha_operacion DESC, id ASC
        LIMIT 1
        """,
        (cuenta_id,),
    ).fetchone()
    return float(r["saldo_post"]) if r and r["saldo_post"] is not None else None


def analisis_gastos_por_tag(
    conn: sqlite3.Connection,
    cuenta_id: int,
    desde: str | None = None,
    hasta: str | None = None,
    buscar: str | None = None,
    solo_ingresos: bool = False,
    solo_gastos: bool = False,
) -> dict:
    """Análisis de gastos agrupado por tag para una cuenta.

    Ignora intencionadamente el filtro tag_id: el panel siempre muestra el
    desglose completo aunque haya un filtro de tag activo en la lista central
    (así puedes ver la distribución global mientras filtras).

    Buckets incluyen los gastos (importe < 0) agrupados por tag. Movimientos
    sin tag se agrupan en un bucket especial 'Sin etiqueta' (tag_id = None).

    Args devueltos:
        buckets: list ordenada DESC por total_gasto:
            [{tag_id, tag_display, tag_color, n_movimientos, total_gasto,
              pct_de_gastos, pct_de_ingresos}, ...]
        total_gastos:    suma de todos los gastos del periodo
        total_ingresos:  suma de todos los ingresos del periodo
        ratio_gasto_ingreso: % de los ingresos que se gastaron (0 si no hay ingresos)
    """
    where = ["cuenta_id = ?"]
    params: list = [cuenta_id]
    if desde:
        where.append("fecha_operacion >= ?")
        params.append(desde)
    if hasta:
        where.append("fecha_operacion <= ?")
        params.append(hasta)
    clausula, busq_params = _clausula_busqueda(buscar, "concepto", "observaciones")
    if clausula:
        where.append(clausula)
        params.extend(busq_params)
    if solo_ingresos:
        where.append("importe > 0")
    if solo_gastos:
        where.append("importe < 0")
    where_sql = " AND ".join(where)

    # ----- Totales globales (ingresos y gastos del periodo filtrado) -----
    r = conn.execute(
        f"""
        SELECT
            COALESCE(SUM(CASE WHEN importe > 0 THEN importe END), 0)  AS total_ingresos,
            COALESCE(SUM(CASE WHEN importe < 0 THEN -importe END), 0) AS total_gastos
        FROM transactions WHERE {where_sql}
        """,
        params,
    ).fetchone()
    total_gastos = float(r["total_gastos"] or 0)
    total_ingresos = float(r["total_ingresos"] or 0)

    # ----- Desglose por tag (solo importes < 0 = gastos) -----
    rows = conn.execute(
        f"""
        SELECT
            t.tag_id,
            COALESCE(tg.display_name, 'Sin etiqueta') AS tag_display,
            COALESCE(tg.color, '#94a3b8')             AS tag_color,
            COUNT(*)                                  AS n_movimientos,
            SUM(-t.importe)                           AS total_gasto
        FROM transactions t
        LEFT JOIN tags tg ON tg.id = t.tag_id
        WHERE {where_sql} AND t.importe < 0
        GROUP BY t.tag_id, tg.display_name, tg.color
        ORDER BY total_gasto DESC
        """,
        params,
    ).fetchall()

    buckets = []
    for r in rows:
        gasto = float(r["total_gasto"] or 0)
        buckets.append({
            "tag_id": r["tag_id"],                    # None para 'Sin etiqueta'
            "tag_display": r["tag_display"],
            "tag_color": r["tag_color"],
            "n_movimientos": int(r["n_movimientos"]),
            "total_gasto": gasto,
            "pct_de_gastos": (gasto / total_gastos * 100) if total_gastos > 0 else 0.0,
            "pct_de_ingresos": (gasto / total_ingresos * 100) if total_ingresos > 0 else 0.0,
        })

    ratio = (total_gastos / total_ingresos * 100) if total_ingresos > 0 else 0.0
    return {
        "buckets": buckets,
        "total_gastos": total_gastos,
        "total_ingresos": total_ingresos,
        "ratio_gasto_ingreso": ratio,
    }


def _fecha_relativa(f_iso: str, hoy) -> str:
    """'Hoy' / 'Ayer' / 'Hace N d|sem|m' / dd/mm/aa a partir de una fecha ISO."""
    from datetime import date
    f = date.fromisoformat(f_iso)
    delta = (hoy - f).days
    if delta == 0:
        return "Hoy"
    if delta == 1:
        return "Ayer"
    if delta < 7:
        return f"Hace {delta} d"
    if delta < 30:
        return f"Hace {delta // 7} sem"
    if delta < 365:
        return f"Hace {delta // 30} m"
    return f.strftime("%d/%m/%y")


def analitica_lateral_lote(conn: sqlite3.Connection, cuentas) -> dict[int, dict]:
    """Analítica lateral de TODAS las cuentas en 5 consultas AGRUPADAS (en vez de
    ~5 por cuenta — elimina el N+1 de la lista de cuentas). Devuelve
    {cuenta_id: dict} con la forma de analitica_lateral_cuenta + sparkline_path +
    pendientes_tagear. `cuentas` = iterable de objetos con .id y .saldo."""
    from datetime import date, timedelta
    hoy = date.today()
    ids = [c.id for c in cuentas]
    if not ids:
        return {}
    saldo_by = {c.id: float(c.saldo) for c in cuentas}
    ph = ",".join("?" * len(ids))
    inicio = (hoy - timedelta(days=29)).isoformat()
    ym_mes = f"{hoy.year:04d}-{hoy.month:02d}"

    meses_ref = []
    y, m = hoy.year, hoy.month
    for _ in range(3):
        m -= 1
        if m == 0:
            m, y = 12, y - 1
        meses_ref.append(f"{y:04d}-{m:02d}")
    ph3 = ",".join("?" * len(meses_ref))

    # A) sumas diarias de los últimos 30 días, por cuenta
    sums = {cid: {} for cid in ids}
    for r in conn.execute(
        f"""SELECT cuenta_id, fecha_operacion AS d, SUM(importe) AS s FROM transactions
            WHERE cuenta_id IN ({ph}) AND fecha_operacion BETWEEN ? AND ?
            GROUP BY cuenta_id, fecha_operacion""",
        [*ids, inicio, hoy.isoformat()],
    ):
        sums[r["cuenta_id"]][r["d"]] = float(r["s"] or 0)

    # B) último movimiento por cuenta (window function)
    last = {}
    for r in conn.execute(
        f"""SELECT cuenta_id, fecha_operacion, concepto, importe FROM (
              SELECT cuenta_id, fecha_operacion, concepto, importe,
                     ROW_NUMBER() OVER (PARTITION BY cuenta_id
                                        ORDER BY fecha_operacion DESC, id ASC) AS rn
              FROM transactions WHERE cuenta_id IN ({ph})
            ) WHERE rn = 1""",
        ids,
    ):
        last[r["cuenta_id"]] = r

    # C) gasto del mes actual por cuenta
    gasto_mes = {cid: 0.0 for cid in ids}
    for r in conn.execute(
        f"""SELECT cuenta_id, COALESCE(SUM(-importe), 0) AS g FROM transactions
            WHERE cuenta_id IN ({ph}) AND importe < 0 AND substr(fecha_operacion,1,7) = ?
            GROUP BY cuenta_id""",
        [*ids, ym_mes],
    ):
        gasto_mes[r["cuenta_id"]] = float(r["g"] or 0)

    # D) gasto de los 3 meses previos por cuenta (para el presupuesto medio)
    gasto3 = {cid: 0.0 for cid in ids}
    for r in conn.execute(
        f"""SELECT cuenta_id, COALESCE(SUM(-importe), 0) AS g FROM transactions
            WHERE cuenta_id IN ({ph}) AND importe < 0
              AND substr(fecha_operacion,1,7) IN ({ph3})
            GROUP BY cuenta_id""",
        [*ids, *meses_ref],
    ):
        gasto3[r["cuenta_id"]] = float(r["g"] or 0)

    # E) pendientes de tagear por cuenta
    pend = {cid: 0 for cid in ids}
    for r in conn.execute(
        f"""SELECT cuenta_id, COUNT(*) AS n FROM transactions
            WHERE cuenta_id IN ({ph}) AND (tag_id IS NULL OR tag_status = 'sugerido')
            GROUP BY cuenta_id""",
        ids,
    ):
        pend[r["cuenta_id"]] = int(r["n"])

    out = {}
    for cid in ids:
        serie = []
        saldo = saldo_by[cid]
        sd = sums[cid]
        for i in range(30):
            d = (hoy - timedelta(days=i)).isoformat()
            serie.append(saldo)
            saldo -= sd.get(d, 0.0)
        serie.reverse()
        s0, s1 = serie[0], serie[-1]
        base = abs(s0) if s0 != 0 else 1.0
        pct_var = ((s1 - s0) / base) * 100

        um = None
        r = last.get(cid)
        if r:
            um = {
                "fecha": r["fecha_operacion"],
                "fecha_relativa": _fecha_relativa(r["fecha_operacion"], hoy),
                "concepto": (r["concepto"] or "").strip(),
                "importe": float(r["importe"]),
            }

        gm = gasto_mes[cid]
        presup = (gasto3[cid] / len(meses_ref)) if gasto3[cid] > 0 else 0.0
        out[cid] = {
            "sparkline_30d": serie,
            "sparkline_path": sparkline_svg_path(serie, 80, 24),
            "pct_variacion_30d": pct_var,
            "ultimo_mov": um,
            "gasto_mes_actual": gm,
            "presupuesto": presup,
            "pct_consumido": (gm / presup * 100) if presup > 0 else 0.0,
            "pendientes_tagear": pend[cid],
        }
    return out


def analitica_lateral_cuenta(conn: sqlite3.Connection, cuenta_id: int, saldo_actual: float) -> dict:
    """Analítica lateral de UNA cuenta (delega en analitica_lateral_lote — una
    sola fuente de verdad)."""
    from types import SimpleNamespace
    lote = analitica_lateral_lote(conn, [SimpleNamespace(id=cuenta_id, saldo=saldo_actual)])
    return lote.get(cuenta_id, {})


def sparkline_svg_path(values: list[float], width: float = 80, height: float = 24) -> str:
    """Genera el atributo `d` de un <path> SVG dibujando los valores como línea.

    Robusto frente a valores idénticos (línea recta horizontal centrada).
    """
    if not values or len(values) < 2:
        return ""
    v_min = min(values)
    v_max = max(values)
    v_range = v_max - v_min
    n = len(values)
    pts: list[str] = []
    for i, v in enumerate(values):
        x = (i / (n - 1)) * width
        if v_range == 0:
            y = height / 2
        else:
            y = height - ((v - v_min) / v_range) * height
        pts.append(f"{x:.1f},{y:.1f}")
    return "M" + " L".join(pts)


def flujo_mensual_global(conn: sqlite3.Connection, n_meses: int = 12) -> list[dict]:
    """Suma entradas / salidas por mes (todas las cuentas), últimos N meses.

    Devuelve lista ordenada cronológicamente: [{ym: 'YYYY-MM', entradas, salidas}].
    Mantiene meses sin datos con ceros (relleno desde la fecha más antigua).
    """
    from datetime import date
    hoy = date.today()
    # Generamos los últimos N meses, retrocediendo desde hoy.
    meses: list[str] = []
    y, m = hoy.year, hoy.month
    for _ in range(n_meses):
        meses.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    meses.reverse()

    placeholders = ",".join("?" * len(meses))
    rows = conn.execute(
        f"""
        SELECT
            substr(fecha_operacion, 1, 7) AS ym,
            COALESCE(SUM(CASE WHEN importe > 0 THEN importe END), 0)  AS entradas,
            COALESCE(SUM(CASE WHEN importe < 0 THEN -importe END), 0) AS salidas
        FROM transactions
        WHERE substr(fecha_operacion, 1, 7) IN ({placeholders})
        GROUP BY ym
        """,
        meses,
    ).fetchall()
    by_ym = {r["ym"]: dict(r) for r in rows}

    return [
        {
            "ym": ym,
            "entradas": float(by_ym.get(ym, {}).get("entradas") or 0),
            "salidas": float(by_ym.get(ym, {}).get("salidas") or 0),
        }
        for ym in meses
    ]


def kpis_mes_actual_global(conn: sqlite3.Connection) -> dict:
    """Entradas, salidas y neto del mes actual sumando todas las cuentas."""
    from datetime import date
    hoy = date.today()
    ym = f"{hoy.year:04d}-{hoy.month:02d}"
    r = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN importe > 0 THEN importe END), 0)  AS entradas,
            COALESCE(SUM(CASE WHEN importe < 0 THEN -importe END), 0) AS salidas
        FROM transactions
        WHERE substr(fecha_operacion, 1, 7) = ?
        """,
        (ym,),
    ).fetchone()
    entradas = float(r["entradas"] or 0)
    salidas = float(r["salidas"] or 0)
    return {"entradas": entradas, "salidas": salidas, "saldo_mes": entradas - salidas}


def rango_fechas_cuenta(conn: sqlite3.Connection, cuenta_id: int) -> dict:
    """Fechas mínima y máxima de movimientos en la cuenta — para limitar pickers."""
    r = conn.execute(
        "SELECT MIN(fecha_operacion) AS min_f, MAX(fecha_operacion) AS max_f "
        "FROM transactions WHERE cuenta_id = ?",
        (cuenta_id,),
    ).fetchone()
    return {"min": r["min_f"], "max": r["max_f"]} if r else {"min": None, "max": None}


def eliminar_movimientos(
    conn: sqlite3.Connection, cuenta_id: int, ids: list[int]
) -> int:
    """Borra movimientos por id (asegurando que pertenecen a la cuenta dada)."""
    if not ids:
        return 0
    total = 0
    # Procesar por lotes (robusto ante listas enormes y límites de variables SQL).
    for chunk in _chunks(ids, 400):
        ph = ",".join("?" * len(chunk))
        # Desvincular referencias self-FK que apunten a los que se van a borrar.
        conn.execute(
            f"UPDATE transactions SET duplicado_de = NULL WHERE duplicado_de IN ({ph})",
            chunk,
        )
        cur = conn.execute(
            f"DELETE FROM transactions WHERE cuenta_id = ? AND id IN ({ph})",
            [cuenta_id, *chunk],
        )
        total += cur.rowcount
    conn.commit()
    return total


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def insertar_movimientos(
    conn: sqlite3.Connection,
    cuenta_id: int,
    txs: Iterable[CanonicalTx],
) -> dict:
    """Inserta movimientos marcando como SOSPECHOSOS los que coinciden con el
    histórico, emparejándolos con su movimiento original.

    Un movimiento entrante se marca 'sospechoso_duplicado' si existe en el
    histórico CONFIRMADO otro con:
      - Importe exactamente igual.
      - Fecha (operación) exactamente igual.
      - Descripción limpia con similitud >= 50% (difflib.SequenceMatcher).
    En ese caso se guarda igualmente (nunca se descarta) con `duplicado_de`
    apuntando al original, para poder mostrarlos en pareja y que el usuario
    decida. El resto se guardan como 'confirmado'.

    Devuelve {insertados, sospechosos, errores, sospechosos_list} donde cada
    entrada de sospechosos_list incluye su 'original' emparejado.
    """
    insertados = 0
    sospechosos = 0
    errores = 0
    sospechosos_list: list[dict] = []
    cur = conn.cursor()

    # Snapshot del histórico CONFIRMADO agrupado por (fecha, importe) para el
    # emparejamiento difuso por descripción.
    hist: dict[tuple, list] = {}
    for r in cur.execute(
        "SELECT id, fecha_operacion, importe, concepto FROM transactions "
        "WHERE cuenta_id = ? AND estado_importacion = 'confirmado'",
        (cuenta_id,),
    ).fetchall():
        key = (r["fecha_operacion"], round(float(r["importe"]), 2))
        hist.setdefault(key, []).append(
            {"id": r["id"], "desc": normalizar_concepto(r["concepto"]),
             "concepto": r["concepto"], "importe": float(r["importe"])}
        )

    claimed: set[int] = set()  # originales ya emparejados en este lote

    def _free_occ(fop, concepto, importe, saldo) -> int:
        occ = 0
        while cur.execute(
            "SELECT 1 FROM transactions WHERE cuenta_id = ? AND hash_dedup = ?",
            (cuenta_id, _hash_tx(cuenta_id, fop, concepto, importe, saldo, occ)),
        ).fetchone():
            occ += 1
        return occ

    for t in txs:
        try:
            fop = t.fecha_operacion.isoformat()
            imp2 = round(float(t.importe), 2)
            desc = normalizar_concepto(t.concepto)

            # Buscar original: misma fecha, mismo importe, descripción >= 50% similar.
            original = None
            for cand in hist.get((fop, imp2), []):
                if cand["id"] in claimed:
                    continue
                if desc and cand["desc"]:
                    sim = SequenceMatcher(None, desc, cand["desc"]).ratio()
                else:
                    sim = 1.0 if desc == cand["desc"] else 0.0
                if sim >= UMBRAL_SIMILITUD_DUP:
                    original = cand
                    break

            if original is not None:
                estado = "sospechoso_duplicado"
                dup_de = original["id"]
                claimed.add(original["id"])
            else:
                estado = "confirmado"
                dup_de = None

            occ = _free_occ(fop, t.concepto, t.importe, t.saldo_post)
            h = _hash_tx(cuenta_id, fop, t.concepto, t.importe, t.saldo_post, occ)
            cur.execute(
                """
                INSERT INTO transactions
                    (cuenta_id, fecha_operacion, fecha_valor, concepto,
                     observaciones, importe, saldo_post, tipo, hash_dedup,
                     estado_importacion, duplicado_de)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (cuenta_id, hash_dedup) DO NOTHING
                """,
                (
                    cuenta_id, fop,
                    t.fecha_valor.isoformat() if t.fecha_valor else None,
                    t.concepto, t.observaciones, t.importe, t.saldo_post, t.tipo,
                    h, estado, dup_de,
                ),
            )
            if cur.rowcount == 0:
                continue
            new_id = cur.lastrowid
            if estado == "sospechoso_duplicado":
                sospechosos += 1
                sospechosos_list.append({
                    "id": new_id, "fecha": fop, "concepto": t.concepto,
                    "importe": float(t.importe),
                    "original": {
                        "id": original["id"], "fecha": fop,
                        "concepto": original["concepto"], "importe": original["importe"],
                    },
                })
            else:
                insertados += 1
        except Exception:
            errores += 1
    conn.commit()

    # NOTA: el auto-sugeridor en import está deshabilitado intencionadamente.
    # El usuario ha pedido asignar tags manualmente. Si quieres reactivarlo
    # más adelante, descomenta el bloque siguiente o expón un endpoint
    # POST /cuentas/<id>/sugerir manual.
    # try:
    #     from src.tag_suggester import aplicar_sugerencias
    #     aplicar_sugerencias(conn, cuenta_id=cuenta_id, solo_sin_tag=True)
    # except Exception:
    #     pass

    return {
        "insertados": insertados,
        "sospechosos": sospechosos,
        "errores": errores,
        "sospechosos_list": sospechosos_list,
    }


def _grupo_dup(conn: sqlite3.Connection, tx_id: int) -> tuple[int, list[int]]:
    """Devuelve (root_id, [ids vivos del grupo de duplicados]).

    El grupo lo forma el original (root) y todos los sospechosos que apuntan a
    él vía duplicado_de. root = duplicado_de del propio tx, o su id si es el
    original.
    """
    r = conn.execute(
        "SELECT id, duplicado_de FROM transactions WHERE id = ?", (tx_id,)
    ).fetchone()
    if not r:
        return tx_id, []
    root = r["duplicado_de"] or r["id"]
    vivos = [
        x["id"] for x in conn.execute(
            "SELECT id FROM transactions WHERE id = ? OR duplicado_de = ?",
            (root, root),
        ).fetchall()
    ]
    return root, vivos


def aprobar_importacion(conn: sqlite3.Connection, tx_id: int) -> dict:
    """'No es duplicado': confirma el movimiento y rompe su vínculo de pareja.

    Devuelve {confirmados:[ids]} con los movimientos que han quedado confirmados
    (este, y el hermano si tras desvincular queda solo uno sospechoso)."""
    conn.execute(
        "UPDATE transactions SET estado_importacion = 'confirmado', duplicado_de = NULL "
        "WHERE id = ?",
        (tx_id,),
    )
    conn.commit()
    return {"confirmados": [tx_id]}


def eliminar_movimiento(conn: sqlite3.Connection, tx_id: int) -> dict:
    """'Es duplicado': borra el movimiento. SEGURO anti-borrado-doble: si tras
    borrarlo el grupo de la pareja queda con un único miembro vivo, ese
    superviviente pasa a 'confirmado' (pierde la alerta) para que no se pueda
    borrar también por error.

    Devuelve {eliminado:id, confirmados:[ids]}.
    """
    root, vivos = _grupo_dup(conn, tx_id)
    survivors = [v for v in vivos if v != tx_id]
    # Desvincular los que apuntaban al borrado (evita violar el FK self-ref).
    conn.execute("UPDATE transactions SET duplicado_de = NULL WHERE duplicado_de = ?", (tx_id,))
    conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))

    confirmados: list[int] = []
    if len(survivors) == 1:
        # Único superviviente del grupo → confirmado (pierde la alerta).
        sid = survivors[0]
        conn.execute(
            "UPDATE transactions SET estado_importacion = 'confirmado', duplicado_de = NULL "
            "WHERE id = ?",
            (sid,),
        )
        confirmados.append(sid)
    elif len(survivors) >= 2 and tx_id == root:
        # Hemos borrado el original de un grupo con varios sospechosos: re-anclar
        # en uno nuevo (confirmado) para que el grupo siga vinculado.
        new_root = survivors[0]
        conn.execute(
            "UPDATE transactions SET estado_importacion = 'confirmado', duplicado_de = NULL "
            "WHERE id = ?", (new_root,),
        )
        for s in survivors[1:]:
            conn.execute("UPDATE transactions SET duplicado_de = ? WHERE id = ?", (new_root, s))
        confirmados.append(new_root)
    conn.commit()
    return {"eliminado": tx_id, "confirmados": confirmados}


def contar_sospechosos(conn: sqlite3.Connection, cuenta_id: int) -> int:
    """Nº de movimientos marcados como posibles duplicados en la cuenta."""
    r = conn.execute(
        "SELECT COUNT(*) AS n FROM transactions "
        "WHERE cuenta_id = ? AND estado_importacion = 'sospechoso_duplicado'",
        (cuenta_id,),
    ).fetchone()
    return int(r["n"]) if r else 0


def eliminar_sospechosos(conn: sqlite3.Connection, cuenta_id: int) -> int:
    """Borra TODOS los movimientos sospechosos de la cuenta (los 'Nuevo' de cada
    pareja), conservando los originales confirmados. Acción masiva segura."""
    ids = [
        r["id"] for r in conn.execute(
            "SELECT id FROM transactions WHERE cuenta_id = ? "
            "AND estado_importacion = 'sospechoso_duplicado'",
            (cuenta_id,),
        ).fetchall()
    ]
    if not ids:
        return 0
    total = 0
    for chunk in _chunks(ids, 400):
        ph = ",".join("?" * len(chunk))
        conn.execute(
            f"UPDATE transactions SET duplicado_de = NULL WHERE duplicado_de IN ({ph})",
            chunk,
        )
        cur = conn.execute(f"DELETE FROM transactions WHERE id IN ({ph})", chunk)
        total += cur.rowcount
    conn.commit()
    return total


def aprobar_sospechosos(conn: sqlite3.Connection, cuenta_id: int) -> int:
    """Confirma TODOS los sospechosos de la cuenta (no son duplicados: se
    conservan ambos). Acción masiva."""
    cur = conn.execute(
        "UPDATE transactions SET estado_importacion = 'confirmado', duplicado_de = NULL "
        "WHERE cuenta_id = ? AND estado_importacion = 'sospechoso_duplicado'",
        (cuenta_id,),
    )
    conn.commit()
    return cur.rowcount


def listar_posibles_duplicados(conn: sqlite3.Connection, cuenta_id: int) -> list[TxRow]:
    """Devuelve los movimientos implicados en posibles duplicados, ordenados en
    parejas/grupos (original seguido de sus sospechosos) para compararlos."""
    susp = conn.execute(
        "SELECT id, duplicado_de, fecha_operacion FROM transactions "
        "WHERE cuenta_id = ? AND estado_importacion = 'sospechoso_duplicado'",
        (cuenta_id,),
    ).fetchall()
    if not susp:
        return []

    # Agrupar por root (original).
    grupos: dict[int, list[int]] = {}
    fecha_root: dict[int, str] = {}
    for s in susp:
        root = s["duplicado_de"] or s["id"]
        grupos.setdefault(root, [])
        if s["id"] != root:
            grupos[root].append(s["id"])

    # Ids implicados (roots + sospechosos).
    ids = set(grupos.keys())
    for sosp_ids in grupos.values():
        ids.update(sosp_ids)
    if not ids:
        return []

    placeholders = ",".join("?" * len(ids))
    rows = {
        r["id"]: r for r in conn.execute(
            f"""
            SELECT t.id, t.fecha_operacion, t.fecha_valor, t.concepto, t.observaciones,
                   t.importe, t.saldo_post, t.tipo, t.tag_id, t.tag_status,
                   tg.display_name AS tag_display, tg.color AS tag_color,
                   t.subtag_id, stg.display_name AS subtag_display, stg.color AS subtag_color,
                   t.estado_importacion, t.duplicado_de
            FROM transactions t
            LEFT JOIN tags tg  ON tg.id = t.tag_id
            LEFT JOIN tags stg ON stg.id = t.subtag_id
            WHERE t.id IN ({placeholders})
            """,
            list(ids),
        ).fetchall()
    }
    for rid, r in rows.items():
        fecha_root.setdefault(rid, r["fecha_operacion"])

    # Ordenar grupos por fecha del root (desc) y emitir root + sospechosos.
    out: list[TxRow] = []
    def _fecha_grupo(root_id):
        r = rows.get(root_id)
        return r["fecha_operacion"] if r else ""
    for root in sorted(grupos.keys(), key=_fecha_grupo, reverse=True):
        for rid in [root, *grupos[root]]:
            r = rows.get(rid)
            if not r:
                continue
            tx = TxRow(**dict(r))
            tx.es_par_dudoso = True
            out.append(tx)
    return out
