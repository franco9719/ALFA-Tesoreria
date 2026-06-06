"""Aprendizaje supervisado simple: extrae patrones de las transacciones que
el usuario ha aprobado manualmente (tag_status='aprobado') y los aplica a
otras transacciones similares (las pone como 'sugerido' para que el usuario
las confirme o rechace).

Heurística:
  1. Normaliza cada concepto a 1-2 tokens significativos (ignora palabras
     genéricas tipo "bizum", "pago", "transferencia").
  2. Aprende dos mapas:
       - learned_2: {"alcampo vilanova": SUPERMERCADO} (2 tokens, específico)
       - learned_1: {"alcampo": SUPERMERCADO}          (1 token, fallback)
  3. Para cada candidata (sin tag o aún sugerida), prueba primero learned_2;
     si no encaja, prueba learned_1. Si encaja con un tag distinto del actual,
     lo cambia (manteniendo el status='sugerido' para que el usuario apruebe).
  4. Cuando hay varios tags posibles para una misma clave (p.ej. el usuario
     aprobó "Bizum picoteo" como Comidas pero otro "Bizum nómina" como
     Ingresos), gana el MÁS FRECUENTE. Empate → conservar el actual.

No es ML — es una regla mecánica de "vista una, etiqueta las demás iguales".
Pero funciona bien para datos repetitivos como movimientos bancarios.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter


# Palabras genéricas que no aportan información (aparecen en muchas categorías)
GENERIC_TOKENS = {
    "bizum", "pago", "recibo", "transferencia", "traspaso", "compra",
    "cargo", "abono", "ingreso", "envio", "enviado", "recibido", "factura",
    "tarjeta", "credito", "crédito", "debito", "débito", "operacion",
    "operación", "adeudo", "cuenta", "con", "del", "para", "por",
}


def _tokens(concepto: str) -> list[str]:
    """Extrae tokens significativos del concepto.

    - Lower-case
    - Recorta sufijos típicos ("· Pago con tarjeta", "· Recibo", ...)
    - Divide por espacios y caracteres separadores comunes (*, ., -, /)
    - Descarta tokens cortos (<3 chars) y números puros
    """
    if not concepto:
        return []
    s = concepto.lower()
    # Recorta sufijos típicos a partir del separador "·"
    s = re.split(r"\s*·\s*(pago con|recibo|cargo|abono|adeudo|operaci)", s)[0]
    # Tokenizar
    raw = re.split(r"[\s\*\.\-,;/:|]+", s)
    out = []
    for t in raw:
        t = t.strip()
        if not t or len(t) < 3:
            continue
        if t.isdigit():
            continue
        out.append(t)
    return out


def _key1(concepto: str) -> str | None:
    """Primer token significativo (saltando 'bizum', 'pago', etc. si vienen primero)."""
    toks = _tokens(concepto)
    for t in toks:
        if t not in GENERIC_TOKENS:
            return t
    # Solo tokens genéricos: devuelve el primero igualmente
    return toks[0] if toks else None


def _key2(concepto: str) -> str | None:
    """Primer + segundo token significativos."""
    toks = _tokens(concepto)
    sig = [t for t in toks if t not in GENERIC_TOKENS]
    if not sig:
        sig = toks
    if not sig:
        return None
    if len(sig) == 1:
        return sig[0]
    return f"{sig[0]} {sig[1]}"


def aprender_y_aplicar(
    conn: sqlite3.Connection,
    cuenta_id: int | None = None,
) -> dict:
    """Aprende del set aprobado y aplica a no-aprobado.

    Args:
        cuenta_id: si se pasa, aprendizaje y aplicación se limitan a esa cuenta.

    Returns dict con métricas:
        keys_1, keys_2:    número de patrones aprendidos
        candidatos:        transacciones evaluadas
        aplicadas:         transacciones que cambiaron de tag
    """
    where_aprobado = ["tag_status = 'aprobado'", "tag_id IS NOT NULL"]
    where_candidato = ["(tag_status IS NULL OR tag_status = 'sugerido')"]
    params: list = []
    if cuenta_id is not None:
        where_aprobado.append("cuenta_id = ?")
        where_candidato.append("cuenta_id = ?")
        params = [cuenta_id]

    aprobados = conn.execute(
        f"SELECT concepto, tag_id FROM transactions WHERE {' AND '.join(where_aprobado)}",
        params,
    ).fetchall()

    # Construir contadores por clave
    m1: dict[str, Counter] = {}
    m2: dict[str, Counter] = {}
    for r in aprobados:
        k1 = _key1(r["concepto"])
        k2 = _key2(r["concepto"])
        if k1:
            m1.setdefault(k1, Counter())[r["tag_id"]] += 1
        if k2 and k2 != k1:
            m2.setdefault(k2, Counter())[r["tag_id"]] += 1

    # Resolver: el más frecuente gana
    learned_1 = {k: c.most_common(1)[0][0] for k, c in m1.items()}
    learned_2 = {k: c.most_common(1)[0][0] for k, c in m2.items()}

    # Aplicar a candidatos
    candidatos = conn.execute(
        f"SELECT id, concepto, tag_id FROM transactions WHERE {' AND '.join(where_candidato)}",
        params,
    ).fetchall()

    n_aplicadas = 0
    for c in candidatos:
        k2 = _key2(c["concepto"])
        k1 = _key1(c["concepto"])
        target = learned_2.get(k2) or learned_1.get(k1)
        if target is not None and c["tag_id"] != target:
            conn.execute(
                "UPDATE transactions SET tag_id = ?, tag_status = 'sugerido' WHERE id = ?",
                (target, c["id"]),
            )
            n_aplicadas += 1
    conn.commit()

    return {
        "keys_1": len(learned_1),
        "keys_2": len(learned_2),
        "candidatos": len(candidatos),
        "aplicadas": n_aplicadas,
    }


def propagar_tag_a_similares(
    conn: sqlite3.Connection,
    tx_id: int,
    max_aplicadas: int = 500,
    umbral_similitud: float = 0.90,
) -> dict:
    """Tras asignar/aprobar un tag (y opcionalmente sub tag) en una transacción,
    propaga (status='sugerido') el MISMO tag Y sub tag a las transacciones con
    una descripción igual o muy parecida.

    Esto convierte el flujo "click → click → click → click" (uno a uno) en un
    solo click: el usuario aprueba 'Somos estupendas' una vez y las otras 3
    aparecen sugeridas con el mismo tag/subtag automáticamente.

    Criterio de "parecido" (basta con que se cumpla UNO):
      - Misma huella de tokens (key2 de 2 tokens; si no, key1 de 1 token).
      - Similitud textual >= `umbral_similitud` (90% por defecto), medida con
        difflib sobre la descripción normalizada (sin acentos/signos). Esto
        captura erratas y variaciones ("ALCAMPO VILANOVA" ≈ "ALCAMPO VILANOVA 2").

    Reglas:
      - Solo afecta a transacciones sin estado o en 'sugerido'. NUNCA toca
        las que el usuario ya aprobó manualmente (status='aprobado').
      - Copia tanto tag_id como subtag_id de la transacción de origen.
      - No re-escribe transacciones que ya tienen exactamente el mismo
        tag_id + subtag_id.
    """
    from src.similares import ratio as _sim_ratio

    src = conn.execute(
        "SELECT concepto, tag_id, subtag_id FROM transactions WHERE id = ?",
        (tx_id,),
    ).fetchone()
    if not src or not src["tag_id"]:
        return {"aplicadas": 0, "key": None}

    src_tag = src["tag_id"]
    src_subtag = src["subtag_id"]
    src_concepto = src["concepto"]
    src_key2 = _key2(src_concepto)
    src_key1 = _key1(src_concepto)
    if not src_key1:
        return {"aplicadas": 0, "key": None}

    rows = conn.execute(
        """
        SELECT id, concepto, tag_id, subtag_id
        FROM transactions
        WHERE id != ?
          AND (tag_status IS NULL OR tag_status = 'sugerido')
        """,
        (tx_id,),
    ).fetchall()

    n = 0
    for c in rows:
        if n >= max_aplicadas:
            break
        c_key2 = _key2(c["concepto"])
        c_key1 = _key1(c["concepto"])

        # 1) Match por huella de tokens.
        es_similar = False
        if src_key2 and c_key2 == src_key2:
            es_similar = True
        elif src_key1 and c_key1 == src_key1:
            es_similar = True
        # 2) Match por similitud textual (>= umbral).
        if not es_similar and _sim_ratio(src_concepto, c["concepto"]) >= umbral_similitud:
            es_similar = True

        if not es_similar:
            continue
        # Ya tiene exactamente el mismo tag + subtag: nada que hacer.
        if c["tag_id"] == src_tag and c["subtag_id"] == src_subtag:
            continue

        conn.execute(
            "UPDATE transactions SET tag_id = ?, subtag_id = ?, "
            "tag_status = 'sugerido' WHERE id = ?",
            (src_tag, src_subtag, c["id"]),
        )
        n += 1
    conn.commit()
    return {"aplicadas": n, "key": src_key2 or src_key1}
