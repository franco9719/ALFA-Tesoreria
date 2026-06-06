"""Adapter para extractos bancarios en PDF.

Pensado para extractos tipo CaixaBank / ImaginBank (tabla
"Data | Concepte | Import | Saldo", en catalán o castellano), pero escrito de
forma tolerante para absorber pequeñas variaciones de cabecera y de formato de
número.

Estrategia:
  1. Extracción por TABLAS con pdfplumber (la vía fiable para este layout).
     Cada celda puede tener varias líneas:
       - Data:     "28/05/2026\\nF.Valor: 28/05/2026"
       - Concepte: "Traspàs des de compte\\nFranco aldair argomedo zavaleta"
       - Import:   "1.511,55 €"   (signo incluido, formato español)
       - Saldo:    "2.269,09 EUR"
  2. Si una página no devuelve tablas, FALLBACK por texto con expresiones
     regulares (empareja la línea principal con la línea "F.Valor:" siguiente).

Convención de fechas IGUAL que el adapter .xls de CaixaBank: el saldo del
extracto sigue el orden de F.Valor, así que usamos F.Valor como
`fecha_operacion` y la fecha de "Data" como `fecha_valor`.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

from src.movimientos import CanonicalTx
from .base import BankAdapter

# Línea principal de un movimiento en modo texto (fallback):
#   28/05/2026 Traspàs des de compte 1.511,55 € 2.269,09 EUR
_RE_LINEA = re.compile(
    r"^(\d{2}/\d{2}/\d{4})\s+(.*?)\s+(-?\d[\d.]*,\d{2})\s*€\s+(-?\d[\d.]*,\d{2})\s*EUR\s*$"
)
_RE_FVALOR = re.compile(r"F\.?\s*Valor:?\s*(\d{2}/\d{2}/\d{4})\s*(.*)$", re.IGNORECASE)
_RE_FECHA = re.compile(r"(\d{2}/\d{2}/\d{4})")


def _parse_fecha(s: str | None) -> date | None:
    if not s:
        return None
    m = _RE_FECHA.search(s)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%d/%m/%Y").date()
    except ValueError:
        return None


def _parse_num(s: str | None) -> float | None:
    """'1.511,55 €' / '-10,00 €' / '2.269,09 EUR' → float (formato español)."""
    if not s:
        return None
    t = s.replace("EUR", "").replace("€", "")
    t = t.replace("\xa0", " ").replace("−", "-").strip()  # incluye signo menos unicode
    t = t.replace(" ", "")
    if not t:
        return None
    # Quitar separador de miles (.) y pasar decimal (,) a punto.
    t = t.replace(".", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _classify(concepto: str, obs: str, importe: float) -> str:
    text = f"{concepto} {obs}".lower()
    if "transfer" in text or "traspas" in text or "traspàs" in text or "bizum" in text:
        return "TRANSFERENCIA"
    if importe > 0:
        return "INGRESO" if ("nomina" in text or "nòmina" in text or "abono" in text) else "TRANSFERENCIA"
    return "DEBITO"


def _es_cabecera(celdas: list[str]) -> dict | None:
    """Si la fila es la cabecera de la tabla de movimientos, devuelve el mapa
    {clave: índice_columna}; si no, None."""
    norm = [(c or "").lower().strip() for c in celdas]
    idx = {"fecha": None, "concepto": None, "importe": None, "saldo": None}
    for i, h in enumerate(norm):
        if idx["fecha"] is None and ("data" == h or "fecha" in h):
            idx["fecha"] = i
        elif idx["concepto"] is None and ("concep" in h or "movimiento" in h or "detall" in h):
            idx["concepto"] = i
        elif idx["importe"] is None and ("import" in h):
            idx["importe"] = i
        elif idx["saldo"] is None and ("saldo" in h or "sald" in h):
            idx["saldo"] = i
    if idx["fecha"] is not None and idx["concepto"] is not None and idx["importe"] is not None:
        return idx
    return None


def _fila_a_tx(celdas: list[str], idx: dict) -> CanonicalTx | None:
    def cel(key: str) -> str:
        i = idx.get(key)
        if i is None or i >= len(celdas):
            return ""
        return celdas[i] or ""

    fecha_cell = cel("fecha")
    data_date = _parse_fecha(fecha_cell.split("\n")[0] if fecha_cell else None)
    m_fv = _RE_FVALOR.search(fecha_cell)
    fvalor_date = _parse_fecha(m_fv.group(1)) if m_fv else None
    if data_date is None and fvalor_date is None:
        return None

    importe = _parse_num(cel("importe"))
    if importe is None:
        return None

    concepto_cell = cel("concepto")
    lineas = [l.strip() for l in concepto_cell.split("\n") if l.strip()]
    concepto = lineas[0] if lineas else "(sin concepto)"
    observaciones = " ".join(lineas[1:]) if len(lineas) > 1 else None

    saldo = _parse_num(cel("saldo"))

    # Mismo criterio que el .xls de CaixaBank: F.Valor manda el orden del saldo.
    fecha_operacion = fvalor_date or data_date
    fecha_valor = data_date

    return CanonicalTx(
        fecha_operacion=fecha_operacion,
        fecha_valor=fecha_valor,
        concepto=concepto,
        observaciones=observaciones,
        importe=importe,
        saldo_post=saldo,
        tipo=_classify(concepto, observaciones or "", importe),
    )


class PDFExtractoAdapter(BankAdapter):
    BANK_CODE = "PDF"
    DISPLAY_NAME = "Extracto PDF (CaixaBank / ImaginBank y compatibles)"

    @classmethod
    def detect(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() != ".pdf":
            return False
        try:
            import pdfplumber  # import perezoso
        except ImportError:
            return False
        try:
            with pdfplumber.open(str(file_path)) as pdf:
                if not pdf.pages:
                    return False
                pg = pdf.pages[0]
                # ¿Hay una tabla con cabecera reconocible?
                for tabla in pg.extract_tables() or []:
                    if tabla and _es_cabecera(tabla[0]):
                        return True
                # Fallback: el texto contiene la cabecera y filas con fecha+€.
                txt = (pg.extract_text() or "").lower()
                tiene_cols = ("import" in txt and "saldo" in txt
                              and ("data" in txt or "fecha" in txt))
                tiene_filas = bool(_RE_LINEA.search((pg.extract_text() or "")))
                return tiene_cols or tiene_filas
        except Exception:
            return False

    @classmethod
    def parse(cls, file_path: Path) -> list[CanonicalTx]:
        import pdfplumber

        results: list[CanonicalTx] = []
        with pdfplumber.open(str(file_path)) as pdf:
            for pg in pdf.pages:
                tablas = pg.extract_tables() or []
                paginada = False
                for tabla in tablas:
                    if not tabla:
                        continue
                    # Buscar la fila de cabecera (suele ser la primera).
                    idx = None
                    start = 0
                    for i, fila in enumerate(tabla[:3]):
                        mapa = _es_cabecera(fila)
                        if mapa:
                            idx = mapa
                            start = i + 1
                            break
                    if idx is None:
                        continue
                    paginada = True
                    for fila in tabla[start:]:
                        tx = _fila_a_tx(fila, idx)
                        if tx is not None:
                            results.append(tx)
                # Si la página no dio tablas útiles, intentar por texto.
                if not paginada:
                    results.extend(cls._parse_texto(pg.extract_text() or ""))
        return results

    @staticmethod
    def _parse_texto(texto: str) -> list[CanonicalTx]:
        out: list[CanonicalTx] = []
        lineas = texto.splitlines()
        i = 0
        while i < len(lineas):
            m = _RE_LINEA.match(lineas[i].strip())
            if not m:
                i += 1
                continue
            data_date = _parse_fecha(m.group(1))
            concepto = m.group(2).strip()
            importe = _parse_num(m.group(3))
            saldo = _parse_num(m.group(4))
            fvalor_date = None
            observaciones = None
            # La línea siguiente suele ser "F.Valor: dd/mm/yyyy <titular>"
            if i + 1 < len(lineas):
                mfv = _RE_FVALOR.search(lineas[i + 1].strip())
                if mfv:
                    fvalor_date = _parse_fecha(mfv.group(1))
                    observaciones = (mfv.group(2) or "").strip() or None
                    i += 1
            if importe is None or (data_date is None and fvalor_date is None):
                i += 1
                continue
            out.append(CanonicalTx(
                fecha_operacion=fvalor_date or data_date,
                fecha_valor=data_date,
                concepto=concepto or "(sin concepto)",
                observaciones=observaciones,
                importe=importe,
                saldo_post=saldo,
                tipo=_classify(concepto, observaciones or "", importe),
            ))
            i += 1
        return out
