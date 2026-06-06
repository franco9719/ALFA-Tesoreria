"""Importadores de extractos bancarios.

Cada adapter sabe:
- detect(file_path) → True/False  (autodetección por contenido)
- parse(file_path)  → list[CanonicalTx]

dispatcher.detect_adapter() recorre los adapters y elige el primero que matchee.
"""
from __future__ import annotations

from .base import BankAdapter
from .generic_csv import GenericCSVAdapter
from .bbva import BBVAAdapter
from .caixa_group import CaixaGroupAdapter
from .pdf_extracto import PDFExtractoAdapter

ALL_ADAPTERS: list[type[BankAdapter]] = [
    BBVAAdapter,
    CaixaGroupAdapter,
    PDFExtractoAdapter,  # extractos en PDF
    GenericCSVAdapter,   # CSV genérico al final como fallback
]


def detect_adapter(file_path) -> type[BankAdapter] | None:
    for cls in ALL_ADAPTERS:
        try:
            if cls.detect(file_path):
                return cls
        except Exception:
            continue
    return None
