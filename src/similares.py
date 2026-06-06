"""Utilidades de similitud de texto (fuzzy matching) — sin dependencias.

Usa `difflib` de la librería estándar de Python (algoritmo tipo Ratcliff/
Obershelp, equivalente práctico a una distancia de edición normalizada) para:

  1. Autotag por similitud: al taggear un movimiento manualmente, propagar el
     mismo tag/subtag a movimientos con descripción >= 90% parecida.
  2. Matcher tolerante de retos: emparejar "Tulum" con "tuulum", "tulumm", etc.

No añade ninguna librería externa: 100% portable, el run.bat sigue funcionando
sin instalar nada nuevo.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

__all__ = [
    "normalizar",
    "ratio",
    "es_similar",
    "concepto_contiene_clave",
]


def _quitar_acentos(s: str) -> str:
    nfkd = unicodedata.normalize("NFKD", s)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def normalizar(texto: str | None) -> str:
    """Normaliza para comparar: minúsculas, sin acentos, sin signos, espacios
    colapsados. 'Tuúlum, S.L.' -> 'tuulum s l'."""
    if not texto:
        return ""
    s = _quitar_acentos(texto.lower())
    # Sustituye cualquier cosa que no sea letra/número por espacio
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def ratio(a: str | None, b: str | None) -> float:
    """Similitud 0.0–1.0 entre dos textos ya pensados para comparar.
    Normaliza ambos antes de medir."""
    na, nb = normalizar(a), normalizar(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def es_similar(a: str | None, b: str | None, umbral: float = 0.90) -> bool:
    """True si dos textos se parecen al menos `umbral` (por defecto 90%)."""
    return ratio(a, b) >= umbral


def concepto_contiene_clave(
    concepto: str | None,
    clave: str | None,
    umbral: float = 0.82,
) -> bool:
    """¿El concepto de un movimiento contiene una palabra clave (tolerante a
    erratas)?

    Estrategia:
      - Coincidencia exacta de subcadena (rápida): "viaje a tulum" contiene "tulum".
      - Si no, compara la clave contra cada palabra del concepto Y contra
        ventanas de palabras consecutivas (para claves de varias palabras),
        aceptando si alguna similitud >= umbral.

    Así 'tuulum', 'tuluum', 'tulumm', 'Tulum!' emparejan con la clave 'tulum'.
    El umbral por defecto (0.82) tolera 1–2 erratas en palabras cortas sin
    casar palabras realmente distintas.
    """
    c = normalizar(concepto)
    k = normalizar(clave)
    if not c or not k:
        return False

    # 1) Subcadena exacta tras normalizar.
    if k in c:
        return True

    palabras = c.split()
    n_k = len(k.split())

    # 2) Comparación palabra-a-palabra y por ventanas del tamaño de la clave.
    #    Ventana de 1..n_k+1 palabras para absorber espacios/erratas de unión.
    max_win = max(1, n_k)
    for win in range(1, max_win + 2):
        for i in range(0, len(palabras) - win + 1):
            trozo = " ".join(palabras[i : i + win])
            if SequenceMatcher(None, trozo, k).ratio() >= umbral:
                return True
    return False
