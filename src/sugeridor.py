"""Motor de sugerencias de tags en 3 capas, con aprendizaje continuo.

Dado el concepto de un movimiento, intenta adivinar (tag_id, subtag_id) usando,
en orden de prioridad:

  Capa 1 · Semántica: ¿la descripción contiene el nombre de un Tag/Subtag o
           alguno de sus sinónimos/palabras clave? (campo tags.keywords).
  Capa 2 · Aprendizaje de aprobados: ¿coincide la descripción (exacta o por
           tokens clave) con la de un movimiento que el usuario ya aprobó?
  Capa 3 · Difusa al 80%: ¿se parece >= 80% (difflib) a la descripción de algún
           movimiento aprobado? Hereda su etiquetado.
  (Fallback) reglas regex históricas del sistema (suscripciones, suministros…).

El motor se construye UNA vez (cachea su "conocimiento") y se aplica a muchos
movimientos — barato para reanalizar el histórico completo.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter
from difflib import SequenceMatcher

from src.similares import normalizar as _norm
from src.movimientos import normalizar_concepto
from src.learner import _key1, _key2

UMBRAL_FUZZY = 0.80
_MIN_TERM = 3  # longitud mínima de una palabra clave para evitar ruido


class MotorSugerencias:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._cargar_semantica(conn)
        self._cargar_aprobados(conn)

    # ----- Capa 1: términos semánticos (nombre + keywords) -----
    def _cargar_semantica(self, conn: sqlite3.Connection) -> None:
        self.terminos: list[tuple] = []   # (es_subtag, longitud, tag_id, subtag_id, termino)
        self.code_map: dict[str, tuple] = {}
        for r in conn.execute(
            "SELECT id, code, display_name, parent_id, keywords, is_visible FROM tags"
        ).fetchall():
            if r["parent_id"]:
                tid, sid, es_sub = r["parent_id"], r["id"], True
            else:
                tid, sid, es_sub = r["id"], None, False
            self.code_map[r["code"]] = (tid, sid)
            if not r["is_visible"]:
                continue
            terms = [r["display_name"] or ""]
            if r["keywords"]:
                terms += r["keywords"].split(",")
            for term in terms:
                nt = _norm(term)
                if len(nt) >= _MIN_TERM:
                    self.terminos.append((es_sub, len(nt), tid, sid, nt))
        # Preferir subtags (más específicos) y términos más largos.
        self.terminos.sort(key=lambda x: (x[0], x[1]), reverse=True)

    # ----- Capas 2 y 3: conocimiento de movimientos aprobados -----
    def _cargar_aprobados(self, conn: sqlite3.Connection) -> None:
        exact: dict[str, Counter] = {}
        m2: dict[str, Counter] = {}
        m1: dict[str, Counter] = {}
        fuzzy: dict[str, tuple] = {}
        for r in conn.execute(
            "SELECT concepto, tag_id, subtag_id FROM transactions "
            "WHERE tag_status = 'aprobado' AND tag_id IS NOT NULL"
        ).fetchall():
            key = (r["tag_id"], r["subtag_id"])
            nd = normalizar_concepto(r["concepto"])
            if nd:
                exact.setdefault(nd, Counter())[key] += 1
                fuzzy.setdefault(nd, key)
            k2, k1 = _key2(r["concepto"]), _key1(r["concepto"])
            if k2:
                m2.setdefault(k2, Counter())[key] += 1
            if k1:
                m1.setdefault(k1, Counter())[key] += 1
        self.exact = {k: c.most_common(1)[0][0] for k, c in exact.items()}
        self.k2 = {k: c.most_common(1)[0][0] for k, c in m2.items()}
        self.k1 = {k: c.most_common(1)[0][0] for k, c in m1.items()}
        self.fuzzy_items = list(fuzzy.items())  # [(norm_desc, (tag,subtag))]

    # ----- Sugerencia para un concepto -----
    def sugerir(self, concepto: str) -> tuple[int | None, int | None]:
        nc = _norm(concepto)

        # Capa 1 · Semántica.
        # El término debe empezar en frontera de palabra y NO continuar con otra
        # letra (sí puede ir pegado a dígitos/símbolos: "Glovo07dec", "Amazon123"
        # → matchean "glovo"/"amazon"; pero "gasolina" NO matchea la clave "gas").
        for _es_sub, _len, tid, sid, term in self.terminos:
            if re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z])", nc):
                return tid, sid

        nd = normalizar_concepto(concepto)

        # Capa 2 · Aprendizaje de aprobados (exacto → tokens)
        if nd and nd in self.exact:
            return self.exact[nd]
        k2 = _key2(concepto)
        if k2 and k2 in self.k2:
            return self.k2[k2]
        k1 = _key1(concepto)
        if k1 and k1 in self.k1:
            return self.k1[k1]

        # Capa 3 · Difusa al 80%
        if nd and self.fuzzy_items:
            mejor, mejor_r = None, 0.0
            for cand_nd, key in self.fuzzy_items:
                ratio = SequenceMatcher(None, nd, cand_nd).ratio()
                if ratio > mejor_r:
                    mejor_r, mejor = ratio, key
            if mejor_r >= UMBRAL_FUZZY:
                return mejor

        # Fallback · reglas regex históricas
        try:
            from src.tag_suggester import sugerir_tag_code
            code = sugerir_tag_code(concepto, "", 0.0, None)
            if code and code in self.code_map:
                return self.code_map[code]
        except Exception:
            pass

        return None, None


def aplicar_motor(
    conn: sqlite3.Connection,
    cuenta_id: int | None = None,
    solo_sin_tag: bool = True,
) -> dict:
    """Aplica el motor a los movimientos y deja las sugerencias como
    tag_status='sugerido'.

    - solo_sin_tag=True: solo toca movimientos sin tag (tag_id IS NULL). No pisa
      lo aprobado ni lo ya sugerido.
    Devuelve {analizados, sugeridos}.
    """
    motor = MotorSugerencias(conn)
    where = ["tag_id IS NULL"] if solo_sin_tag else [
        "(tag_status IS NULL OR tag_status = 'sugerido')"
    ]
    params: list = []
    if cuenta_id is not None:
        where.append("cuenta_id = ?")
        params.append(cuenta_id)
    rows = conn.execute(
        f"SELECT id, concepto FROM transactions WHERE {' AND '.join(where)}",
        params,
    ).fetchall()

    sugeridos = 0
    for r in rows:
        tid, sid = motor.sugerir(r["concepto"])
        if tid is not None:
            conn.execute(
                "UPDATE transactions SET tag_id = ?, subtag_id = ?, "
                "tag_status = 'sugerido' WHERE id = ?",
                (tid, sid, r["id"]),
            )
            sugeridos += 1
    conn.commit()
    return {"analizados": len(rows), "sugeridos": sugeridos}
