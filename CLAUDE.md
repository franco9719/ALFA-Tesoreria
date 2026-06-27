# CLAUDE.md

Guidance for AI assistants working in this repository. Read this before making changes.

## What this is

**ALFA-Tesorería** is a local-first personal finance web app for a couple (Alba & Franco).
It replaces two Excel sheets (Real + Estimado) by automating transaction import,
categorization, budgeting, savings challenges, debt amortization and recurring expenses.

**Stack:** Flask 3 + Jinja2 + vanilla CSS/JS + htmx. Database is **SQLite locally**
and **PostgreSQL (Supabase) in production** — same code, one thin compatibility layer.
No SQLAlchemy: raw `sqlite3`-style queries everywhere.

The codebase, comments, docstrings, UI strings, table/column names and most variable
names are in **Spanish**. Keep new code consistent with that — match the surrounding
language, naming and comment density. Comments tend to explain *why*, not *what*.

## Running it

```bash
./run.sh          # macOS/Linux: creates .venv, installs deps, runs Flask
run.bat           # Windows equivalent
./setup_mac.sh    # macOS first-time setup (Homebrew/Python guidance)
python app.py     # direct (after venv active); serves on 127.0.0.1:5001 in debug
```

- `run.sh`/`run.bat` serve on **port 5000**; `python app.py` directly uses **5001**
  (macOS reserves 5000 for AirPlay). Don't "fix" this discrepancy — it's intentional.
- First run takes 1–2 min (builds venv + installs deps); later runs ~3s.
- Login is required for everything (see Auth). Create users with `crear_usuarios.py`.

## Tests

```bash
.venv/bin/python -m unittest tests.test_finanzas -v
```

Tests use stdlib `unittest` only (no pytest, no external deps). They spin up an
isolated temp SQLite DB via the **real** `db.init_db()` (schema + seeds + migrations),
insert deterministic data, and assert the critical financial math: Forecast aggregation,
internal-transfer netting/orphan detection, and couple KPIs. When you change financial
calculations or the schema, run these and extend them.

## Architecture

```
app.py              # Flask app factory: config, Jinja filters, blueprint registration,
                    # global login guard, before_request DB bootstrap.
wsgi.py             # Production entry (Gunicorn): runs db.init_db() at import.
config.py           # OS-agnostic paths (everything under BASE_DIR). SECRET_KEY from env.
crear_usuarios.py   # ONLY way to create login users (no public signup). Hashes passwords.
deploy.sh           # Server deploy: backup DB → git pull → pip → init_db → restart gunicorn.
migrar_a_supabase.py# One-shot migration of local SQLite data into Supabase Postgres.

routes/             # Flask Blueprints, one per domain. Thin: HTTP in, delegate to src/.
  core.py           #   home/inicio dashboard, feedback inbox, global admin actions.
  cuentas.py        #   accounts CRUD, transaction views, statement import/export.
  forecast.py       #   budget-vs-real multiyear view + reconciliation modal.
  tags.py           #   tag/subtag admin (hierarchy, colors, income/expense flags).
  retos.py          #   savings challenges.
  deudas.py         #   debt amortization.
  traspasos.py      #   internal-transfer reconciliation API (JSON).

src/                # Domain/business logic (no Flask imports beyond what's needed).
  db.py             #   ★ DB bootstrap, schema, migrations, dual SQLite/Postgres backend.
  seed.py           #   default owners, banks, tags (idempotent INSERT OR IGNORE).
  auth.py           #   Flask-Login: User model, login_manager, /login /logout blueprint.
  cuentas.py        #   account CRUD + balance calculations.
  movimientos.py    #   transaction CRUD, dedup hashing, queries, analytics.
  tags.py           #   tag CRUD + assignment to transactions.
  forecast.py       #   dynamic budget engine (budget vs real per tag/month).
  forecast_drill.py #   cell drill-down + treasury projections per account.
  conciliacion.py   #   internal-transfer netting ("prueba del cero") + orphan matching.
  retos.py          #   savings-challenge logic + tolerant matcher.
  deudas.py         #   debt logic (mirror of retos: amount-exact reconciliation).
  gastos_programados.py # recurring income/expenses with per-year/month amount matrix.
  pocket.py         #   "Margen de Disfrute" — reverse-engineered discretionary budget.
  tesoreria_kpis.py #   dashboard KPIs/series (consolidated balance, couple panel).
  tag_suggester.py  #   layer 0: ~80 regex keyword→tag rules.
  sugeridor.py      #   3-layer suggestion engine (semantic / learned / fuzzy + regex).
  learner.py        #   learns tag patterns from user-approved transactions.
  similares.py      #   difflib fuzzy matching (no deps): autotag + tolerant matchers.
  importers/        #   bank statement adapters (see below).

templates/          # Jinja2 pages + partials/. base.html loads main.js + htmx.
static/css/styles.css  # all styles (vanilla CSS).
static/js/main.js   # shared JS: Alfa.* formatters, fetch helpers, emoji picker, SVG charts.
```

### Request flow & auth
- `app.py` registers all blueprints, then installs a **global `before_request` login
  guard**: every endpoint requires auth except `auth.login` and `static`. Don't add
  per-route `@login_required` — the global guard already covers everything. To make a
  route public, add its endpoint to `_PUBLIC_ENDPOINTS` in `app.py`.
- `_bootstrap` (before_request) calls `db.init_db()` once per process (idempotent).
- Jinja filter `| eur` formats Spanish currency (`1.227.579,84 €`); `finalize` turns
  `None` into `''`.

### Frontend conventions
- Server-rendered Jinja + **htmx** for partial updates (templates under `templates/partials/`
  prefixed with `_` are htmx fragments / includes).
- No JS framework/build step. Shared client logic lives in `static/js/main.js` under the
  global `Alfa.*` namespace (`Alfa.eur`, `Alfa.postJSON`, etc.). Templates inject data and
  call these globals — keep that pattern instead of embedding new logic per template.

## Database — the most important file is `src/db.py`

### Dual backend (SQLite local / PostgreSQL prod)
- If `DATABASE_URL` env var is set → PostgreSQL via `psycopg` (Supabase). Otherwise →
  SQLite at `./data/tesoreria.db`.
- A thin compatibility shim lets **all ~410 queries stay written in sqlite3 style**:
  `?` placeholders, `sqlite3.Row`-like rows (index by name and position), `.lastrowid`.
  In Postgres mode it translates `?`→`%s`, escapes literal `%`, and DDL is converted at
  runtime by `_to_pg()`. **Write new queries in SQLite style with `?` params** — do not
  hand-write Postgres SQL.
- Use `db.connect()` for connections and `db.IntegrityError` for the dialect-agnostic
  integrity exception. Connections are context managers that commit on success / rollback
  on exception.

### Schema & migrations
- `SCHEMA` (one big DDL string) + `MIGRATIONS` (list of `ALTER TABLE` / `CREATE INDEX`).
  New columns are added via `MIGRATIONS` with soft application (errors ignored if the
  column already exists in SQLite; `ADD COLUMN IF NOT EXISTS` in Postgres).
- **Data migrations** are one-off functions named `_*_v1` gated by a row in the `db_meta`
  table (so they run exactly once per DB). They run **only in SQLite** (they're historical
  corrections of the local DB); a fresh Postgres gets schema + seeds only.
- To add a column: append an `ALTER TABLE ... ADD COLUMN` to `MIGRATIONS`. To add a table:
  add `CREATE TABLE IF NOT EXISTS` to `SCHEMA`. To backfill/fix existing data: write a new
  `_name_v1(conn)` gated on `db_meta`, and call it from `init_db()` (SQLite branch only).
  **Migrations must be idempotent and must never delete real data** (deploy relies on this).

### Key tables
`owners`, `bancos`, `cuentas`, `transactions`, `tags` (self-referencing `parent_id` for
tag→subtag hierarchy; `es_ingreso`/`es_gasto`/`es_transferencia`/`is_visible` flags),
`budgets`, `retos`/`reto_aportaciones`, `deudas`/`deuda_pagos`, `gastos_programados`/
`gasto_importes`, `transfer_links`, `asientos_ajuste`/`asiento_ajuste_lineas`, `users`,
`feedback`, `pocket_ocio_tags`, `db_meta`.

### Transactions & dedup
- `transactions.importe`: positive = income, negative = expense.
- Re-importing the same statement must not duplicate rows: each tx has a `hash_dedup`
  (`UNIQUE(cuenta_id, hash_dedup)`). The hash scheme has evolved (saldo-aware,
  occurrence-aware) — see `_hash_tx`/`_dedup_base` in `src/movimientos.py` and the
  `_rehash_*` migrations. Keep import and rehash logic in sync.
- Split transactions: a parent keeps `tiene_hijos=1` and its amounts are **ignored** in
  aggregations (children carry the real amounts). Always filter `COALESCE(tiene_hijos,0)=0`
  in money aggregations to avoid double-counting.

## Categorization pipeline (tags)

Suggestions are written with `tag_status='sugerido'` (pending) and become `'aprobado'`
when the user confirms. The engine (`src/sugeridor.py`) tries, in order:
1. **Semantic** — tag name / `tags.keywords` synonyms appear in the description.
2. **Learned** — matches a description the user already approved (exact or key tokens).
3. **Fuzzy ≥80%** — difflib similarity to an approved transaction.
4. **Fallback** — regex rules in `src/tag_suggester.py`.

`src/learner.py` extracts 1–2 token patterns from approved transactions. Auto-suggestions
only ever touch `tag_id IS NULL` or still-`sugerido` rows — they never overwrite the user's
manual approvals. Preserve that invariant.

## Bank statement importers (`src/importers/`)

Each adapter implements `detect(file_path) → bool` and `parse(file_path) → list[CanonicalTx]`.
`detect_adapter()` picks the first that matches by content.
- `bbva.py` — BBVA & CaixaBank/ImaginBank `.xlsx` (Spanish or Catalan headers).
- `caixa_group.py` — CaixaBank/ImaginBank `.xls`.
- `pdf_extracto.py` — PDF statements (pdfplumber, table-first).
- `generic_csv.py` — heuristic CSV (auto-detects date/concept/amount columns).

Date convention: the bank's running balance follows *value date*, so adapters use
`F.Valor`/`D.valor` as `fecha_operacion` and the other as informational `fecha_valor`.

## Deployment

Production is Gunicorn behind Nginx with a systemd unit `alfa`, using PostgreSQL (Supabase).
`./deploy.sh` (run on the server): backs up the DB → `git pull --ff-only origin main` →
`pip install` → `init_db()` (idempotent migrations) → `systemctl restart alfa`, keeping the
last 30 backups. Secrets come from `.env` (`SECRET_KEY`, `DATABASE_URL`); never commit it
(`.env.example` is the template). The SQLite DB (`data/`, `*.db`), `uploads/`, `backups/`
and `.venv/` are gitignored — `data/tesoreria.db` is the single critical artifact.

## Conventions & guardrails

- **Language:** Spanish for code, comments, UI, identifiers. Stay consistent.
- **DB access:** raw queries via `db.connect()`, `?` placeholders, sqlite3-style rows.
  No ORM. Always exclude technical/adjustment accounts (`notas='__ajustes_tecnicos__'`)
  and split parents from real-money aggregations.
- **Migrations:** additive and idempotent; gate data fixes on `db_meta`; never destroy data.
- **Auth:** no public signup; the global guard protects all routes.
- **No new heavy dependencies** without reason — portability (Apple Silicon/Windows/Linux)
  and the zero-install local run are explicit goals. `requirements.txt` uses `>=` ranges
  on purpose so pip picks native wheels per machine.
- **Money signs:** income positive, expense negative; transfers (`es_transferencia=1`) net
  to zero and are handled separately from the real budget.
- Run the unittest suite after touching schema or financial logic.

## Git workflow

Active development branch for AI work: `claude/claude-md-docs-zpra58`. Develop there, commit
with clear messages, and push with `git push -u origin <branch>`. Do not open a PR unless
explicitly asked. `main` is what `deploy.sh` pulls in production.
