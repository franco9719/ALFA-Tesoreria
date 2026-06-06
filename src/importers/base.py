"""Interfaz común para todos los adapters de banco."""
from __future__ import annotations

from pathlib import Path

from src.movimientos import CanonicalTx


class BankAdapter:
    BANK_CODE: str = "OTRO"
    DISPLAY_NAME: str = "Genérico"

    @classmethod
    def detect(cls, file_path: Path) -> bool:
        raise NotImplementedError

    @classmethod
    def parse(cls, file_path: Path) -> list[CanonicalTx]:
        raise NotImplementedError
