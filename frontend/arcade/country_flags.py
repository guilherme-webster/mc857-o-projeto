"""Bandeira do pais de cada pista, lida de ``assets/flags`` (sem rede).

Os PNGs (320 px de largura) vieram de https://flagcdn.com, que distribui as
bandeiras em dominio publico da Wikimedia Commons; obtidos em 2026-12-04.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PIL import Image

_FLAGS_DIR = Path(__file__).parent / "assets" / "flags"

#: Pais (ISO de duas letras) de cada circuito do catalogo, so para apresentacao.
CIRCUIT_COUNTRIES = {
    f"circuit:{number}": code
    for code, numbers in {
        "ae": (24,),
        "at": (70,),
        "au": (1,),
        "az": (73,),
        "be": (13,),
        "bh": (3,),
        "br": (18,),
        "ca": (7,),
        "cn": (17,),
        "es": (4,),
        "gb": (9,),
        "hu": (11,),
        "it": (14, 21),
        "jp": (22,),
        "mc": (6,),
        "mx": (32,),
        "nl": (39,),
        "qa": (78,),
        "sa": (77,),
        "sg": (15,),
        "us": (69, 79, 80),
    }.items()
    for number in numbers
}


@lru_cache(maxsize=None)
def flag_for(circuit_id: str, height: float) -> tuple[Path, float] | None:
    """(arquivo, largura na altura pedida) ou ``None`` para pista sem bandeira."""

    code = CIRCUIT_COUNTRIES.get(circuit_id)
    if code is None:
        return None
    path = _FLAGS_DIR / f"{code}.png"
    with Image.open(path) as image:
        # As proporcoes variam (a do Catar e bem mais larga): nada e esticado.
        return path, height * image.width / image.height
