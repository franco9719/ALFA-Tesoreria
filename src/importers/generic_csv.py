"""CSV genérico: detecta columnas fecha/concepto/importe heurísticamente."""
from __future__ import annotations

import csv
from datetime import datetime, date
from pathlib import Path

from src.movimientos import CanonicalTx
from .base import BankAdapter


def _parse_date(s: str) -> date | None:
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _parse_float(s: str) -> float | None:
    s = (s or "").strip()
    if not s:
        return None
    # Soporta "1.234,56" y "1234.56"
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _sniff_csv(file_path: Path):
    with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
        sample = f.read(4096)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
            dialect.delimiter = ","
    return dialect


class GenericCSVAdapter(BankAdapter):
    BANK_CODE = "OTRO"
    DISPLAY_NAME = "CSV genérico"

    @classmethod
    def detect(cls, file_path: Path) -> bool:
        return file_path.suffix.lower() == ".csv"

    @classmethod
    def parse(cls, file_path: Path) -> list[CanonicalTx]:
        dialect = _sniff_csv(file_path)
        with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f, dialect=dialect)
            rows = list(reader)
        if not rows:
            return []

        # Detección de header
        header = [h.strip().lower() for h in rows[0]]
        body = rows[1:]

        # Mapear columnas: fecha / concepto / importe / saldo / observaciones
        def find_col(*keywords) -> int | None:
            for i, h in enumerate(header):
                if any(k in h for k in keywords):
                    return i
            return None

        i_fecha = find_col("fecha", "date")
        i_concepto = find_col("concepto", "descrip", "movim", "detalle")
        i_importe = find_col("importe", "amount", "cantidad")
        i_saldo = find_col("saldo", "balance")
        i_obs = find_col("observ", "notas", "más datos", "mas datos")

        if i_fecha is None or i_concepto is None or i_importe is None:
            # Asumimos posiciones por defecto: 0=fecha, 1=concepto, 2=importe
            i_fecha = 0
            i_concepto = 1
            i_importe = 2

        results: list[CanonicalTx] = []
        for row in body:
            if not row or len(row) <= max(i_fecha, i_concepto, i_importe):
                continue
            f = _parse_date(row[i_fecha])
            imp = _parse_float(row[i_importe])
            if f is None or imp is None:
                continue
            results.append(CanonicalTx(
                fecha_operacion=f,
                fecha_valor=None,
                concepto=row[i_concepto].strip() or "(sin concepto)",
                observaciones=row[i_obs].strip() if i_obs is not None and i_obs < len(row) else None,
                importe=imp,
                saldo_post=_parse_float(row[i_saldo]) if i_saldo is not None and i_saldo < len(row) else None,
                tipo="INGRESO" if imp > 0 else "DEBITO",
            ))
        return results
