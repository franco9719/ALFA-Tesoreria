"""Margen de Disfrute Libre de Culpa — Presupuesto Inverso por Objetivo Anual.

Modelo profesional "reverse-engineered": en vez de gastar el sobrante mensual
(que dejaría 0 € de ahorro), fijamos un OBJETIVO de saldo para el 31-dic y
calculamos cuánto ocio podemos permitirnos sin poner en riesgo ese objetivo.

    Meses_Restantes      = 12 − mes_actual + 1
    Proyección_Cierre    = Saldo a inicio del mes + Σ(ingresos previstos
                           − gastos NO-ocio previstos) de los meses restantes
                           (= con cuánto acabaríamos gastando 0 € en ocio)
    Bolsa_Ocio_Total     = Proyección_Cierre − Objetivo_Saldo_Fin_Año
    Margen_Mensual       = max(Bolsa_Ocio_Total / Meses_Restantes, 0)

Seguridad: si la bolsa es ≤ 0 (ni ahorrando todo el ocio llegamos al objetivo),
el margen es 0 € y la tarjeta avisa de recortar gastos fijos.

El consumo en tiempo real se mide sobre los tags de ocio del mes en curso.
"""
from __future__ import annotations

import sqlite3
from datetime import date

# Clasificación de tags padre (por nombre en minúsculas → robusto a ids).
# Tags PADRE considerados ocio/caprichos (lo demás es gasto comprometido, ya
# contemplado en la proyección del Forecast). Deporte NO es ocio: es su propia
# categoría presupuestada.
OCIO_TAGS = {"ocio", "ropa", "oficina alba", "oficina franco"}

DEFAULT_OBJETIVO = 10000.0
# Reparto del margen entre los DOS usuarios reales (por defecto 50/50). El gasto
# común se reparte desglosándolo (% Ocio Alba / % Ocio Franco), no con una banda
# "Conjunto" que diluya la responsabilidad individual.
DEFAULT_PCT = {"alba": 50.0, "franco": 50.0}


# ---------------------------------------------------------------------------
# Configuración (persistida en db_meta como pares clave/valor)
# ---------------------------------------------------------------------------
def get_config(conn: sqlite3.Connection) -> dict:
    """Lee la config del Pocket Money; siembra los valores por defecto la primera
    vez (quedan registrados en la base de datos)."""
    seeds = {
        "pocket_objetivo_fin_anio": str(DEFAULT_OBJETIVO),
        "pocket_pct_alba": str(DEFAULT_PCT["alba"]),
        "pocket_pct_franco": str(DEFAULT_PCT["franco"]),
    }
    for k, v in seeds.items():
        conn.execute("INSERT INTO db_meta (key, value) VALUES (?, ?) "
                     "ON CONFLICT (key) DO NOTHING", (k, v))
    conn.commit()
    rows = {r["key"]: r["value"] for r in conn.execute(
        "SELECT key, value FROM db_meta WHERE key LIKE 'pocket_%'")}

    def _f(key, default):
        try:
            return float(rows.get(key, default))
        except (TypeError, ValueError):
            return default

    objetivo = _f("pocket_objetivo_fin_anio", DEFAULT_OBJETIVO)
    pct = {
        "alba": max(_f("pocket_pct_alba", DEFAULT_PCT["alba"]), 0.0),
        "franco": max(_f("pocket_pct_franco", DEFAULT_PCT["franco"]), 0.0),
    }
    total = pct["alba"] + pct["franco"]
    if total <= 0:
        pct = dict(DEFAULT_PCT)
        total = 100.0
    frac = {k: v / total for k, v in pct.items()}   # normalizado a 1
    return {"objetivo_fin_anio": round(objetivo, 2), "pct": pct, "frac": frac}


def set_config(conn: sqlite3.Connection, objetivo_fin_anio: float | None = None,
               pct_alba: float | None = None, pct_franco: float | None = None) -> dict:
    if objetivo_fin_anio is not None:
        conn.execute("INSERT INTO db_meta (key, value) VALUES (?, ?) "
                     "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                     ("pocket_objetivo_fin_anio", str(max(0.0, float(objetivo_fin_anio)))))
    for key, val in (("pocket_pct_alba", pct_alba),
                     ("pocket_pct_franco", pct_franco)):
        if val is not None:
            conn.execute("INSERT INTO db_meta (key, value) VALUES (?, ?) "
                         "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                         (key, str(max(0.0, float(val)))))
    conn.commit()
    return get_config(conn)


# Solo dos bandas reales: cada gasto de ocio se imputa a Alba o a Franco. Un
# gasto común se desglosa (p. ej. 50% Ocio Alba / 50% Ocio Franco) desde Cuentas.
_CUBOS = ("alba", "franco")


# ---------------------------------------------------------------------------
# Configuración de tags de ocio / "no presupuestado" (por cubo) — editable en UI
# ---------------------------------------------------------------------------
def _quien(name: str, owner: str) -> str:
    """Heurística de respaldo para la siembra inicial: asigna por nombre/titular.
    Solo dos bandas (alba/franco); ante la duda, Alba (reasignable en la UI)."""
    n = (name or "").lower()
    o = (owner or "").upper()
    if "franco" in n:
        return "franco"
    if "alba" in n:
        return "alba"
    if o == "FRANCO":
        return "franco"
    return "alba"


def _seed_ocio_config(conn: sqlite3.Connection) -> None:
    """Siembra inicial de la config de ocio desde la heurística legacy (tags cuyo
    padre se llamaba Ocio/Ropa/Oficina…), bucketeados por nombre. Solo si está
    vacía; a partir de ahí manda lo que configure el usuario en la UI."""
    tags = conn.execute("SELECT id, display_name, parent_id FROM tags").fetchall()
    ocio_parents = {t["id"] for t in tags
                    if t["parent_id"] is None and (t["display_name"] or "").strip().lower() in OCIO_TAGS}
    candidatos = [t for t in tags if t["id"] in ocio_parents or t["parent_id"] in ocio_parents]
    # Si un padre de ocio tiene subtags, sembramos los subtags (no el padre).
    parents_con_hijo = {t["parent_id"] for t in candidatos if t["parent_id"] in ocio_parents}
    for t in candidatos:
        es_padre = t["id"] in ocio_parents
        if es_padre and t["id"] in parents_con_hijo:
            continue
        bucket = _quien((t["display_name"] or ""), "")
        conn.execute("INSERT INTO pocket_ocio_tags (tag_id, bucket) VALUES (?, ?) "
                     "ON CONFLICT (tag_id) DO NOTHING",
                     (t["id"], bucket))
    conn.commit()


def get_ocio_config(conn: sqlite3.Connection) -> dict:
    """Devuelve {tag_id: bucket} de los tags marcados como ocio/no presupuestado.
    Siembra valores por defecto la primera vez."""
    rows = conn.execute("SELECT tag_id, bucket FROM pocket_ocio_tags").fetchall()
    if not rows:
        _seed_ocio_config(conn)
        rows = conn.execute("SELECT tag_id, bucket FROM pocket_ocio_tags").fetchall()
    return {r["tag_id"]: r["bucket"] for r in rows}


def set_ocio_tag(conn: sqlite3.Connection, tag_id: int, bucket: str | None) -> None:
    """Asigna un tag a una persona (alba/franco) o lo quita (bucket None).
    Cualquier banda fuera de _CUBOS (p. ej. la antigua 'conjunto') se elimina."""
    if bucket in _CUBOS:
        conn.execute("INSERT INTO pocket_ocio_tags (tag_id, bucket) VALUES (?, ?) "
                     "ON CONFLICT (tag_id) DO UPDATE SET bucket = EXCLUDED.bucket",
                     (int(tag_id), bucket))
    else:
        conn.execute("DELETE FROM pocket_ocio_tags WHERE tag_id = ?", (int(tag_id),))
    conn.commit()


def _ocio_tag_ids(conn: sqlite3.Connection) -> set[int]:
    """IDs de tags configurados como ocio + (si alguno es padre) sus subtags."""
    cfg = get_ocio_config(conn)
    ids = set(cfg)
    if ids:
        ph = ",".join("?" * len(ids))
        for r in conn.execute(f"SELECT id FROM tags WHERE parent_id IN ({ph})", list(ids)):
            ids.add(r["id"])
    return ids


def _bucket_de(conn_cfg: dict, tag_id, subtag_id) -> str | None:
    """Cubo de un movimiento según la config (prioriza el subtag)."""
    if subtag_id is not None and subtag_id in conn_cfg:
        return conn_cfg[subtag_id]
    if tag_id is not None and tag_id in conn_cfg:
        return conn_cfg[tag_id]
    return None


def _committed_ocio(conn: sqlite3.Connection, year: int, mes: int) -> dict:
    """Importe de ocio que YA está comprometido (gastos programados + deudas),
    por (tag_id, subtag_id) para el mes dado.

    Es el ÚNICO "escudo" válido frente al margen de disfrute: un gasto de ocio
    cuenta como "ya contemplado" solo si es un GASTO PROGRAMADO o una DEUDA. El
    presupuesto MANUAL de una categoría de ocio NO protege (el ocio espontáneo
    erosiona el margen aunque quepa en el presupuesto).

    Clave: (parent_id, subtag_id) para subtags; (tag_id, None) para padres —
    igual que en el Forecast.
    """
    from src.deudas import deudas_previsiones_mensuales
    from src.gastos_programados import aportaciones_mensuales as gp_aportaciones

    committed: dict = {}
    for key, importe in deudas_previsiones_mensuales(conn, year).items():
        t_id, sub_id, m = key
        if m == mes and importe > 0:
            committed[(t_id, sub_id)] = committed.get((t_id, sub_id), 0.0) + importe
    for key, importe in gp_aportaciones(conn, year)["gastos"].items():
        t_id, sub_id, m = key
        if m == mes and importe > 0:
            committed[(t_id, sub_id)] = committed.get((t_id, sub_id), 0.0) + importe
    return committed


def _consumo_no_presupuestado(conn: sqlite3.Connection, year: int, mes: int,
                              data: dict) -> tuple[dict, dict]:
    """Consumo de ocio que erosiona el margen de disfrute, por cubo.

    Regla: un gasto de ocio descuenta del margen SALVO la parte que ya está
    comprometida como GASTO PROGRAMADO o DEUDA. Es decir:

        consumo = max(real_neto − comprometido(GP + deudas), 0)

    El presupuesto MANUAL de la categoría NO protege: el ocio espontáneo (que no
    es ni gasto programado ni deuda) cuenta ÍNTEGRO aunque no se haya superado el
    presupuesto. Devuelve (over, real) por cubo.
    """
    mi = mes - 1
    over = {c: 0.0 for c in _CUBOS}
    real_cubo = {c: 0.0 for c in _CUBOS}
    cfg = get_ocio_config(conn)
    if not cfg:
        return over, real_cubo
    committed = _committed_ocio(conn, year, mes)

    rows = data["gastos"]["rows"]
    configurados = set(cfg)
    # Evitar doble conteo: si un padre y alguno de sus subtags están configurados,
    # usamos los subtags (saltamos el padre).
    padres_con_hijo = {r["parent_id"] for r in rows
                       if r["is_subtag"] and r["tag_id"] in configurados and r["parent_id"] in configurados}
    for r in rows:
        bucket = cfg.get(r["tag_id"])
        if bucket not in over:          # ignora None y bandas legacy (conjunto)
            continue
        if (not r["is_subtag"]) and r["tag_id"] in padres_con_hijo:
            continue
        real_v = r["monthly_real"][mi]        # neto (gasto − reembolsos)
        # Escudo = SOLO lo comprometido (gasto programado + deuda); el
        # presupuesto manual NO protege frente al margen de disfrute.
        if r["is_subtag"]:
            com_key = (r["parent_id"], r["tag_id"])
        else:
            com_key = (r["tag_id"], None)
        com_v = committed.get(com_key, 0.0)
        if real_v > 0:
            real_cubo[bucket] += real_v
        exceso = real_v - com_v
        if exceso > 0:
            over[bucket] += exceso

    over = {c: round(v, 2) for c, v in over.items()}
    real_cubo = {c: round(v, 2) for c, v in real_cubo.items()}
    return over, real_cubo


def auditoria_ocio(conn: sqlite3.Connection, year: int, mes: int,
                   propietario: str) -> list[dict]:
    """Movimientos reales de ocio del mes que caen en una banda (alba/franco),
    según la config de tags del usuario — para el modal de auditoría."""
    propietario = (propietario or "").lower()
    if propietario not in _CUBOS:
        return []
    cfg = get_ocio_config(conn)
    ocio_ids = _ocio_tag_ids(conn)
    if not ocio_ids:
        return []
    ph = ",".join("?" * len(ocio_ids))
    ym = f"{year:04d}-{mes:02d}"
    rows = conn.execute(
        f"""
        SELECT t.id, t.fecha_operacion AS fecha, t.concepto, t.importe,
               t.tag_id, t.subtag_id, c.alias AS cuenta,
               ptg.display_name AS padre, stg.display_name AS sub
        FROM transactions t
        JOIN cuentas c ON c.id = t.cuenta_id
        LEFT JOIN tags stg ON stg.id = t.subtag_id
        LEFT JOIN tags ptg ON ptg.id = t.tag_id
        WHERE substr(t.fecha_operacion, 1, 7) = ?
          AND t.importe < 0
          AND COALESCE(t.tiene_hijos, 0) = 0
          AND (t.tag_id IN ({ph}) OR t.subtag_id IN ({ph}))
        ORDER BY t.importe ASC
        """,
        [ym, *ocio_ids, *ocio_ids],
    ).fetchall()
    out = []
    for r in rows:
        if _bucket_de(cfg, r["tag_id"], r["subtag_id"]) != propietario:
            continue
        out.append({
            "id": r["id"],
            "fecha": r["fecha"],
            "concepto": r["concepto"],
            "importe": round(float(r["importe"]), 2),
            "cuenta": r["cuenta"],
            "tag": (f"{r['padre']} / {r['sub']}" if r["sub"] else (r["padre"] or "—")),
        })
    return out


def listar_ocio_config(conn: sqlite3.Connection) -> dict:
    """Para el modal de configuración: tags asignados por cubo + todos los tags
    disponibles (para buscar y añadir)."""
    cfg = get_ocio_config(conn)
    tags = conn.execute(
        "SELECT t.id, t.display_name, t.parent_id, p.display_name AS padre "
        "FROM tags t LEFT JOIN tags p ON p.id = t.parent_id "
        "WHERE t.is_visible = 1 AND COALESCE(t.es_transferencia,0) = 0 "
        "ORDER BY COALESCE(p.display_name, t.display_name), t.parent_id IS NOT NULL, t.display_name"
    ).fetchall()
    def _nombre(t):
        return f"{t['padre']} / {t['display_name']}" if t["padre"] else t["display_name"]
    buckets = {c: [] for c in _CUBOS}
    legacy = []                      # tags asignados a una banda ya eliminada (conjunto)
    disponibles = []
    for t in tags:
        item = {"id": t["id"], "nombre": _nombre(t), "es_subtag": t["parent_id"] is not None}
        b = cfg.get(t["id"])
        if b in buckets:
            buckets[b].append(item)
        elif b is not None:          # 'conjunto' u otra banda en desuso
            legacy.append(item)
        disponibles.append(item)
    return {"buckets": buckets, "legacy": legacy, "disponibles": disponibles}


def _ingresos_por_persona(conn: sqlite3.Connection, year: int, mes: int) -> tuple[float, float]:
    """Ingresos reales del mes (importe > 0, sin transferencias) por titular →
    base del reparto proporcional."""
    ym = f"{year:04d}-{mes:02d}"
    rows = conn.execute(
        """
        SELECT o.code AS code,
               COALESCE(SUM(CASE WHEN t.importe > 0 THEN t.importe END), 0) AS ing
        FROM transactions t
        JOIN cuentas c ON c.id = t.cuenta_id
        JOIN owners o ON o.id = c.owner_id
        LEFT JOIN tags tg ON tg.id = COALESCE(t.subtag_id, t.tag_id)
        WHERE substr(t.fecha_operacion, 1, 7) = ?
          AND COALESCE(t.tiene_hijos, 0) = 0
          AND COALESCE(tg.es_transferencia, 0) = 0
        GROUP BY o.code
        """,
        (ym,),
    ).fetchall()
    d = {r["code"]: float(r["ing"] or 0) for r in rows}
    return d.get("ALBA", 0.0), d.get("FRANCO", 0.0)


# ---------------------------------------------------------------------------
# Cálculo principal — Presupuesto inverso por objetivo anual
# ---------------------------------------------------------------------------
def margen_disfrute(conn: sqlite3.Connection, year: int, mes: int) -> dict:
    from src import forecast as f
    data = f.get_resumen_anio(conn, year)   # memoizado en flask.g
    hoy = date.today()
    mi = mes - 1
    if not (0 <= mi < 12):
        mes = hoy.month
        mi = mes - 1

    # Paso A · Meses que quedan (incluido el actual).
    meses_restantes = 12 - mes + 1

    # Paso B · Proyección de cierre de año: la ÚNICA verdad es el "Saldo previsto
    # proyectado" de DICIEMBRE que ya calcula la matriz del Forecast (mes 12). No
    # se recalcula iterativamente (evita duplicar saldos).
    saldos = data.get("saldos") or {}
    proyeccion = saldos.get("fin_anio")
    if proyeccion is None:
        proy_list = saldos.get("proyectado") or []
        proyeccion = proy_list[11] if len(proy_list) == 12 and proy_list[11] is not None else 0.0
    proyeccion = round(float(proyeccion), 2)

    cfg = get_config(conn)
    objetivo = cfg["objetivo_fin_anio"]

    # Paso C · Bolsa total de ocio para los meses restantes.
    bolsa = round(proyeccion - objetivo, 2)

    # Paso D · Margen mensual (con regla de seguridad).
    if bolsa <= 0 or meses_restantes <= 0:
        margen_mensual = 0.0
    else:
        margen_mensual = round(bolsa / meses_restantes, 2)

    # Reparto del margen mensual entre los dos usuarios (alba / franco).
    frac = cfg["frac"]
    margen = {c: round(margen_mensual * frac[c], 2) for c in _CUBOS}
    # Ajuste de redondeo para que sumen exactamente el margen mensual.
    margen["franco"] = round(margen_mensual - margen["alba"], 2)

    # Consumo que erosiona el margen = ocio NO presupuestado (real − comprometido),
    # por cubo. Lo presupuestado no cuenta (ya está en la proyección de diciembre).
    over, real = _consumo_no_presupuestado(conn, year, mes, data)
    consumo = round(sum(over.values()), 2)
    restante_cubo = {c: round(margen[c] - over[c], 2) for c in _CUBOS}
    restante = round(margen_mensual - consumo, 2)

    # ----- Rastreador de Consecuencias Futuras (el "baño de realidad") ---------
    # Ocio ya GOZADO en lo que va de año (ene..mes), discrecional, por banda.
    gozado_cubo = {c: 0.0 for c in _CUBOS}
    for m in range(1, mes + 1):
        over_m, _r = _consumo_no_presupuestado(conn, year, m, data)
        for c in _CUBOS:
            gozado_cubo[c] += over_m[c]
    gozado_cubo = {c: round(v, 2) for c, v in gozado_cubo.items()}
    ocio_gozado_anio = round(sum(gozado_cubo.values()), 2)

    # Bolsa anual TOTAL (como si no se hubiera gastado nada de ocio) y restante
    # real (= bolsa actual). Por construcción: total − gozado = restante.
    bolsa_total_anual = round(bolsa + ocio_gozado_anio, 2)
    bolsa_restante_real = round(bolsa, 2)

    # Proyección de consecuencia por persona: si esta persona se pasa este mes,
    # ¿a cuánto baja su margen para los MESES FUTUROS (sin contar el actual)?
    #   bolsa individual restante − lo gastado este mes, repartido en (meses−1).
    meses_futuros = meses_restantes - 1
    bolsa_cubo = {c: bolsa * frac[c] for c in _CUBOS}              # bag individual (mes actual + futuros)
    bolsa_restante_cubo = {c: round(bolsa_cubo[c] - gozado_cubo[c], 2) for c in _CUBOS}
    nuevo_margen_futuro = {}
    for c in _CUBOS:
        bag_futuro = bolsa_cubo[c] - over[c]                      # tras el gasto de ESTE mes
        nuevo_margen_futuro[c] = round(max(bag_futuro / meses_futuros, 0.0), 2) if meses_futuros > 0 else 0.0
    excedido_cubo = {c: over[c] > margen[c] + 0.005 for c in _CUBOS}

    def _pct(c, m):
        return round(min((c / m * 100) if m > 0 else (100.0 if c > 0 else 0.0), 100.0), 1)

    def _estado(rest, m):
        if m <= 0:
            return "agotado" if rest < 0 else "ok"
        if rest < 0:
            return "agotado"
        if (m - rest) / m >= 0.8:
            return "alerta"
        return "ok"

    estado_cubo = {c: _estado(restante_cubo[c], margen[c]) for c in _CUBOS}

    if bolsa <= 0:
        estado = "recorte"
    elif restante < 0:
        estado = "agotado"
    elif any(estado_cubo[c] == "alerta" for c in _CUBOS):
        estado = "alerta"
    else:
        estado = "ok"

    from src.forecast import MESES_ES
    out = {
        "disponible": True,
        "year": year,
        "mes": mes,
        "mes_nombre": MESES_ES[mi],
        "meses_restantes": meses_restantes,
        "proyeccion_cierre": proyeccion,
        "objetivo": round(objetivo, 2),
        "bolsa_ocio_total": bolsa,
        "margen_mensual": margen_mensual,
        "pct": cfg["pct"],
        # Totales
        "consumo": consumo,
        "restante": restante,
        "estado": estado,
        # Rastreador de Consecuencias Futuras (baño de realidad)
        "meses_futuros": meses_futuros,
        "ocio_gozado_anio": ocio_gozado_anio,
        "bolsa_total_anual": bolsa_total_anual,
        "bolsa_restante_real": bolsa_restante_real,
    }
    # Bloque por cubo: margen / consumo (no presupuestado) / real (ocio total) /
    # restante / pct / estado / proyección de consecuencia.
    for c in _CUBOS:
        out[f"margen_{c}"] = margen[c]
        out[f"consumo_{c}"] = over[c]
        out[f"real_{c}"] = real[c]
        out[f"restante_{c}"] = restante_cubo[c]
        out[f"pct_{c}"] = _pct(over[c], margen[c])
        out[f"estado_{c}"] = estado_cubo[c]
        out[f"gozado_{c}"] = gozado_cubo[c]
        out[f"bolsa_restante_{c}"] = bolsa_restante_cubo[c]
        out[f"nuevo_margen_futuro_{c}"] = nuevo_margen_futuro[c]
        out[f"excedido_{c}"] = excedido_cubo[c]
    return out
