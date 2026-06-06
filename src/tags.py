"""CRUD de tags + asignación a movimientos."""
from __future__ import annotations

import re
import sqlite3


def listar_tags(conn: sqlite3.Connection) -> list[dict]:
    """Lista todos los tags (parents y subtags). Útil para selectores."""
    rows = conn.execute(
        "SELECT id, code, display_name, color, is_default, parent_id "
        "FROM tags ORDER BY is_default DESC, display_name ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def listar_tags_padres(conn: sqlite3.Connection) -> list[dict]:
    """Tags de primer nivel visibles (is_visible=1, sin parent_id).

    Los tags marcados como no visibles siguen existiendo en la BD y los
    movimientos pueden tenerlos asignados (se renderizan correctamente),
    pero no aparecen como opciones en pickers ni en filtros.
    """
    rows = conn.execute(
        "SELECT id, code, display_name, color, is_default "
        "FROM tags WHERE parent_id IS NULL AND is_visible = 1 "
        "ORDER BY display_name ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def listar_subtags(conn: sqlite3.Connection, parent_id: int) -> list[dict]:
    """Subtags de un parent dado."""
    rows = conn.execute(
        "SELECT id, code, display_name, color, is_default "
        "FROM tags WHERE parent_id = ? "
        "ORDER BY display_name ASC",
        (parent_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def listar_subtags_por_parent(conn: sqlite3.Connection) -> dict[int, list[dict]]:
    """Devuelve {parent_id: [subtags]} — útil para precargar al frontend."""
    rows = conn.execute(
        "SELECT id, code, display_name, color, parent_id "
        "FROM tags WHERE parent_id IS NOT NULL "
        "ORDER BY display_name ASC"
    ).fetchall()
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(int(r["parent_id"]), []).append(dict(r))
    return out


def _slugify(name: str) -> str:
    """Genera un code a partir del display_name."""
    s = name.strip().upper()
    s = re.sub(r"[ÁÀÄÂ]", "A", s)
    s = re.sub(r"[ÉÈËÊ]", "E", s)
    s = re.sub(r"[ÍÌÏÎ]", "I", s)
    s = re.sub(r"[ÓÒÖÔ]", "O", s)
    s = re.sub(r"[ÚÙÜÛ]", "U", s)
    s = re.sub(r"[^A-Z0-9]+", "_", s)
    return s.strip("_") or "TAG"


def crear_tag(conn: sqlite3.Connection, display_name: str, color: str | None = None) -> dict:
    """Crea un tag. Si existe el code lo devuelve sin duplicar."""
    name = display_name.strip()
    if not name:
        raise ValueError("Nombre de tag vacío")
    code = _slugify(name)
    color = color or "#94a3b8"
    # Intentar insertar; si ya existe, devolver el existente.
    cur = conn.execute(
        "INSERT INTO tags (code, display_name, color, is_default) "
        "VALUES (?, ?, ?, 0) ON CONFLICT (code) DO NOTHING",
        (code, name, color),
    )
    conn.commit()
    row = conn.execute(
        "SELECT id, code, display_name, color, is_default FROM tags WHERE code = ?",
        (code,),
    ).fetchone()
    return dict(row)


def asignar_tag(conn: sqlite3.Connection, tx_id: int, tag_id: int | None) -> None:
    """Asigna (o desasigna si tag_id=None) un tag a un movimiento.

    Si tag_id corresponde a un subtag, automáticamente se asigna también el
    parent. Si tag_id es un parent, se mantiene el subtag SOLO si pertenece
    a ese parent; en caso contrario se limpia.

    Asignar manualmente marca tag_status='aprobado' (el usuario lo eligió).
    """
    if tag_id is None:
        conn.execute(
            "UPDATE transactions SET tag_id = NULL, subtag_id = NULL, "
            "tag_status = NULL WHERE id = ?",
            (tx_id,),
        )
    else:
        # ¿Es subtag? Si lo es, el "verdadero" tag_id es su parent.
        r = conn.execute(
            "SELECT id, parent_id FROM tags WHERE id = ?", (tag_id,)
        ).fetchone()
        if not r:
            return
        if r["parent_id"]:
            # Es un subtag: tag_id = parent, subtag_id = el elegido
            conn.execute(
                "UPDATE transactions SET tag_id = ?, subtag_id = ?, "
                "tag_status = 'aprobado' WHERE id = ?",
                (r["parent_id"], tag_id, tx_id),
            )
        else:
            # Es parent. Conservamos el subtag actual solo si es hijo de este
            # parent; si no, lo limpiamos.
            cur_sub = conn.execute(
                "SELECT subtag_id FROM transactions WHERE id = ?", (tx_id,)
            ).fetchone()
            keep = None
            if cur_sub and cur_sub["subtag_id"] is not None:
                es_hijo = conn.execute(
                    "SELECT 1 FROM tags WHERE id = ? AND parent_id = ?",
                    (cur_sub["subtag_id"], tag_id),
                ).fetchone()
                keep = cur_sub["subtag_id"] if es_hijo else None
            # Si el tag tiene subtags y no hay subtag elegido → queda PENDIENTE
            # (sugerido), no aprobado: falta completar la categorización.
            if keep is None and tag_tiene_subtags(conn, tag_id):
                estado = "sugerido"
            else:
                estado = "aprobado"
            conn.execute(
                "UPDATE transactions SET tag_id = ?, subtag_id = ?, tag_status = ? "
                "WHERE id = ?",
                (tag_id, keep, estado, tx_id),
            )
    conn.commit()


def asignar_subtag(conn: sqlite3.Connection, tx_id: int, subtag_id: int | None) -> None:
    """Asigna sólo el subtag. El tag_id padre se ajusta automáticamente.

    Si subtag_id=None, sólo limpia el subtag (mantiene el parent).
    """
    if subtag_id is None:
        conn.execute(
            "UPDATE transactions SET subtag_id = NULL WHERE id = ?",
            (tx_id,),
        )
    else:
        r = conn.execute(
            "SELECT parent_id FROM tags WHERE id = ?", (subtag_id,)
        ).fetchone()
        if not r or not r["parent_id"]:
            return
        conn.execute(
            "UPDATE transactions SET tag_id = ?, subtag_id = ?, "
            "tag_status = 'aprobado' WHERE id = ?",
            (r["parent_id"], subtag_id, tx_id),
        )
    conn.commit()


def tag_tiene_subtags(conn: sqlite3.Connection, tag_id: int) -> bool:
    """True si el tag (parent) tiene al menos un subtag."""
    r = conn.execute(
        "SELECT 1 FROM tags WHERE parent_id = ? LIMIT 1", (tag_id,)
    ).fetchone()
    return r is not None


def aprobar_sugerencia(conn: sqlite3.Connection, tx_id: int) -> bool:
    """Pasa una sugerencia a aprobada — SOLO si está completa.

    Regla: para aprobar hace falta tag Y subtag. Excepción: si el tag no tiene
    ningún subtag definido, se permite aprobar solo con el tag.

    Devuelve True si se aprobó; False si falta el subtag (no se aprueba).
    """
    r = conn.execute(
        "SELECT tag_id, subtag_id FROM transactions WHERE id = ?", (tx_id,)
    ).fetchone()
    if not r or r["tag_id"] is None:
        return False
    if r["subtag_id"] is None and tag_tiene_subtags(conn, r["tag_id"]):
        return False  # el tag tiene subtags pero no se ha elegido ninguno
    conn.execute(
        "UPDATE transactions SET tag_status = 'aprobado' WHERE id = ?", (tx_id,)
    )
    conn.commit()
    return True


# Condición SQL reutilizable: un movimiento es "aprobable" si tiene tag y, o bien
# subtag, o bien su tag no tiene subtags definidos.
SQL_APROBABLE = (
    "tag_id IS NOT NULL AND ("
    "subtag_id IS NOT NULL OR "
    "tag_id NOT IN (SELECT parent_id FROM tags WHERE parent_id IS NOT NULL)"
    ")"
)


def rechazar_sugerencia(conn: sqlite3.Connection, tx_id: int) -> None:
    """Rechaza la sugerencia: quita el tag y resetea status."""
    conn.execute(
        "UPDATE transactions SET tag_id = NULL, tag_status = NULL WHERE id = ?",
        (tx_id,),
    )
    conn.commit()
