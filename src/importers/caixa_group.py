"""Adapter para extractos del grupo CaixaBank + ImaginBank (formato .xls).

Estructura:
- Hoja "Movimientos_cuenta_NNNNNNN".
- Filas 0-1: IBAN + nota de divisa.
- Fila 2: headers: Fecha | Fecha valor | Movimiento | Más datos | Importe | Saldo
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import xlrd  # type: ignore

from src.movimientos import CanonicalTx
from .base import BankAdapter


def _xls_to_date(value, book) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try:
            tup = xlrd.xldate_as_tuple(value, book.datemode)
            return date(tup[0], tup[1], tup[2])
        except Exception:
            return None
    s = str(value).strip()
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
    s = str(v).strip().replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _classify(mov: str, mas: str, importe: float) -> str:
    text = f"{mov} {mas}".lower()
    if "transfer" in text or "traspaso" in text or "bizum" in text:
        return "TRANSFERENCIA"
    if importe > 0:
        return "INGRESO" if ("nómina" in text or "nomina" in text or "abono" in text) else "TRANSFERENCIA"
    if "préstamo" in text or "prestamo" in text or "crédito" in text or "credito" in text:
        return "PRESTAMO"
    return "DEBITO"


class CaixaGroupAdapter(BankAdapter):
    BANK_CODE = "CAIXABANK"
    DISPLAY_NAME = "CaixaBank / ImaginBank"

    @classmethod
    def detect(cls, file_path: Path) -> bool:
        if file_path.suffix.lower() != ".xls":
            return False
        try:
            book = xlrd.open_workbook(str(file_path))
        except Exception:
            return False
        try:
            for name in book.sheet_names():
                if "movimientos_cuenta" in name.lower():
                    return True
            sheet = book.sheet_by_index(0)
            for i in range(min(10, sheet.nrows)):
                row = [str(sheet.cell_value(i, c)).lower() for c in range(sheet.ncols)]
                joined = " ".join(row)
                if "fecha" in joined and "movimiento" in joined and "importe" in joined and "saldo" in joined:
                    return True
            return False
        finally:
            book.release_resources()

    @classmethod
    def parse(cls, file_path: Path) -> list[CanonicalTx]:
        book = xlrd.open_workbook(str(file_path))
        try:
            sheet = book.sheet_by_index(0)

            header_row = None
            headers: list[str] = []
            for i in range(min(15, sheet.nrows)):
                row = [str(sheet.cell_value(i, c)).lower().strip() for c in range(sheet.ncols)]
                joined = " ".join(row)
                if "fecha" in joined and "movimiento" in joined and "importe" in joined:
                    header_row = i
                    headers = row
                    break
            if header_row is None:
                return []

            def col_idx(*candidates) -> int | None:
                for i, h in enumerate(headers):
                    for cand in candidates:
                        if cand == h or cand in h:
                            return i
                return None

            i_fecha = col_idx("fecha")
            i_fvalor = col_idx("fecha valor")
            i_mov = col_idx("movimiento")
            i_mas = col_idx("más datos", "mas datos")
            i_imp = col_idx("importe")
            i_sal = col_idx("saldo")

            if i_fecha is None or i_imp is None or i_mov is None:
                return []
            # "Fecha" se solapa con "Fecha valor" — si i_fecha == i_fvalor, busca la siguiente
            if i_fvalor == i_fecha:
                i_fvalor = col_idx("valor")

            results: list[CanonicalTx] = []
            for r in range(header_row + 1, sheet.nrows):
                row = [sheet.cell_value(r, c) for c in range(sheet.ncols)]
                if not any(v != "" and v is not None for v in row):
                    continue
                importe = _to_float(row[i_imp])
                if importe is None:
                    continue
                fop = _xls_to_date(row[i_fecha], book)
                if fop is None:
                    continue
                mov = str(row[i_mov]).strip() if row[i_mov] is not None else ""
                mas = str(row[i_mas]).strip() if (i_mas is not None and row[i_mas] is not None) else ""
                # Igual que BBVA: el "Saldo" reportado en el extracto sigue el orden
                # de "Fecha valor", no de "Fecha". Usamos Fecha valor como fecha_operacion.
                fvalor = _xls_to_date(row[i_fvalor], book) if i_fvalor is not None else None
                fop_efectiva = fvalor or fop
                results.append(CanonicalTx(
                    fecha_operacion=fop_efectiva,
                    fecha_valor=fop,
                    concepto=mov or "(sin concepto)",
                    observaciones=mas or None,
                    importe=importe,
                    saldo_post=_to_float(row[i_sal]) if i_sal is not None else None,
                    tipo=_classify(mov, mas, importe),
                ))
            return results
        finally:
            book.release_resources()
