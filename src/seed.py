"""Datos iniciales: owners y bancos por defecto.

Idempotente: INSERT OR IGNORE — re-ejecutar no duplica.
"""
from __future__ import annotations

import sqlite3

OWNERS = [
    # (code, display_name, sort_order)
    ("ALBA",     "Alba",     1),
    ("FRANCO",   "Franco",   2),
    ("CONJUNTO", "Conjunto", 3),
]

BANCOS = [
    # (code, display_name, color, initial)
    ("BBVA",       "BBVA",       "#004481", "B"),
    ("CAIXABANK",  "CaixaBank",  "#007EAE", "C"),
    ("IMAGINBANK", "ImaginBank", "#00CFFF", "i"),
    ("SABADELL",   "Sabadell",   "#0073AA", "S"),
    ("BANKINTER",  "Bankinter",  "#FF6600", "bk"),
    ("AMEX",       "American Express", "#2E77BB", "AX"),
    ("CAJAMAR",    "Cajamar",    "#00A651", "Cj"),
    ("OTRO",       "Otro banco", "#64748B", "?"),
]


def seed_owners(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT INTO owners (code, display_name, sort_order) VALUES (?, ?, ?) "
        "ON CONFLICT (code) DO NOTHING",
        OWNERS,
    )


def seed_bancos(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT INTO bancos (code, display_name, color, initial) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (code) DO NOTHING",
        BANCOS,
    )


TAGS_DEFAULT = [
    # (code, display_name, color)
    # NOTA: estos tags se INSERT-OR-IGNORE en cada arranque, así que si un día
    # los borras y vuelves a ver alguno → es porque sigue en esta lista.
    # Los tags Comidas/Otros/Suministros/Trabajo se eliminaron por petición
    # del usuario (estructura nueva con Tag+Subtag). No incluirlos en seed.
    ("HOGAR",          "Hogar",         "#3b82f6"),
    ("SUPERMERCADO",   "Supermercado",  "#f97316"),
    ("SUSCRIPCIONES",  "Suscripciones", "#8b5cf6"),
    ("COCHE",          "Coche",         "#64748b"),
    ("GASOLINA",       "Gasolina",      "#ca8a04"),
    ("TRANSPORTE",     "Transporte",    "#06b6d4"),
    ("SALUD",          "Salud",         "#10b981"),
    ("PSICOLOGA",      "Psicóloga",     "#14b8a6"),
    ("GIMNASIO",       "Gimnasio",      "#84cc16"),
    ("OCIO",           "Ocio",          "#ec4899"),
    ("ROPA",           "Ropa",          "#a855f7"),
    ("INGRESOS",       "Ingreso",       "#16a34a"),
]


def seed_tags(conn: sqlite3.Connection) -> None:
    # Insertar si no existe
    conn.executemany(
        "INSERT INTO tags (code, display_name, color, is_default) VALUES (?, ?, ?, 1) "
        "ON CONFLICT (code) DO NOTHING",
        TAGS_DEFAULT,
    )
    # Actualizar color SOLO si está usando el placeholder gris (#94a3b8) por
    # haber sido creado manualmente sin color específico. No tocar tags que
    # tengan ya color personalizado.
    for code, _name, color in TAGS_DEFAULT:
        if color == "#94a3b8":
            continue
        conn.execute(
            "UPDATE tags SET color = ?, is_default = 1 "
            "WHERE code = ? AND (color = '#94a3b8' OR color IS NULL)",
            (color, code),
        )


# ============================================================================
# JERARQUÍA TAG → SUB TAG
# ============================================================================

PARENTS_NUEVOS = [
    # (code, display_name, color)
    ("DEPORTE",        "Deporte",        "#84cc16"),  # lime (Gimnasio se mueve aquí dentro)
    ("OFICINA_ALBA",   "Oficina Alba",   "#f472b6"),  # rosa
    ("OFICINA_FRANCO", "Oficina Franco", "#6366f1"),  # índigo
]


# Cuando convertimos un tag existente en subtag de otro, sus transacciones
# pasan automáticamente al nuevo tag padre (via migración en db.py).
TAGS_A_SUBTAGS = [
    # (code_subtag, code_parent)
    ("SUPERMERCADO", "HOGAR"),
    ("GASOLINA",     "COCHE"),
    ("GIMNASIO",     "DEPORTE"),
    ("PSICOLOGA",    "SALUD"),
]


# Nuevos subtags a crear, agrupados por parent
SUBTAGS_NUEVOS: dict[str, list[tuple[str, str]]] = {
    "HOGAR": [
        ("SUMINISTRO_LUZ",  "Suministro Luz"),
        ("SUMINISTRO_GAS",  "Suministro Gas"),
        ("SUMINISTRO_AGUA", "Suministro Agua"),
        ("WIFI",            "Wifi"),
        ("ALQUILER",        "Alquiler"),
        ("OBJETOS_CASA",    "Objetos casa"),
    ],
    "COCHE": [
        ("PRESTAMO_COCHE",       "Préstamo Coche"),
        ("REVISION_MECANICO",    "Revisión / Mecánico"),
        ("SEGURO_COCHE",         "Seguro Coche"),
        ("IMPUESTO_CIRCULACION", "Impuesto Circulación"),
        ("PARKING",              "Parking"),
        ("OTROS_COCHE",          "Otros Coche"),
    ],
    "OCIO": [
        ("SALIDAS_FRANCO",    "Salidas Franco"),
        ("SALIDAS_ALBA",      "Salidas Alba"),
        ("SALIDAS_CONJUNTAS", "Salidas Conjuntas"),
    ],
    "DEPORTE": [
        ("BICICLETA",      "Bicicleta"),
        ("ROPA_DEPORTIVA", "Ropa Deportiva"),
        ("CURSAS",         "Cursas"),
    ],
    "TRANSPORTE": [
        ("TAXI",         "Taxi"),
        ("T_MOBILITAT",  "T-Mobilitat"),
    ],
    "SALUD": [
        ("SEGURO_MEDICO", "Seguro Médico"),
        ("DENTISTA",      "Dentista"),
        ("RINOPLASTIA",   "Rinoplastia"),
        ("NUTRICIONISTA", "Nutricionista"),
        ("MEDICAMENTOS",  "Medicamentos"),
    ],
    "OFICINA_ALBA": [
        ("OFI_ALBA_COMIDAS",    "Comidas oficina"),
        ("OFI_ALBA_TRANSPORTE", "Transporte oficina"),
    ],
    "OFICINA_FRANCO": [
        ("OFI_FRANCO_COMIDAS",    "Comidas oficina"),
        ("OFI_FRANCO_TRANSPORTE", "Transporte oficina"),
    ],
    "ROPA": [
        ("ROPA_ALBA",   "Ropa Alba"),
        ("ROPA_FRANCO", "Ropa Franco"),
    ],
    "SUSCRIPCIONES": [
        ("SUB_SPOTIFY",      "Spotify"),
        ("SUB_NETFLIX",      "Netflix"),
        ("SUB_APPLE_MUSIC",  "Apple Music"),
        ("SUB_ICLOUD",       "iCloud"),
        ("SUB_DISNEY",       "Disney+"),
        ("SUB_DAZN",         "DAZN"),
        ("SUB_YOUTUBE",      "YouTube Premium"),
        ("SUB_CHATGPT",      "ChatGPT"),
        ("SUB_GEMINI",       "Gemini"),
        ("SUB_CLAUDE",       "Claude"),
        ("SUB_AMAZON_PRIME", "Amazon Prime"),
    ],
    "INGRESOS": [
        ("NOMINA_ALBA",    "Nómina Alba"),
        ("BONUS_ALBA",     "Bonus Alba"),
        ("EXTRA_ALBA",     "Extra Alba"),
        ("NOMINA_FRANCO",  "Nómina Franco"),
    ],
}


def seed_parents_nuevos(conn: sqlite3.Connection) -> None:
    """Crea los parents nuevos: Deporte, Oficina Alba, Oficina Franco."""
    for code, name, color in PARENTS_NUEVOS:
        conn.execute(
            "INSERT INTO tags (code, display_name, color, is_default) "
            "VALUES (?, ?, ?, 1) ON CONFLICT (code) DO NOTHING",
            (code, name, color),
        )


def convertir_a_subtags(conn: sqlite3.Connection) -> None:
    """Convierte tags existentes en subtags del parent indicado.

    Si el tag ya tiene parent_id, no se toca.
    """
    for sub_code, parent_code in TAGS_A_SUBTAGS:
        parent = conn.execute(
            "SELECT id FROM tags WHERE code = ?", (parent_code,)
        ).fetchone()
        sub = conn.execute(
            "SELECT id, parent_id FROM tags WHERE code = ?", (sub_code,)
        ).fetchone()
        if not parent or not sub or sub["parent_id"] is not None:
            continue
        conn.execute(
            "UPDATE tags SET parent_id = ? WHERE id = ?",
            (parent["id"], sub["id"]),
        )


def seed_subtags(conn: sqlite3.Connection) -> None:
    """Crea todos los subtags definidos en SUBTAGS_NUEVOS.

    El color del subtag se hereda del parent al renderizar (no se guarda
    en la fila para evitar tener que mantener sincronizado).
    """
    for parent_code, subtags in SUBTAGS_NUEVOS.items():
        parent = conn.execute(
            "SELECT id, color FROM tags WHERE code = ?", (parent_code,)
        ).fetchone()
        if not parent:
            continue
        for sub_code, sub_name in subtags:
            conn.execute(
                "INSERT INTO tags (code, display_name, color, parent_id, is_default) "
                "VALUES (?, ?, ?, ?, 1) ON CONFLICT (code) DO NOTHING",
                (sub_code, sub_name, parent["color"], parent["id"]),
            )
