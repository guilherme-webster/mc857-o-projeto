"""Largura de pista por circuito, em metros (um valor unico por volta).

Parametros ``assumed``: escolhidos a partir de fontes externas, nunca calibrados.

Origem 1 -- TUMFTM/racetrack-database (LGPL-3.0), commit
``e59595d1f3573b30d1ded6a08984935b957688e0``, consultado em 2026-12-03.
Transformacao: mediana, sobre os pontos de ``tracks/<pista>.csv``, de
``w_tr_right_m + w_tr_left_m``, arredondada a 0,1 m. Os dados vem de
OpenStreetMap e imagens de satelite, com layouts de ate 2021.

Origem 2 -- tabela manual para as 8 pistas ausentes na TUM, consultada em
2026-12-03, a partir de fontes em geral secundarias. Faixa publicada vira o
ponto medio. Marina Bay e Miami nao tiveram fonte confiavel e ficam no
padrao de 12 m.
"""

from __future__ import annotations

from f1_simulator.domain.track_space import ASSUMED_TRACK_WIDTH_M
from f1_simulator.domain.track_width_profiles import WIDTH_PROFILES_M

TRACK_WIDTHS_VERSION = "track-widths-assumed-v4"

_TUM_MEDIAN_M = {
    "circuit:1": 12.2,  # Albert Park (Melbourne)
    "circuit:3": 12.9,  # Bahrain (Sakhir)
    "circuit:4": 10.9,  # Barcelona (Catalunya)
    "circuit:7": 9.0,  # Montreal
    "circuit:9": 13.8,  # Silverstone
    "circuit:11": 10.0,  # Hungaroring (Budapest)
    "circuit:13": 9.2,  # Spa
    "circuit:14": 9.0,  # Monza
    "circuit:17": 12.7,  # Shanghai
    "circuit:18": 11.7,  # Interlagos (SaoPaulo)
    "circuit:22": 9.2,  # Suzuka
    "circuit:24": 12.8,  # Yas Marina
    "circuit:32": 11.6,  # Mexico City
    "circuit:39": 9.5,  # Zandvoort
    "circuit:69": 13.0,  # COTA (Austin)
    "circuit:70": 10.8,  # Red Bull Ring (Spielberg)
}

_MANUAL_M = {
    # Monaco: media de ~9 m.
    # https://www.fanamp.com/articles/monaco-becomes-two-stop-race-and-other-unique-f1-track-rules
    "circuit:6": 9.0,
    # Imola: faixa de 10-15 m (fontes de entusiastas; outras citam 14 m).
    # https://assetto-db.com/track/imola/imola
    "circuit:21": 12.5,
    # Baku: de 7,6 a 13 m.
    # https://raceprogramme.formula1.com/2025/azerbaijan/the-circuit
    "circuit:73": 10.3,
    # Jeddah: 12-15 m (o folheto oficial cita minimo de 11 m).
    # https://cuoresportivo.com/en/place/jeddah-corniche-circuit/
    # https://www.jeddahcircuit.com/pdfs/track-hire-brochure.pdf
    "circuit:77": 13.5,
    # Losail: 12 m.
    # https://www.motogp.com/en/calendar/2024/test/qatar-motogp-official-test/cdf63a66-46f9-4af5-bf3f-27a8ef674ea9
    "circuit:78": 12.0,
    # Las Vegas: 12-15 m no trecho da Strip.
    # https://www.skysports.com/f1/news/12433/13004783/las-vegas-gp-what-you-need-to-know-about-f1-racing-on-the-strip-the-track-schedule-opening-ceremony-ticket-prices
    "circuit:80": 13.5,
}

_WIDTHS_M = {**_TUM_MEDIAN_M, **_MANUAL_M}


def track_width_m(circuit_id: str) -> float:
    """Largura do circuito; sem dado proprio, ``ASSUMED_TRACK_WIDTH_M``."""

    return _WIDTHS_M.get(circuit_id, ASSUMED_TRACK_WIDTH_M)


def track_width_profile_m(circuit_id: str) -> tuple[float, ...]:
    """Largura ao longo da volta (TUM); vazio onde so ha um valor unico.

    Gerado por ``scripts/build_track_width_profiles.py``. Yas Marina fica sem
    perfil: o alinhamento com o tracado atual foi descartado.
    """

    return WIDTH_PROFILES_M.get(circuit_id, ())


def width_from_database(circuit_id: str) -> bool:
    """Verdadeiro so para as pistas cuja largura veio da base da TUM."""

    return circuit_id in _TUM_MEDIAN_M
