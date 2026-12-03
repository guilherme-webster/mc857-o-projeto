"""Gera ``domain/track_width_profiles.py`` a partir da base da TUM.

Uso: ``python scripts/build_track_width_profiles.py <dir com tracks/*.csv>``,
com os CSVs do commit registrado em ``domain/track_widths.py``.

Cada centerline da TUM e alinhada ao nosso tracado (FastF1) por transformacao de
semelhanca, testando todos os pontos de partida, os dois sentidos e espelhamento.
A largura alinhada e mantida sem suavizacao nem corte, inclusive os extremos de
formato suspeito; so e reamostrada em ``POINTS`` fracoes iguais da volta.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
GEOMETRY = ROOT / "tests/fixtures/trotman_v128_tracks_2025/track_points.csv"
OUTPUT = ROOT / "src/f1_simulator/domain/track_width_profiles.py"
TRACKS = {
    "1": "Melbourne", "3": "Sakhir", "4": "Catalunya", "7": "Montreal",
    "9": "Silverstone", "11": "Budapest", "13": "Spa", "14": "Monza",
    "17": "Shanghai", "18": "SaoPaulo", "22": "Suzuka", "24": "YasMarina",
    "32": "MexicoCity", "39": "Zandvoort", "69": "Austin", "70": "Spielberg",
}
SAMPLES = 1000
POINTS = 500
#: Desvio medio quadratico (m) acima do qual o alinhamento e descartado.
MAX_RMS_M = 20.0


def _resample(z, extra):
    closed = np.append(z, z[0])
    arc = np.r_[0, np.cumsum(abs(np.diff(closed)))]
    q = np.linspace(0, arc[-1], SAMPLES, endpoint=False)
    xy = np.interp(q, arc, closed.real) + 1j * np.interp(q, arc, closed.imag)
    return xy, np.interp(q, arc, np.append(extra, extra[0]))


def _align(ours, tum, width):
    a, _ = _resample(ours, np.zeros(len(ours)))
    b, w = _resample(tum, width)
    best = None
    for direction in (1, -1):
        for mirror in (False, True):
            bb = b[::direction].conj() if mirror else b[::direction]
            ww = w[::direction]
            for k in range(SAMPLES):
                src = np.roll(bb, -k)
                centred = src - src.mean()
                factor = np.vdot(centred, a - a.mean()) / np.vdot(centred, centred)
                error = np.mean(abs(factor * centred + a.mean() - a) ** 2)
                if best is None or error < best[0]:
                    best = (error, factor, np.roll(ww, -k))
    error, factor, aligned = best
    return float(np.sqrt(error) / abs(factor)), aligned


def main(directory: Path) -> None:
    rows = list(csv.DictReader(GEOMETRY.open()))
    profiles = {}
    for circuit, name in sorted(TRACKS.items(), key=lambda kv: int(kv[0])):
        ours = np.array(
            [float(r["x"]) + 1j * float(r["y"]) for r in rows if r["circuitId"] == circuit]
        )[:-1]
        data = np.array(
            [
                [float(v) for v in r]
                for r in csv.reader((directory / f"{name}.csv").open())
                if not r[0].startswith("#")
            ]
        )
        rms, width = _align(ours, data[:, 0] + 1j * data[:, 1], data[:, 2] + data[:, 3])
        used = rms <= MAX_RMS_M
        print(f"{name:12} rms {rms:5.1f} m {'ok' if used else 'DESCARTADO'}")
        if not used:
            continue
        step = np.linspace(0, SAMPLES, POINTS, endpoint=False)
        values = np.interp(step, np.arange(SAMPLES), width, period=SAMPLES)
        profiles[f"circuit:{circuit}"] = [round(float(v), 1) for v in values]
    lines = [
        '"""Gerado por ``scripts/build_track_width_profiles.py``; nao editar.',
        "",
        "Derivado de TUMFTM/racetrack-database (LGPL-3.0); origem e commit em",
        "``domain/track_widths.py``. Largura (m) em fracoes iguais da volta.",
        '"""',
        "",
        "WIDTH_PROFILES_M: dict[str, tuple[float, ...]] = {",
    ]
    for circuit, values in profiles.items():
        lines.append(f'    "{circuit}": (')
        for i in range(0, len(values), 12):
            lines.append("        " + " ".join(f"{v}," for v in values[i : i + 12]))
        lines.append("    ),")
    OUTPUT.write_text("\n".join(lines) + "\n}\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
