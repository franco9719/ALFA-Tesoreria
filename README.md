# ALFA-Tesoreria

App web local para control de gastos personales de pareja. Reemplaza dos
hojas de Excel (Real + Estimado) automatizando categorización, presupuestos,
retos de ahorro y gastos programados recurrentes.

**Stack:** Flask + Jinja2 + SQLite + CSS vanilla. Sin frameworks de JS.

---

## Arranque rápido

### Windows
1. Doble-click en `run.bat`
2. Navegador → http://127.0.0.1:5000

### macOS / Linux
1. En Terminal:
   ```bash
   cd ALFA-Tesoreria
   chmod +x run.sh    # solo la primera vez
   ./run.sh
   ```
2. Navegador → http://127.0.0.1:5000

La primera vez tarda 1–2 minutos porque crea el entorno virtual e instala
Flask + openpyxl + xlrd. Las siguientes arranca en ~3 segundos.

---

## Requisitos

- **Python 3.11 o superior**
  - Windows: https://www.python.org/downloads/ (marca "Add Python to PATH")
  - macOS: `brew install python3` o desde python.org
- Navegador moderno (Chrome, Edge, Safari, Firefox)

---

## Estructura

```
ALFA-Tesoreria/
├── app.py                  # entry point Flask
├── run.bat                 # launcher Windows
├── run.sh                  # launcher macOS / Linux
├── requirements.txt        # Flask, openpyxl, xlrd
├── data/
│   └── tesoreria.db        # TU BASE DE DATOS (todo el histórico)
├── src/
│   ├── db.py               # schema + migraciones idempotentes
│   ├── seed.py             # owners, bancos, tags por defecto
│   ├── cuentas.py          # CRUD cuentas
│   ├── movimientos.py      # transacciones, analítica
│   ├── tags.py             # gestión de tags + sub tags
│   ├── tag_suggester.py    # auto-categorización por regex
│   ├── learner.py          # aprende de aprobaciones del usuario
│   ├── forecast.py         # presupuesto dinámico + multiaño
│   ├── retos.py            # objetivos de ahorro + matcher
│   ├── gastos_programados.py  # gastos recurrentes con rangos
│   └── importers/          # BBVA / CaixaBank / Imagin / CSV genérico
├── templates/              # Jinja2 (cuentas, forecast, retos, tags, etc.)
└── static/css/styles.css   # estilos
```

---

## Funcionalidades

- **Cuentas**: gestión de cuentas IBAN / tarjetas / préstamos con saldos en
  tiempo real desde el último movimiento del banco.
- **Importadores**: extractos BBVA (xlsx), CaixaBank/ImaginBank (xls) o CSV
  genérico. Detección automática del formato, deduplicación por hash MD5.
- **Tags + Sub Tags**: jerarquía editable (Hogar > Alquiler, Coche > Gasolina…)
  con colores, flags de Ingreso/Gasto y activación.
- **Auto-categorización**: ~80 reglas regex + aprendizaje a partir de tus
  aprobaciones manuales (propaga decisiones a movimientos similares).
- **Análisis de gastos**: panel dinámico con click-to-filter por tag.
- **Forecast multiaño**: presupuesto vs real con desviaciones coloreadas,
  acordeón parent → subtags, año actual/pasado/futuro resaltados.
- **Retos**: objetivos de ahorro individuales o en pareja con reparto 50/50,
  proporcional o libre. Matcher automático: detecta cuando la compra real
  ocurre y crea compensación virtual en el balance.
- **Gastos programados**: alquileres, suministros, suscripciones con rangos
  de fechas (incluido indefinido), múltiples tramos por concepto.

---

## Backup

El único archivo crítico es `data/tesoreria.db`. Copia ese fichero a un USB
o nube periódicamente para tener histórico de seguridad.

Para inspeccionarlo manualmente puedes usar
[DB Browser for SQLite](https://sqlitebrowser.org/) (gratis, Windows/Mac/Linux).

---

## Troubleshooting

- **"python no se reconoce"** (Windows): no marcaste "Add Python to PATH"
  al instalar. Reinstala o añádelo manualmente.
- **"pip falla"**: ejecuta
  `python -m pip install --upgrade pip` y vuelve a lanzar `run.bat`/`run.sh`.
- **Puerto 5000 ocupado**: cierra la otra app que lo use, o cambia el
  puerto en `app.py` línea final (`port=5000`).
- **El navegador no abre nada**: verifica que la ventana de cmd / terminal
  siga abierta — esa ventana ES el servidor.
