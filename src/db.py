"""Bootstrap de base de datos · DUAL-MODE (SQLite local / PostgreSQL en prod).

  · Si existe la env var DATABASE_URL → PostgreSQL (Supabase).
  · Si NO existe                      → SQLite en ./data/tesoreria.db (local).

El resto del código sigue escribiendo `conn.execute("... ?", params)` y usando
filas estilo sqlite3.Row. En modo Postgres, una fina capa de compatibilidad:
  - traduce los `?`→`%s` y escapa los `%` literales,
  - emula `.lastrowid` con `SELECT lastval()`,
  - devuelve filas indexables por nombre Y por posición,
así que NO hay que reescribir las ~410 consultas existentes. La DDL SQLite se
traduce a Postgres en runtime con `_to_pg()` (no se mantiene un esquema doble).
"""
from __future__ import annotations

import os
import sqlite3                       # stdlib: siempre disponible (lo usa el modo local)
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()                    # carga .env en local; en prod no hace nada
except Exception:
    pass

DATABASE_URL = os.environ.get("DATABASE_URL")
IS_PG = bool(DATABASE_URL)

# Rutas locales (siempre definidas: las usa el modo SQLite y algún importer).
try:
    from config import DATA_DIR as _DATA_DIR, DB_PATH as _DB_PATH
    DATA_DIR = Path(_DATA_DIR)
    DB_PATH = Path(_DB_PATH)
except Exception:
    ROOT = Path(__file__).resolve().parent.parent
    DATA_DIR = ROOT / "data"
    DB_PATH = DATA_DIR / "tesoreria.db"


# ───────────────────────── Backend A · PostgreSQL (Supabase) ─────────────────
if IS_PG:
    import psycopg
    from psycopg import Cursor as _PgCursor

    IntegrityError = psycopg.errors.IntegrityError      # → `except db.IntegrityError`

    class Row(dict):
        """Fila indexable por nombre (r['col']) Y por posición (r[0])."""
        __slots__ = ("_seq",)
        def __init__(self, pairs, seq):
            super().__init__(pairs)
            self._seq = seq
        def __getitem__(self, k):
            return self._seq[k] if isinstance(k, int) else super().__getitem__(k)

    def _row_factory(cur):
        cols = [c.name for c in (cur.description or [])]
        return lambda values: Row(zip(cols, values), values)

    class _Cursor(_PgCursor):
        @property
        def lastrowid(self):
            """Emula sqlite3.lastrowid con la última secuencia de la sesión."""
            self.execute("SELECT lastval()")
            return self.fetchone()[0]

    def _translate(sql: str) -> str:
        # Solo se invoca cuando HAY params: duplica % literales y ? → %s.
        return sql.replace("%", "%%").replace("?", "%s")

    class Connection:
        """Misma API que usamos de sqlite3.Connection (execute/commit/with…)."""
        def __init__(self, pg):
            self._pg = pg
        def execute(self, sql, params=None):
            cur = self._pg.cursor()
            if params:
                cur.execute(_translate(sql), params)
            else:
                cur.execute(sql)        # sin params: psycopg no parsea %, va literal
            return cur
        def executemany(self, sql, seq):
            cur = self._pg.cursor()
            cur.executemany(_translate(sql), list(seq))
            return cur
        def executescript(self, script):
            for stmt in script.split(";"):
                s = stmt.strip()
                if s:
                    with self._pg.cursor() as c:
                        c.execute(s)
        def commit(self):   self._pg.commit()
        def rollback(self): self._pg.rollback()
        def close(self):    self._pg.close()
        def __enter__(self): return self
        def __exit__(self, et, ev, tb):
            try:
                self._pg.commit() if et is None else self._pg.rollback()
            finally:
                self._pg.close()

    def connect() -> "Connection":
        pg = psycopg.connect(DATABASE_URL, row_factory=_row_factory,
                             cursor_factory=_Cursor, autocommit=False)
        return Connection(pg)

# ───────────────────────── Backend B · SQLite (local, intacto) ───────────────
else:
    IntegrityError = sqlite3.IntegrityError

    def connect() -> sqlite3.Connection:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn


def _to_pg(ddl: str) -> str:
    """Traduce DDL de SQLite a PostgreSQL (solo lo que usa nuestro esquema):
      · `id INTEGER PRIMARY KEY`  → columna IDENTITY (autoincremental). Solo la
        columna llamada exactamente `id` (no toca PKs como pocket_ocio_tags.tag_id).
      · `REAL`                    → `DOUBLE PRECISION`.
      · `datetime('now')`/`date('now')` (defaults) → `to_char(now(), …)`.
    Los FK quedan como INTEGER y casan con el PK INTEGER IDENTITY (mismo tipo).
    """
    import re
    ddl = re.sub(r"\bid(\s+)INTEGER PRIMARY KEY",
                 r"id\1INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY", ddl)
    ddl = re.sub(r"\bREAL\b", "DOUBLE PRECISION", ddl)
    ddl = ddl.replace("(datetime('now'))", "(to_char(now(),'YYYY-MM-DD HH24:MI:SS'))")
    ddl = ddl.replace("(date('now'))", "(to_char(now(),'YYYY-MM-DD'))")
    return ddl


SCHEMA = """
CREATE TABLE IF NOT EXISTS owners (
    id           INTEGER PRIMARY KEY,
    code         TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    sort_order   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bancos (
    id           INTEGER PRIMARY KEY,
    code         TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    color        TEXT,          -- color hex para badge/avatar
    initial      TEXT           -- letra(s) iniciales si no hay logo
);

CREATE TABLE IF NOT EXISTS cuentas (
    id              INTEGER PRIMARY KEY,
    alias           TEXT NOT NULL,
    owner_id        INTEGER NOT NULL REFERENCES owners(id),
    banco_id        INTEGER NOT NULL REFERENCES bancos(id),
    tipo            TEXT NOT NULL CHECK (tipo IN ('corriente','ahorro','tarjeta_credito','prestamo')),

    -- IBAN / cuenta corriente / ahorro
    iban_full       TEXT,       -- IBAN completo (opcional, lo guardamos enmascarado al mostrar)
    iban_last4      TEXT,

    -- Tarjeta de crédito
    tarjeta_last4   TEXT,
    limite          REAL,
    dia_cargo       INTEGER,    -- día del mes (1-31)

    -- Préstamo
    importe_total   REAL,
    cuota_mensual   REAL,
    fecha_apertura  TEXT,       -- ISO YYYY-MM-DD
    fecha_cierre    TEXT,

    -- Común
    saldo_inicial   REAL DEFAULT 0,
    estado          TEXT NOT NULL DEFAULT 'activa' CHECK (estado IN ('activa','cerrada')),
    notas           TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_cuentas_owner ON cuentas(owner_id);
CREATE INDEX IF NOT EXISTS idx_cuentas_banco ON cuentas(banco_id);

CREATE TABLE IF NOT EXISTS transactions (
    id              INTEGER PRIMARY KEY,
    cuenta_id       INTEGER NOT NULL REFERENCES cuentas(id) ON DELETE CASCADE,
    fecha_operacion TEXT NOT NULL,                 -- ISO YYYY-MM-DD
    fecha_valor     TEXT,
    concepto        TEXT NOT NULL,
    observaciones   TEXT,
    importe         REAL NOT NULL,                 -- positivo=ingreso, negativo=gasto
    saldo_post      REAL,                          -- saldo reportado por el banco
    tipo            TEXT,                          -- INGRESO/DEBITO/TRANSFERENCIA/...
    hash_dedup      TEXT,                          -- para evitar duplicados al re-importar
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (cuenta_id, hash_dedup)
);

CREATE INDEX IF NOT EXISTS idx_tx_cuenta ON transactions(cuenta_id);
CREATE INDEX IF NOT EXISTS idx_tx_fecha  ON transactions(fecha_operacion);

CREATE TABLE IF NOT EXISTS tags (
    id           INTEGER PRIMARY KEY,
    code         TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    color        TEXT,
    is_default   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS db_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Usuarios de acceso (login privado de la pareja). Sin registro público: los
-- usuarios se crean con el script crear_usuarios.py. La contraseña se guarda
-- SIEMPRE hasheada (Werkzeug), nunca en texto plano.
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    nombre        TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Tags/subtags que cuentan como "gasto de disfrute / no presupuestado" (Pocket
-- Money), asignados a un cubo: alba / franco / conjunto. Configurable desde la UI.
CREATE TABLE IF NOT EXISTS pocket_ocio_tags (
    tag_id INTEGER PRIMARY KEY REFERENCES tags(id) ON DELETE CASCADE,
    bucket TEXT NOT NULL CHECK (bucket IN ('alba', 'franco', 'conjunto'))
);

CREATE TABLE IF NOT EXISTS budgets (
    id         INTEGER PRIMARY KEY,
    tag_id     INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    year       INTEGER NOT NULL,
    month      INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    amount     REAL    NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tag_id, year, month)
);
CREATE INDEX IF NOT EXISTS idx_budgets_ym  ON budgets(year, month);
CREATE INDEX IF NOT EXISTS idx_budgets_tag ON budgets(tag_id);

CREATE TABLE IF NOT EXISTS retos (
    id                  INTEGER PRIMARY KEY,
    nombre              TEXT NOT NULL,
    descripcion         TEXT,
    icono               TEXT,
    color               TEXT DEFAULT '#3b82f6',
    precio_total        REAL NOT NULL,
    fecha_inicio        TEXT NOT NULL DEFAULT (date('now')),
    fecha_objetivo      TEXT,

    -- 'individual' o 'conjunto'
    tipo_reto           TEXT NOT NULL CHECK (tipo_reto IN ('individual', 'conjunto')),
    creado_por_owner_id INTEGER NOT NULL REFERENCES owners(id),

    -- Solo si tipo_reto = 'conjunto': '50_50' | 'proporcional' | 'libre'
    reparto_conjunto    TEXT,

    -- Ahorros: para individual usar `ahorrado_individual`. Para conjunto
    -- usar `ahorrado_alba` y `ahorrado_franco` (los dos owners por defecto).
    ahorrado_individual REAL NOT NULL DEFAULT 0,
    ahorrado_alba       REAL NOT NULL DEFAULT 0,
    ahorrado_franco     REAL NOT NULL DEFAULT 0,

    estado              TEXT NOT NULL DEFAULT 'activo'
                          CHECK (estado IN ('activo', 'completado', 'archivado')),
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_retos_estado ON retos(estado);
CREATE INDEX IF NOT EXISTS idx_retos_tipo   ON retos(tipo_reto);

CREATE TABLE IF NOT EXISTS gastos_programados (
    id           INTEGER PRIMARY KEY,
    nombre       TEXT NOT NULL,
    descripcion  TEXT,
    tag_id       INTEGER REFERENCES tags(id),
    subtag_id    INTEGER REFERENCES tags(id),
    importe      REAL NOT NULL,             -- siempre positivo, signo lo da es_ingreso
    fecha_inicio TEXT NOT NULL,              -- ISO YYYY-MM-DD
    fecha_fin    TEXT,                       -- NULL = indefinido
    es_ingreso   INTEGER NOT NULL DEFAULT 0, -- 0=gasto, 1=ingreso recurrente
    activo       INTEGER NOT NULL DEFAULT 1,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_gp_tag    ON gastos_programados(tag_id);
CREATE INDEX IF NOT EXISTS idx_gp_activo ON gastos_programados(activo);

-- Matriz de importes por año/mes de cada gasto programado. Permite cuotas
-- variables (ej. wifi 130€ ene-jun, 50€ jul-dic) y rejillas distintas por año.
-- Si un gasto no tiene filas aquí, el Forecast usa el modelo legado
-- (importe + frecuencia + fecha_inicio/fin).
CREATE TABLE IF NOT EXISTS gasto_importes (
    id        INTEGER PRIMARY KEY,
    gasto_id  INTEGER NOT NULL REFERENCES gastos_programados(id) ON DELETE CASCADE,
    year      INTEGER NOT NULL,
    month     INTEGER NOT NULL,
    amount    REAL NOT NULL,
    UNIQUE(gasto_id, year, month)
);
CREATE INDEX IF NOT EXISTS idx_gi_gasto ON gasto_importes(gasto_id);

-- Buzón de sugerencias / feedback ubicuo. Cada nota se apunta al vuelo desde
-- el botón flotante y se revisa luego en Configuración.
CREATE TABLE IF NOT EXISTS feedback (
    id         INTEGER PRIMARY KEY,
    texto      TEXT NOT NULL,
    contexto   TEXT,                       -- página/URL desde la que se apuntó
    archivado  INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_feedback_arch ON feedback(archivado);

-- Aportaciones automáticas a retos detectadas por el matcher tolerante.
-- UNIQUE(reto_id, transaction_id) hace el matcher idempotente: re-ejecutarlo
-- no vuelve a sumar el mismo movimiento.
CREATE TABLE IF NOT EXISTS reto_aportaciones (
    id             INTEGER PRIMARY KEY,
    reto_id        INTEGER NOT NULL REFERENCES retos(id) ON DELETE CASCADE,
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    importe        REAL NOT NULL,
    fecha_match    TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (reto_id, transaction_id)
);
CREATE INDEX IF NOT EXISTS idx_reto_aport_reto ON reto_aportaciones(reto_id);

-- Módulo de Gestión y Amortización de Deudas (espejo invertido de Retos).
CREATE TABLE IF NOT EXISTS deudas (
    id                  INTEGER PRIMARY KEY,
    nombre_deuda        TEXT NOT NULL,
    descripcion         TEXT,
    icono               TEXT,
    color               TEXT DEFAULT '#dc2626',
    importe_total_deuda REAL NOT NULL,
    cuota_mensual       REAL NOT NULL DEFAULT 0,
    fecha_inicio        TEXT NOT NULL DEFAULT (date('now')),
    fecha_fin           TEXT,                       -- calculada según plazos
    amortizado_actual   REAL NOT NULL DEFAULT 0,
    estado              TEXT NOT NULL DEFAULT 'activa'
                          CHECK (estado IN ('activa', 'liquidada', 'archivada')),
    cuenta_corriente_id INTEGER REFERENCES cuentas(id) ON DELETE SET NULL,
    tag_id              INTEGER REFERENCES tags(id),
    subtag_id           INTEGER REFERENCES tags(id),
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_deudas_estado ON deudas(estado);
CREATE INDEX IF NOT EXISTS idx_deudas_cuenta ON deudas(cuenta_corriente_id);

-- Pagos/amortizaciones de una deuda. transaction_id NULL = pago manual.
-- UNIQUE(deuda_id, transaction_id) hace idempotente la conciliación automática.
CREATE TABLE IF NOT EXISTS deuda_pagos (
    id             INTEGER PRIMARY KEY,
    deuda_id       INTEGER NOT NULL REFERENCES deudas(id) ON DELETE CASCADE,
    transaction_id INTEGER REFERENCES transactions(id) ON DELETE CASCADE,
    importe        REAL NOT NULL,
    fecha          TEXT,
    tipo           TEXT NOT NULL DEFAULT 'manual',  -- 'auto' (conciliado) | 'manual'
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (deuda_id, transaction_id)
);
CREATE INDEX IF NOT EXISTS idx_deuda_pagos_deuda ON deuda_pagos(deuda_id);

-- Conciliación de transferencias internas: registro de parejas confirmadas
-- manualmente desde el modal de conciliación del Forecast. `tipo`:
--   'pareja'          → tx_id y contraparte_id son dos movimientos reales.
--   'ajuste_apertura' → contraparte_id es un asiento virtual creado en la
--                       cuenta técnica para netear un huérfano sin pareja real.
CREATE TABLE IF NOT EXISTS transfer_links (
    id             INTEGER PRIMARY KEY,
    tx_id          INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    contraparte_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    tipo           TEXT NOT NULL DEFAULT 'pareja',
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (tx_id, contraparte_id)
);
CREATE INDEX IF NOT EXISTS idx_transfer_links_tx ON transfer_links(tx_id);
CREATE INDEX IF NOT EXISTS idx_transfer_links_contra ON transfer_links(contraparte_id);

-- Asientos de ajuste técnico (auditoría contable de las correcciones de
-- tesorería). Cada asiento documenta formalmente una corrección: su concepto,
-- el importe total compensado y una descripción de qué movimientos reales se
-- neutralizaron. Las líneas (tabla hija) guardan un *snapshot* de cada
-- movimiento huérfano afectado para que la auditoría sobreviva aunque el
-- movimiento original se borre.
CREATE TABLE IF NOT EXISTS asientos_ajuste (
    id                  INTEGER PRIMARY KEY,
    fecha_ajuste        TEXT NOT NULL DEFAULT (datetime('now')),
    concepto_origen     TEXT NOT NULL,
    importe_ajustado    REAL NOT NULL,
    descripcion_detalle TEXT
);
CREATE TABLE IF NOT EXISTS asiento_ajuste_lineas (
    id             INTEGER PRIMARY KEY,
    asiento_id     INTEGER NOT NULL REFERENCES asientos_ajuste(id) ON DELETE CASCADE,
    transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    rol            TEXT NOT NULL DEFAULT 'huerfano',   -- 'huerfano' | 'virtual'
    fecha          TEXT,
    concepto       TEXT,
    cuenta         TEXT,
    importe        REAL
);
CREATE INDEX IF NOT EXISTS idx_asiento_lineas_asiento ON asiento_ajuste_lineas(asiento_id);
"""

# Las columnas extra se añaden con ALTER TABLE (migración suave)
MIGRATIONS = [
    "ALTER TABLE transactions ADD COLUMN tag_id INTEGER REFERENCES tags(id)",
    # tag_status: NULL, 'sugerido' (pendiente aprobación), 'aprobado' (confirmado).
    "ALTER TABLE transactions ADD COLUMN tag_status TEXT",
    # es_ingreso clasifica el tag para el módulo Forecast.
    "ALTER TABLE tags ADD COLUMN es_ingreso INTEGER NOT NULL DEFAULT 0",
    # Jerarquía Tag → Sub Tag. Si parent_id es NULL, el tag es de primer nivel.
    "ALTER TABLE tags ADD COLUMN parent_id INTEGER REFERENCES tags(id)",
    # subtag_id complementa al tag_id (tag padre) en cada transacción.
    "ALTER TABLE transactions ADD COLUMN subtag_id INTEGER REFERENCES tags(id)",
    # is_visible controla si el tag aparece en pickers/filtros. Los tags
    # ocultos siguen existiendo en la BD (no rompen movimientos existentes)
    # pero no se ofrecen como opción para nuevas asignaciones.
    "ALTER TABLE tags ADD COLUMN is_visible INTEGER NOT NULL DEFAULT 1",
    # es_gasto complementa a es_ingreso. Un tag puede ser ambos (p.ej. Ocio
    # donde algún amigo te devuelve dinero por una salida).
    "ALTER TABLE tags ADD COLUMN es_gasto INTEGER NOT NULL DEFAULT 0",
    # Integración Retos ↔ Forecast: el reto se asocia a un tag/subtag, y al
    # detectarlo en una transacción real se completa automáticamente.
    "ALTER TABLE retos ADD COLUMN tag_id INTEGER REFERENCES tags(id)",
    "ALTER TABLE retos ADD COLUMN subtag_id INTEGER REFERENCES tags(id)",
    "ALTER TABLE retos ADD COLUMN palabras_clave TEXT",
    "ALTER TABLE retos ADD COLUMN fecha_completado TEXT",
    "ALTER TABLE retos ADD COLUMN transaction_id_match INTEGER REFERENCES transactions(id)",
    # Ahorro acumulado por el matcher tolerante (aportaciones automáticas desde
    # cuentas de ahorro). Se suma al ahorrado manual al calcular el progreso.
    "ALTER TABLE retos ADD COLUMN ahorrado_auto REAL NOT NULL DEFAULT 0",
    # Estado de importación: 'confirmado' (normal) o 'sospechoso_duplicado'
    # (coincide con el histórico; pendiente de que el usuario decida).
    "ALTER TABLE transactions ADD COLUMN estado_importacion TEXT NOT NULL DEFAULT 'confirmado'",
    # Enlace al movimiento original con el que un sospechoso forma pareja.
    "ALTER TABLE transactions ADD COLUMN duplicado_de INTEGER REFERENCES transactions(id)",
    # Palabras clave / sinónimos del tag para el motor de sugerencias semántico.
    "ALTER TABLE tags ADD COLUMN keywords TEXT",
    # ----- Gastos recurrentes/fijos: cuenta, frecuencia y ajustes de pareja -----
    "ALTER TABLE gastos_programados ADD COLUMN cuenta_corriente_id INTEGER REFERENCES cuentas(id)",
    "ALTER TABLE gastos_programados ADD COLUMN frecuencia TEXT NOT NULL DEFAULT 'mensual'",
    # Margen de tolerancia (%) para el matcher por importe (luz/gas varían).
    "ALTER TABLE gastos_programados ADD COLUMN margen_tolerancia REAL NOT NULL DEFAULT 0",
    # Reparto en pareja: '50_50' | 'proporcional' | 'alba_100' | 'franco_100'.
    "ALTER TABLE gastos_programados ADD COLUMN tipo_reparto TEXT",
    # Aviso de próximo vencimiento en el Dashboard.
    "ALTER TABLE gastos_programados ADD COLUMN alerta_vencimiento INTEGER NOT NULL DEFAULT 0",
    # Tag de "tránsito": transferencias internas entre cuentas propias. No
    # cuentan como ingreso/gasto real; se netean aparte (deben sumar 0).
    "ALTER TABLE tags ADD COLUMN es_transferencia INTEGER NOT NULL DEFAULT 0",
    # Día del mes en que se domicilia el gasto recurrente (para alertas a N días).
    "ALTER TABLE gastos_programados ADD COLUMN dia_cobro INTEGER",
    # Desglose de movimientos agrupados (split): los hijos apuntan al original
    # con split_de; el original queda con estado_importacion='desglosado' e
    # importe 0 (no computa, pero se conserva por si se revierte).
    "ALTER TABLE transactions ADD COLUMN split_de INTEGER REFERENCES transactions(id)",
    # Modelo Padre/Hijos del desglose: el PADRE (movimiento real del banco) se
    # mantiene intacto pero con tiene_hijos=1; sus importes se IGNORAN en las
    # agregaciones (se leen los de los hijos para no duplicar).
    "ALTER TABLE transactions ADD COLUMN tiene_hijos INTEGER NOT NULL DEFAULT 0",
    # Contabilidad de devengo: si un INGRESO programado (p. ej. la nómina de fin
    # de mes) está destinado al presupuesto del mes SIGUIENTE, se imputa a m+1 en
    # el Forecast (la caja/tesorería lo sigue mostrando en su fecha real).
    "ALTER TABLE gastos_programados ADD COLUMN imputar_mes_siguiente INTEGER NOT NULL DEFAULT 0",

    # Ventana de imputación flexible: un gasto fijo (p. ej. alquiler) puede caer
    # entre fin de un mes y principio del siguiente. Si el cargo real cae en el
    # rango [dia_inicio_ventana del mes anterior .. dia_fin_ventana del mes
    # vigente], se imputa por DEVENGO al mes que le corresponde cubrir, no por mes
    # natural. NULL = sin ventana flexible (comportamiento clásico por día).
    "ALTER TABLE gastos_programados ADD COLUMN dia_inicio_ventana INTEGER",
    "ALTER TABLE gastos_programados ADD COLUMN dia_fin_ventana INTEGER",

    # ---- Índices de rendimiento sobre transactions ----
    # Van en MIGRATIONS (no en SCHEMA) porque referencian columnas añadidas por
    # ALTER (tag_id/subtag_id). Las fechas son TEXT ISO filtradas con substr();
    # estos *expression indexes* casan con esos predicados (year / year-month) y
    # evitan full-scans en las agregaciones del Forecast y consultas por cuenta.
    # No tocan el camino de inserción (a diferencia de columnas year/month).
    "CREATE INDEX IF NOT EXISTS idx_tx_ym ON transactions(substr(fecha_operacion, 1, 7))",
    "CREATE INDEX IF NOT EXISTS idx_tx_year_tag ON transactions(substr(fecha_operacion, 1, 4), tag_id)",
    "CREATE INDEX IF NOT EXISTS idx_tx_year_subtag ON transactions(substr(fecha_operacion, 1, 4), subtag_id)",
    "CREATE INDEX IF NOT EXISTS idx_tx_cuenta ON transactions(cuenta_id)",
    "CREATE INDEX IF NOT EXISTS idx_tx_fecha ON transactions(fecha_operacion)",
]


def _swap_fechas_v1(conn: sqlite3.Connection) -> None:
    """One-time migration: BBVA/Caixa antes guardaban Fecha como fecha_operacion
    y Fecha valor como fecha_valor. Ahora invertimos para alinear el saldo con
    F.Valor (que es el orden real del saldo bancario).

    Solo afecta transacciones que tienen fecha_valor != NULL (las importadas
    desde BBVA/Caixa). El CSV genérico no se ve afectado.
    """
    import hashlib

    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("swap_fechas_v1",)
    ).fetchone()
    if already:
        return

    # Swap fechas en una sola UPDATE — SQLite evalúa expresiones con valores ORIGINALES.
    conn.execute(
        """
        UPDATE transactions
        SET fecha_operacion = fecha_valor,
            fecha_valor = fecha_operacion
        WHERE fecha_valor IS NOT NULL
          AND fecha_operacion <> fecha_valor
        """
    )

    # Recalcular hash_dedup. Si hay colisión (dos filas que tras el swap quedan
    # con la misma firma), dejamos hash NULL en la posterior — UNIQUE permite
    # múltiples NULLs en SQLite, y los datos se preservan.
    # Paso 1: vaciar todos los hashes para evitar colisiones intermedias.
    conn.execute("UPDATE transactions SET hash_dedup = NULL")
    rows = conn.execute(
        "SELECT id, cuenta_id, fecha_operacion, concepto, importe FROM transactions"
    ).fetchall()
    for r in rows:
        raw = f"{r['cuenta_id']}|{r['fecha_operacion']}|{r['concepto'][:80].lower().strip()}|{r['importe']:.2f}"
        new_hash = hashlib.md5(raw.encode("utf-8")).hexdigest()
        try:
            conn.execute(
                "UPDATE transactions SET hash_dedup = ? WHERE id = ?",
                (new_hash, r["id"]),
            )
        except sqlite3.IntegrityError:
            # Colisión: dejamos hash NULL para esta fila.
            pass

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("swap_fechas_v1", "1"),
    )


def _rehash_dedup_con_saldo_v1(conn: sqlite3.Connection) -> None:
    """One-time: recalcula hash_dedup incluyendo el saldo_post.

    Antes la huella era (cuenta|fecha|concepto|importe). Eso colapsaba líneas
    reales idénticas que solo se distinguen por el saldo acumulado (típico en
    extractos con varias transferencias iguales el mismo día). Al añadir el
    saldo, esas líneas dejan de chocar. Rehasheamos también las filas
    existentes para que un futuro re-import del mismo extracto siga
    deduplicando correctamente (en vez de duplicar por cambio de esquema).
    """
    import hashlib

    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("rehash_saldo_v1",)
    ).fetchone()
    if already:
        return

    conn.execute("UPDATE transactions SET hash_dedup = NULL")
    rows = conn.execute(
        "SELECT id, cuenta_id, fecha_operacion, concepto, importe, saldo_post "
        "FROM transactions"
    ).fetchall()
    for r in rows:
        saldo_str = f"{r['saldo_post']:.2f}" if r["saldo_post"] is not None else ""
        raw = (
            f"{r['cuenta_id']}|{r['fecha_operacion']}|"
            f"{r['concepto'][:80].lower().strip()}|{r['importe']:.2f}|{saldo_str}"
        )
        h = hashlib.md5(raw.encode("utf-8")).hexdigest()
        try:
            conn.execute(
                "UPDATE transactions SET hash_dedup = ? WHERE id = ?", (h, r["id"])
            )
        except sqlite3.IntegrityError:
            pass  # duplicado real: se deja hash NULL (SQLite permite varios NULL)

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)", ("rehash_saldo_v1", "1")
    )


def _rehash_dedup_ocurrencias_v1(conn: sqlite3.Connection) -> None:
    """One-time: recalcula hash_dedup con el esquema de OCURRENCIAS.

    Sustituye el esquema anterior (que incluía el saldo). Ahora la huella es
    (cuenta | fecha | descripción LIMPIA | importe | Nº de ocurrencia). Esto:
      - Conserva los duplicados legítimos del mismo día (ocurrencias 0,1,2…).
      - Hace que re-importar un extracto con la descripción "sucia" o "limpia"
        ('... - Pago con tarjeta') deduplique igual, porque la comparación usa
        la descripción normalizada.

    Rehasheamos las filas existentes para que coincidan con la lógica de import
    y los solapamientos futuros se bloqueen correctamente. NO borra nada.
    """
    from collections import Counter
    from src.movimientos import _hash_tx, _dedup_base

    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("rehash_ocurrencias_v1",)
    ).fetchone()
    if already:
        return

    conn.execute("UPDATE transactions SET hash_dedup = NULL")
    rows = conn.execute(
        "SELECT id, cuenta_id, fecha_operacion, concepto, importe "
        "FROM transactions ORDER BY cuenta_id, fecha_operacion, id"
    ).fetchall()
    ocurrencias: Counter = Counter()
    for r in rows:
        base = _dedup_base(r["cuenta_id"], r["fecha_operacion"], r["concepto"], r["importe"])
        idx = ocurrencias[base]
        ocurrencias[base] += 1
        h = _hash_tx(r["cuenta_id"], r["fecha_operacion"], r["concepto"], r["importe"], idx)
        try:
            conn.execute(
                "UPDATE transactions SET hash_dedup = ? WHERE id = ?", (h, r["id"])
            )
        except sqlite3.IntegrityError:
            pass  # colisión improbable: se deja NULL (SQLite admite varios NULL)

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("rehash_ocurrencias_v1", "1"),
    )


def _rehash_dedup_saldo_v2(conn: sqlite3.Connection) -> None:
    """One-time: recalcula hash_dedup con el esquema SALDO-AWARE.

    La huella pasa a basarse en el saldo del banco cuando está disponible
    (cuenta | fecha | importe | saldo | ocurrencia), de modo que un mismo
    movimiento importado en formatos distintos (PDF en catalán vs Excel en
    castellano) deduplique aunque el texto del concepto difiera. Para filas sin
    saldo se mantiene el respaldo por descripción limpia.

    No borra nada; solo re-indexa para que los solapamientos futuros entre
    formatos se bloqueen.
    """
    from collections import Counter
    from src.movimientos import _hash_tx, _dedup_base

    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("rehash_saldo_v2",)
    ).fetchone()
    if already:
        return

    conn.execute("UPDATE transactions SET hash_dedup = NULL")
    rows = conn.execute(
        "SELECT id, cuenta_id, fecha_operacion, concepto, importe, saldo_post "
        "FROM transactions ORDER BY cuenta_id, fecha_operacion, id"
    ).fetchall()
    ocurrencias: Counter = Counter()
    for r in rows:
        base = _dedup_base(
            r["cuenta_id"], r["fecha_operacion"], r["concepto"],
            r["importe"], r["saldo_post"],
        )
        idx = ocurrencias[base]
        ocurrencias[base] += 1
        h = _hash_tx(
            r["cuenta_id"], r["fecha_operacion"], r["concepto"],
            r["importe"], r["saldo_post"], idx,
        )
        try:
            conn.execute(
                "UPDATE transactions SET hash_dedup = ? WHERE id = ?", (h, r["id"])
            )
        except sqlite3.IntegrityError:
            pass

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)", ("rehash_saldo_v2", "1")
    )


def _limpiar_budgets_de_padres_v1(conn: sqlite3.Connection) -> None:
    """One-time: borra los presupuestos guardados en tags PADRE (que tienen
    subtags). Con el nuevo modelo, el tag general no se presupuesta: su Previsto
    es la suma de sus subtags. Esto elimina importes 'fantasma' que duplicaban
    el total del padre.
    """
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("limpiar_budgets_padres_v1",)
    ).fetchone()
    if already:
        return
    cur = conn.execute(
        "DELETE FROM budgets WHERE tag_id IN "
        "(SELECT DISTINCT parent_id FROM tags WHERE parent_id IS NOT NULL)"
    )
    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("limpiar_budgets_padres_v1", str(cur.rowcount)),
    )


def _seed_keywords_v1(conn: sqlite3.Connection) -> None:
    """One-time: siembra palabras clave/sinónimos en tags comunes para que el
    motor semántico funcione desde el primer momento. Solo rellena los que estén
    vacíos (no pisa lo que el usuario ya haya escrito)."""
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("seed_keywords_v1",)
    ).fetchone()
    if already:
        return
    SEED = {
        "GASOLINA": "gasolina,carburante,combustible,repsol,cepsa,galp,shell,bp,esclatoil,petrol,gasolinera",
        "SUPERMERCADO": "mercadona,carrefour,lidl,aldi,dia,consum,alcampo,bonpreu,esclat,condis,coaliment,supermercado,supercor,caprabo,bonarea",
        "GIMNASIO": "gimnasio,gym,fitness,basicfit,altafit,viva gym,anytime,crossfit",
        "PARKING": "parking,aparcamiento,saba,empark,parkimeter,parquimetro",
        "ALQUILER": "alquiler,lloguer,arrendamiento,renta,inmobiliaria",
        "SUMINISTRO_LUZ": "endesa,iberdrola,naturgy,holaluz,octopus,totalenergies,electricidad,luz",
        "SUMINISTRO_AGUA": "agua,aigues,agbar,canal isabel,emasesa,aguas,sorea",
        "SUMINISTRO_GAS": "gas natural,gas",
        "WIFI": "movistar,vodafone,orange,yoigo,masmovil,jazztel,pepephone,digi,fibra,internet,simyo,lowi,o2",
        "SEGURO_COCHE": "seguro,mapfre,linea directa,mutua,allianz,axa,zurich,reale,catalana occidente,verti",
        "ROPA": "zara,primark,bershka,pull and bear,stradivarius,mango,decathlon,zalando,shein,nike,adidas,hm",
        "ROPA_DEPORTIVA": "decathlon,nike,adidas,jd sports,sprinter,intersport",
        "PSICOLOGA": "psicologa,psicologo,psicologia,terapia,psicoterapia",
        "RESTAURANTES": "restaurante,bar,cafeteria,cafe,mcdonald,burger,kfc,telepizza,dominos,glovo,just eat,uber eats,vicio",
        "BICICLETA": "bicicleta,bici,bikes,ciclismo,decathlon bici",
        "IMPUESTO_CIRCULACION": "impuesto,circulacion,ayuntamiento,dgt,tasa",
    }
    n = 0
    for code, kw in SEED.items():
        cur = conn.execute(
            "UPDATE tags SET keywords = ? WHERE code = ? "
            "AND (keywords IS NULL OR keywords = '')",
            (kw, code),
        )
        n += cur.rowcount
    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)", ("seed_keywords_v1", str(n))
    )


def _revertir_aprobados_sin_subtag_v1(conn: sqlite3.Connection) -> None:
    """One-time: revierte a 'sugerido' los movimientos que quedaron 'aprobado'
    con un tag que SÍ admite subtags pero sin subtag asignado (aprobaciones
    incompletas anteriores a la regla). Así vuelven a aparecer como pendientes
    hasta que se les asigne el subtag.
    """
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("revertir_aprob_sin_subtag_v1",)
    ).fetchone()
    if already:
        return
    cur = conn.execute(
        "UPDATE transactions SET tag_status = 'sugerido' "
        "WHERE tag_status = 'aprobado' AND subtag_id IS NULL "
        "AND tag_id IN (SELECT parent_id FROM tags WHERE parent_id IS NOT NULL)"
    )
    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("revertir_aprob_sin_subtag_v1", str(cur.rowcount)),
    )


def _marcar_transferencias_v1(conn: sqlite3.Connection) -> None:
    """One-time: marca como tag de tránsito (es_transferencia=1) los que sean
    transferencias internas entre cuentas propias ('Entre cuentas', 'Traspaso',
    'Transferencia entre cuentas'). Se netean aparte del presupuesto real."""
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("marcar_transferencias_v1",)
    ).fetchone()
    if already:
        return
    cur = conn.execute(
        "UPDATE tags SET es_transferencia = 1 WHERE "
        "LOWER(display_name) LIKE '%entre cuentas%' "
        "OR LOWER(display_name) LIKE '%transferencia entre%' "
        "OR LOWER(display_name) LIKE '%traspaso entre%' "
        "OR code LIKE '%ENTRE_CUENTAS%'"
    )
    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("marcar_transferencias_v1", str(cur.rowcount)),
    )


def _limpiar_none_deudas_v1(conn: sqlite3.Connection) -> None:
    """One-time: normaliza a NULL los valores basura 'None' (string literal) que
    quedaron en icono/descripcion de deudas creadas antes de la limpieza, para
    que las tarjetas no muestren el texto 'None'."""
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("limpiar_none_deudas_v1",)
    ).fetchone()
    if already:
        return
    cur = conn.execute(
        "UPDATE deudas SET "
        "icono = CASE WHEN icono = 'None' THEN NULL ELSE icono END, "
        "descripcion = CASE WHEN descripcion = 'None' THEN NULL ELSE descripcion END "
        "WHERE icono = 'None' OR descripcion = 'None'"
    )
    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("limpiar_none_deudas_v1", str(cur.rowcount)),
    )


def init_db() -> None:
    """Crea las tablas si no existen, aplica migraciones y siembra datos.

    En PostgreSQL (fresco) basta con el esquema completo (SCHEMA + columnas de
    MIGRATIONS con ADD COLUMN IF NOT EXISTS) + los seeds base. Las migraciones de
    DATOS one-off (`_*_v1`) son correcciones históricas de la BD SQLite local y
    NO se ejecutan en Postgres.
    """
    if IS_PG:
        with connect() as conn:
            conn.executescript(_to_pg(SCHEMA))
            for stmt in MIGRATIONS:
                s = _to_pg(stmt)
                # ADD COLUMN idempotente en Postgres (evita abortar la transacción).
                s = s.replace("ADD COLUMN ", "ADD COLUMN IF NOT EXISTS ", 1)
                conn.execute(s)
            from src.seed import seed_owners, seed_bancos, seed_tags
            seed_owners(conn)
            seed_bancos(conn)
            seed_tags(conn)
            conn.commit()
        return

    with connect() as conn:
        conn.executescript(SCHEMA)
        # Migraciones suaves: ignorar errores si la columna ya existe.
        for stmt in MIGRATIONS:
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError:
                pass
        from src.seed import seed_owners, seed_bancos, seed_tags
        seed_owners(conn)
        seed_bancos(conn)
        seed_tags(conn)
        _swap_fechas_v1(conn)
        _rehash_dedup_con_saldo_v1(conn)
        _rehash_dedup_ocurrencias_v1(conn)
        _rehash_dedup_saldo_v2(conn)
        _limpiar_budgets_de_padres_v1(conn)
        _seed_keywords_v1(conn)
        _marcar_transferencias_v1(conn)
        _revertir_aprobados_sin_subtag_v1(conn)
        _limpiar_none_deudas_v1(conn)
        _aplicar_sugerencias_v1(conn)
        _reasignar_ropa_v1(conn)
        _reasignar_tag_si_sugerido(conn, "reasignar_super_v1", "SUPERMERCADO")
        _reasignar_tag_si_sugerido(conn, "reasignar_gasolina_v1", "GASOLINA")
        _reasignar_tag_si_sugerido(conn, "reasignar_psicologa_v1", "PSICOLOGA")
        _reasignar_tag_si_sugerido(conn, "reasignar_gimnasio_v1", "GIMNASIO")
        _aprender_de_aprobados_v1(conn)
        _marcar_ingresos_v1(conn)
        _construir_jerarquia_subtags_v1(conn)
        _ocultar_tags_fuera_de_lista_v1(conn)
        _reset_total_y_ingreso_v1(conn)
        _borrar_tags_ocultos_y_setear_gasto_v1(conn)
        conn.commit()


def _borrar_tags_ocultos_y_setear_gasto_v1(conn: sqlite3.Connection) -> None:
    """One-time:
    1. DELETE definitivo de los tags ocultos sin uso (Comidas, Otros,
       Suministros, Trabajo). No deberían tener movimientos asignados
       (el reset total los limpió). Si alguno todavía tiene transacciones,
       se aborta la eliminación de ese tag concreto para no causar
       inconsistencias.
    2. Marcar es_gasto=1 en todos los tags que no son Ingreso (parents + subtags).
    3. Marcar es_ingreso=1 en los subtags de Ingreso.
    """
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("borrar_y_setear_gasto_v1",)
    ).fetchone()
    if already:
        return

    # 1) Borrar tags ocultos sin movimientos
    OCULTOS = ("COMIDAS", "OTROS", "SUMINISTROS", "TRABAJO")
    borrados = 0
    for code in OCULTOS:
        tag = conn.execute("SELECT id FROM tags WHERE code = ?", (code,)).fetchone()
        if not tag:
            continue
        n_tx = conn.execute(
            "SELECT COUNT(*) FROM transactions "
            "WHERE tag_id = ? OR subtag_id = ?",
            (tag["id"], tag["id"]),
        ).fetchone()[0]
        if n_tx == 0:
            # También borramos cualquier subtag que dependiera de él
            conn.execute("DELETE FROM tags WHERE parent_id = ?", (tag["id"],))
            conn.execute("DELETE FROM tags WHERE id = ?", (tag["id"],))
            borrados += 1

    # 2) es_gasto = 1 para todo lo que NO sea Ingreso ni descendiente de Ingreso
    ingreso = conn.execute("SELECT id FROM tags WHERE code = 'INGRESOS'").fetchone()
    ingreso_id = ingreso["id"] if ingreso else -1
    conn.execute(
        """
        UPDATE tags SET es_gasto = 1
        WHERE id != ?
          AND COALESCE(parent_id, -1) != ?
        """,
        (ingreso_id, ingreso_id),
    )

    # 3) es_ingreso = 1 para subtags de Ingreso
    conn.execute(
        "UPDATE tags SET es_ingreso = 1 WHERE parent_id = ?",
        (ingreso_id,),
    )

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("borrar_y_setear_gasto_v1", str(borrados)),
    )


def _reset_total_y_ingreso_v1(conn: sqlite3.Connection) -> None:
    """One-time:
    1. Limpia tag_id, subtag_id, tag_status de TODAS las transacciones
       (estado 'pendiente de asignar', a clasificar manualmente más tarde).
    2. Vuelve a hacer visible el tag INGRESOS y lo renombra a 'Ingreso'.
    3. Crea los subtags de Ingreso (Nómina Alba/Franco, Bonus Alba, Extra Alba).
    """
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("reset_total_y_ingreso_v1",)
    ).fetchone()
    if already:
        return

    # 1) Reset total — todos los movimientos quedan sin tag
    conn.execute(
        "UPDATE transactions SET tag_id = NULL, subtag_id = NULL, tag_status = NULL"
    )

    # 2) Activar y renombrar el tag INGRESOS
    ingreso = conn.execute("SELECT id, color FROM tags WHERE code = 'INGRESOS'").fetchone()
    if ingreso:
        conn.execute(
            "UPDATE tags SET is_visible = 1, display_name = 'Ingreso' WHERE id = ?",
            (ingreso["id"],),
        )

    # 3) Crear subtags de Ingreso
    if ingreso:
        for sub_code, sub_name in [
            ("NOMINA_ALBA",   "Nómina Alba"),
            ("BONUS_ALBA",    "Bonus Alba"),
            ("EXTRA_ALBA",    "Extra Alba"),
            ("NOMINA_FRANCO", "Nómina Franco"),
        ]:
            conn.execute(
                "INSERT OR IGNORE INTO tags "
                "(code, display_name, color, parent_id, is_default, is_visible) "
                "VALUES (?, ?, ?, ?, 1, 1)",
                (sub_code, sub_name, ingreso["color"], ingreso["id"]),
            )

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("reset_total_y_ingreso_v1", "1"),
    )


def _ocultar_tags_fuera_de_lista_v1(conn: sqlite3.Connection) -> None:
    """One-time: oculta del picker los tags que el usuario no quiere ver
    como categorías generales (mantienen su existencia en la BD, así no se
    rompen las transacciones que ya los tienen asignados — simplemente no
    aparecen en dropdowns ni en el tag picker)."""
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("ocultar_tags_v1",)
    ).fetchone()
    if already:
        return
    OCULTOS = ("COMIDAS", "INGRESOS", "OTROS", "SUMINISTROS", "TRABAJO")
    placeholders = ",".join("?" * len(OCULTOS))
    conn.execute(
        f"UPDATE tags SET is_visible = 0 WHERE code IN ({placeholders})",
        OCULTOS,
    )
    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("ocultar_tags_v1", "5"),
    )


def _construir_jerarquia_subtags_v1(conn: sqlite3.Connection) -> None:
    """One-time: crea los subtags, mueve tags existentes a subtags y
    migra las transacciones para que reflejen la nueva jerarquía."""
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("subtags_v1",)
    ).fetchone()
    if already:
        return

    from src.seed import seed_parents_nuevos, seed_subtags, convertir_a_subtags

    # 1) Asegurarnos de que los parents nuevos (Deporte, Oficina Alba/Franco) existen
    seed_parents_nuevos(conn)
    # 2) Convertir tags existentes (Supermercado, Gasolina, Gimnasio, Psicóloga) en subtags
    convertir_a_subtags(conn)
    # 3) Crear todos los subtags nuevos
    seed_subtags(conn)
    # 4) Migrar transacciones: los movimientos cuyo tag_id apuntaba a un tag
    #    que ahora tiene parent → tag_id pasa a ser el parent, subtag_id es el original.
    conn.execute("""
        UPDATE transactions
        SET subtag_id = tag_id,
            tag_id = (SELECT parent_id FROM tags WHERE id = transactions.tag_id)
        WHERE tag_id IN (
            SELECT id FROM tags WHERE parent_id IS NOT NULL
        )
    """)

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("subtags_v1", "1"),
    )


def _marcar_ingresos_v1(conn: sqlite3.Connection) -> None:
    """One-time: marca el tag INGRESOS como es_ingreso=1.

    El usuario puede luego cambiar la clasificación de cualquier tag desde
    la propia vista Forecast.
    """
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("marcar_ingresos_v1",)
    ).fetchone()
    if already:
        return
    conn.execute("UPDATE tags SET es_ingreso = 1 WHERE code = 'INGRESOS'")
    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("marcar_ingresos_v1", "1"),
    )


def _aprender_de_aprobados_v1(conn: sqlite3.Connection) -> None:
    """One-time: arranca el aprendizaje desde las transacciones que el usuario
    ha aprobado manualmente. Aplica los patrones aprendidos a las que aún están
    'sugeridas' o sin tag.
    """
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("aprender_v1",)
    ).fetchone()
    if already:
        return
    from src.learner import aprender_y_aplicar
    res = aprender_y_aplicar(conn)
    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("aprender_v1", str(res.get("aplicadas", 0))),
    )


def _reasignar_tag_si_sugerido(
    conn: sqlite3.Connection,
    migracion_key: str,
    tag_code_destino: str,
) -> None:
    """Helper genérico: re-evalúa transacciones aún 'sugeridas' y las mueve
    al tag indicado si las reglas actuales lo proponen. No toca aprobaciones
    del usuario.
    """
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", (migracion_key,)
    ).fetchone()
    if already:
        return

    destino = conn.execute(
        "SELECT id FROM tags WHERE code = ?", (tag_code_destino,)
    ).fetchone()
    if not destino:
        return

    from src.tag_suggester import sugerir_tag_code

    rows = conn.execute(
        "SELECT id, concepto, observaciones, importe, tipo, tag_id "
        "FROM transactions WHERE tag_status = 'sugerido'"
    ).fetchall()

    n_movidas = 0
    for r in rows:
        code = sugerir_tag_code(r["concepto"], r["observaciones"], r["importe"], r["tipo"])
        if code == tag_code_destino and r["tag_id"] != destino["id"]:
            conn.execute(
                "UPDATE transactions SET tag_id = ? WHERE id = ?",
                (destino["id"], r["id"]),
            )
            n_movidas += 1

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        (migracion_key, str(n_movidas)),
    )


def _reasignar_ropa_v1(conn: sqlite3.Connection) -> None:
    """Reasigna transacciones aún 'sugeridas' al tag ROPA si encajan con las
    reglas nuevas (Zara/Primark/Klarna/Zalando/Nike/etc.). No toca tags
    aprobados manualmente por el usuario.
    """
    already = conn.execute(
        "SELECT 1 FROM db_meta WHERE key = ?", ("reasignar_ropa_v1",)
    ).fetchone()
    if already:
        return

    ropa = conn.execute("SELECT id FROM tags WHERE code = 'ROPA'").fetchone()
    if not ropa:
        return

    from src.tag_suggester import sugerir_tag_code

    rows = conn.execute(
        "SELECT id, concepto, observaciones, importe, tipo, tag_id "
        "FROM transactions WHERE tag_status = 'sugerido'"
    ).fetchall()

    n_movidas = 0
    for r in rows:
        code = sugerir_tag_code(r["concepto"], r["observaciones"], r["importe"], r["tipo"])
        if code == "ROPA" and r["tag_id"] != ropa["id"]:
            conn.execute(
                "UPDATE transactions SET tag_id = ? WHERE id = ?",
                (ropa["id"], r["id"]),
            )
            n_movidas += 1

    conn.execute(
        "INSERT INTO db_meta (key, value) VALUES (?, ?)",
        ("reasignar_ropa_v1", str(n_movidas)),
    )


def _aplicar_sugerencias_v1(conn: sqlite3.Connection) -> None:
    """One-time: aplica sugerencias automáticas a movimientos existentes sin tag.

    Se ejecuta una sola vez por BD (gated por db_meta). Para imports nuevos,
    insertar_movimientos() también llama al sugeridor.
    """
    from src.tag_suggester import aplicar_sugerencias

    # v1: primera pasada. v2: tras mejorar reglas, re-aplicamos a los que
    # quedaron sin tag. Cada versión solo afecta filas tag_id IS NULL, así
    # que nunca pisa sugerencias o decisiones del usuario.
    for key in ("suggestions_v1", "suggestions_v2"):
        already = conn.execute(
            "SELECT 1 FROM db_meta WHERE key = ?", (key,)
        ).fetchone()
        if already:
            continue
        aplicar_sugerencias(conn, cuenta_id=None, solo_sin_tag=True)
        conn.execute(
            "INSERT INTO db_meta (key, value) VALUES (?, ?)",
            (key, "1"),
        )
