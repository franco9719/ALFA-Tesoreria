"""Adapter para extractos XLSX tipo BBVA y CaixaBank/ImaginBank.

Ambos bancos exportan un .xlsx con la misma estructura (la hoja se llama
"Informe BBVA" incluso en ImaginBank), pero con las cabeceras en español o en
catalán:

  BBVA (es):   _ | F.Valor  | Fecha | Concepto | Movimiento | Importe | Divisa | Disponible | Divisa | Observaciones
  Imagin (ca): _ | D. valor | Data  | Concepte | Moviment   | Import  | Divisa | Disponible | Divisa | Observacions

Este adapter reconoce las dos variantes de cabecera.

Convención de fechas: el saldo "Disponible" sigue el orden de la fecha valor,
así que usamos F.Valor / D.valor como fecha_operacion y la otra como
fecha_valor (informativa) — igual que el resto de adapters del banco.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from src.movimientos import CanonicalTx
from .base import BankAdapter


def _norm(c) -> str:
    """Normaliza una cabecera: minúsculas y solo alfanumérico.
    'D. valor' -> 'dvalor', 'F.Valor' -> 'fvalor', 'Concepte' -> 'concepte'."""
    return re.sub(r"[^a-z0-9]", "", str(c).lower()) if c is not None else ""


# Alias de columnas (es / ca) -> normalizados.
_ALIASES = {
    "valor":      ("fvalor", "dvalor", "fechavalor", "datavalor"),
    "fecha":      ("fecha", "data"),
    "concepto":   ("concepto", "concepte"),
    "movimiento": ("movimiento", "moviment"),
    "importe":    ("importe", "import"),
    "saldo":      ("disponible", "saldo"),
    "obs":        ("observaciones", "observacions"),
}


def _to_date(v) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _to_float(v) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if "," in s:
        # Formato español: punto = miles, coma = decimal.
        s = s.replace(".", "").replace(",", ".")
    # Si no hay coma, el punto ya es el separador decimal (formato Imagin xlsx).
    try:
        return float(s)
    except ValueError:
        return None


def _classify(concepto: str, movimiento: str, importe: float) -> str:
    text = f"{concepto} {movimiento}".lower()
    if "transfer" in text or "traspas" in text or "traspàs" in text or "bizum" in text:
        return "TRANSFERENCIA"
    if importe > 0:
        return "INGRESO" if ("nomin" in text or "nòmin" in text or "abon" in text) else "TRANSFERENCIA"
    if "prestamo" in text or "préstamo" in text or "hipoteca" in text:
        return "PRESTAMO"
    return "DEBITO"


def _localizar_cabecera(ws):
    """Devuelve (idx_fila_cabecera, {clave: idx_col}) o (None, None)."""
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i > 15:
            break
        norm = [_norm(c) for c in row]
        cols: dict[str, int] = {}
        for clave, alias in _ALIASES.items():
            for j, h in enumerate(norm):
                if h in alias:
                    cols[clave] = j
                    break
        # Cabecera válida: hay fecha (o valor), concepto e importe.
        if ("fecha" in cols or "valor" in cols) and "concepto" in cols and "importe" in cols:
            return i, cols
    return None, None


class BBVAAdapter(BankAdapter):
    BANK_CODE = "BBVA"
    DISPLAY_NAME = "BBVA / CaixaBank-ImaginBank (.xlsx)"

    @classmethod
    def detect(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() != ".xlsx":
            return False
        try:
            wb = load_workbook(file_path, read_only=True, data_only=True)
        except Exception:
            return False
        try:
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                idx, _ = _localizar_cabecera(ws)
                if idx is not None:
                    return True
            return False
        finally:
            wb.close()

    @classmethod
    def parse(cls, file_path: Path) -> list[CanonicalTx]:
        wb = load_workbook(file_path, read_only=True, data_only=True)
        try:
            # Elegir la hoja cuya cabecera reconocemos.
            ws = None
            cols = None
            header_row_idx = None
            for sheet_name in wb.sheetnames:
                cand = wb[sheet_name]
                idx, c = _localizar_cabecera(cand)
                if idx is not None:
                    ws, cols, header_row_idx = cand, c, idx
                    break
            if ws is None:
                return []

            i_val = cols.get("valor")
            i_fecha = cols.get("fecha")
            i_concepto = cols.get("concepto")
            i_movim = cols.get("movimiento")
            i_importe = cols["importe"]
            i_saldo = cols.get("saldo")
            i_obs = cols.get("obs")

            results: list[CanonicalTx] = []
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i <= header_row_idx:
                    continue
                if all(c is None for c in row):
                    continue
                importe = _to_float(row[i_importe])
                if importe is None:
                    continue

                fecha = _to_date(row[i_fecha]) if i_fecha is not None else None
                fvalor = _to_date(row[i_val]) if i_val is not None else None
                # F.Valor/D.valor controla el orden del saldo → fecha_operacion.
                fecha_operacion = fvalor or fecha
                if fecha_operacion is None:
                    continue

                concepto = (str(row[i_concepto]) if i_concepto is not None and row[i_concepto] is not None else "").strip()
                movimiento = (str(row[i_movim]) if i_movim is not None and row[i_movim] is not None else "").strip()
                obs = (str(row[i_obs]) if i_obs is not None and row[i_obs] is not None else "").strip() or None
                concepto_full = (
                    f"{concepto} · {movimiento}" if (concepto and movimiento)
                    else (concepto or movimiento or "(sin concepto)")
                )
                results.append(CanonicalTx(
                    fecha_operacion=fecha_operacion,
                    fecha_valor=fecha,
                    concepto=concepto_full,
                    observaciones=obs,
                    importe=importe,
                    saldo_post=_to_float(row[i_saldo]) if i_saldo is not None else None,
                    tipo=_classify(concepto, movimiento, importe),
                ))
            return results
        finally:
            wb.close()
