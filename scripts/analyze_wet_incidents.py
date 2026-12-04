#!/usr/bin/env python3
"""Abandonos por batida e colisao em corridas molhadas e secas (Trotman v128).

Ancora a base do acidente por chuva do motor 2D
(``ASSUMED_WEATHER_CRASH_BASE_PER_LAP``, issue #120). O Trotman nao registra
clima, entao a corrida molhada e inferida pelo ritmo: e molhada quando a
mediana das voltas mais rapidas dos pilotos (que completaram ao menos metade
da corrida) fica ao menos ``--threshold`` mais lenta que a mediana do mesmo
circuito nas temporadas vizinhas (``--window``), e seca quando fica abaixo de
``--dry-below``. O intervalo entre os dois fica de fora, para nao misturar
corridas parcialmente molhadas. Mudancas de tracado tambem mudam o ritmo e sao
excluidas explicitamente (``LAYOUT_CHANGES``).

Batida sozinho = status ``Accident`` ou ``Spun off``; colisao = ``Collision``
ou ``Collision damage``. As taxas saem por largada e por 1000 voltas de carro.
Limitacoes: amostra pequena de corridas molhadas, corridas que so molharam
depois da volta mais rapida passam por secas, e o banco so traz a volta mais
rapida a partir de 2004. O banco e aberto somente para leitura.

Uso: ``uv run python scripts/analyze_wet_incidents.py``
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SOLO = frozenset({"Accident", "Spun off"})
COLLISION = frozenset({"Collision", "Collision damage"})
#: Corridas cujo ritmo mudou pelo tracado, nao pela chuva: Bahrein 2010 usou o
#: tracado longo; Espanha 2022 e Abu Dhabi 2020 vieram antes de tracados mais
#: rapidos, o que distorce a comparacao com as temporadas vizinhas.
LAYOUT_CHANGES = frozenset({
    (2010, "Bahrain Grand Prix"),
    (2022, "Spanish Grand Prix"),
    (2020, "Abu Dhabi Grand Prix"),
})


def load_entries(con: sqlite3.Connection, first: int, last: int) -> tuple[dict, dict]:
    """Resultados por corrida: ``(laps_completed, fastest_lap_ms, status)``."""

    entries: dict[int, list[tuple[int, int | None, str]]] = defaultdict(list)
    meta: dict[int, tuple[int, str, str]] = {}
    rows = con.execute(
        """
        select ra.race_id, ra.season, ra.circuit_id, ra.name,
               r.laps_completed, r.fastest_lap_time_ms, s.description
        from race_results r
        join races ra on ra.race_id = r.race_id
        join statuses s on s.status_id = r.status_id
        where ra.season between ? and ?
        """,
        (first, last),
    )
    for race_id, season, circuit, name, laps, fastest, status in rows:
        entries[race_id].append((laps or 0, fastest, status))
        meta[race_id] = (season, circuit, name)
    return entries, meta


def pace_ratios(entries: dict, meta: dict, window: int = 3) -> dict[int, float]:
    """Ritmo da corrida dividido pelo ritmo tipico do circuito nas vizinhas."""

    pace = {}
    for race_id, rows in entries.items():
        max_laps = max(laps for laps, _, _ in rows)
        laps = [f for n, f, _ in rows if f and n >= 0.5 * max_laps]
        if len(laps) >= 8:
            pace[race_id] = statistics.median(laps)
    ratios = {}
    for race_id, value in pace.items():
        season, circuit, _ = meta[race_id]
        others = [
            pace[o] for o in pace
            if o != race_id and meta[o][1] == circuit and abs(meta[o][0] - season) <= window
        ]
        if len(others) >= 2:
            ratios[race_id] = value / statistics.median(others)
    return ratios


def rates(entries: dict, race_ids: list[int]) -> dict[str, float]:
    """Abandonos por batida sozinho e por colisao, por largada e por 1000 voltas."""

    starts = laps = solo = collision = 0
    for race_id in race_ids:
        for n, _, status in entries[race_id]:
            starts += 1
            laps += n
            solo += status in SOLO
            collision += status in COLLISION
    return {
        "races": len(race_ids), "starts": starts, "car_laps": laps,
        "solo": solo, "collision": collision,
        "solo_per_1000_laps": 1000 * solo / laps if laps else 0.0,
        "collision_per_1000_laps": 1000 * collision / laps if laps else 0.0,
    }


def classify(ratios: dict, meta: dict, threshold: float, dry_below: float) -> tuple[list, list]:
    wet = [r for r, x in ratios.items() if x >= threshold and meta[r][0::2] not in LAYOUT_CHANGES]
    dry = [r for r, x in ratios.items() if x < dry_below]
    return wet, dry


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=ROOT / "data/curated/history.sqlite")
    parser.add_argument("--first-season", type=int, default=2004)
    parser.add_argument("--last-season", type=int, default=2024)
    parser.add_argument("--window", type=int, default=3)
    parser.add_argument("--threshold", type=float, default=1.07)
    parser.add_argument("--dry-below", type=float, default=1.03)
    args = parser.parse_args()

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    entries, meta = load_entries(con, args.first_season, args.last_season)
    wet, dry = classify(pace_ratios(entries, meta, args.window), meta, args.threshold, args.dry_below)
    print("molhadas:", ", ".join(
        f"{meta[r][0]} {meta[r][2].replace(' Grand Prix', '')}" for r in sorted(wet, key=lambda r: meta[r][0])
    ))
    w, d = rates(entries, wet), rates(entries, dry)
    for label, v in (("molhadas", w), ("secas", d)):
        print(f"{label:9s} {v['races']:4d} corridas | batida sozinho {v['solo_per_1000_laps']:.2f}/1000 voltas "
              f"(n={v['solo']}) | colisao {v['collision_per_1000_laps']:.2f}/1000 voltas (n={v['collision']})")
    print(f"acrescimo da chuva: batida sozinho +{w['solo_per_1000_laps'] - d['solo_per_1000_laps']:.2f}/1000 voltas; "
          f"colisao x{w['collision_per_1000_laps'] / d['collision_per_1000_laps']:.2f}")


if __name__ == "__main__":
    main()
