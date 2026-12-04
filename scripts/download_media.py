#!/usr/bin/env python3
"""Baixa para ``data/media`` as fotos de pilotos e os logos de equipes.

O frontend so le essa pasta, sem acessar APIs. Os retratos de todos os pilotos
que o FastF1 conhece vem primeiro; depois, o grid atual (logos e retratos pelo
OpenF1), pedido ao backend, que precisa estar no ar (``F1_API_BASE_URL``). As imagens nao entram no Git: ver as notas de
direitos em ``frontend/arcade/driver_photos.py`` e ``team_logos.py``.

Pode ser interrompido e repetido: o que ja foi baixado nao e pedido de novo.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import sys
import tempfile
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from frontend.arcade import driver_photos, track_client  # noqa: E402
from frontend.arcade.team_logos import fetch_team_logos  # noqa: E402


def _polite_download(url: str) -> bytes:
    """Espaca os pedidos e espera quando a fonte reclama de excesso (429)."""

    for wait in (5, 20, 60):
        time.sleep(0.4)
        try:
            return driver_photos._download(url)
        except HTTPError as error:
            if error.code != 429:
                raise
            time.sleep(wait)
    return driver_photos._download(url)


DATASET = ROOT / "data" / "raw" / "formula-1-race-data-v128.zip"
# Primeira temporada com cronometragem disponivel no FastF1.
_FIRST_SEASON = 2018
# A partir deste ano vale tentar o endereco antigo do servidor da F1.
_ARCHIVE_SINCE = 2010


def _fastf1_headshots() -> dict[str, str]:
    """``{nome: url}`` de todas as corridas ja disputadas; a mais nova vence."""

    import fastf1
    from fastf1 import _api

    cache = Path(tempfile.gettempdir()) / "f1-sim-fastf1"
    cache.mkdir(parents=True, exist_ok=True)
    fastf1.Cache.enable_cache(str(cache))
    logging.getLogger("fastf1").setLevel(logging.CRITICAL)
    found: dict[str, str] = {}
    today = datetime.now(UTC).date()
    for year in range(_FIRST_SEASON, today.year + 1):
        schedule = fastf1.get_event_schedule(year, include_testing=False)
        for _, event in schedule.iterrows():
            if event["EventDate"].date() >= today:
                continue
            try:
                session = fastf1.get_session(year, int(event["RoundNumber"]), "R")
                drivers = _api.driver_info(session.api_path)
            except Exception:  # sessao sem dados: o FastF1 lanca varios tipos
                continue
            for info in drivers.values():
                url = info.get("HeadshotUrl")
                if url:
                    first, last = info.get("FirstName"), info.get("LastName")
                    found[f"{first} {last}"] = url
        print(f"FastF1 {year}: {len(found)} pilotos com retrato", flush=True)
    return found


def _openf1_history() -> dict[str, str]:
    """``{nome: url}`` de todas as sessoes do OpenF1 (2023 em diante).

    Cobre o que o FastF1 nao entregar; o retrato mais novo vence.
    """

    url = "https://api.openf1.org/v1/drivers"
    return {
        f"{row.get('first_name')} {row.get('last_name')}": row["headshot_url"]
        for row in json.loads(_polite_download(url))
        if row.get("headshot_url")
    }


def _rows(archive: zipfile.ZipFile, name: str) -> list[dict]:
    member = next(n for n in archive.namelist() if Path(n).name == name)
    with archive.open(member) as handle:
        return list(csv.DictReader(io.TextIOWrapper(handle, encoding="utf-8")))


def _names_racing_since(year: int) -> list[str]:
    """Pilotos com alguma corrida de ``year`` em diante, segundo o dataset."""

    with zipfile.ZipFile(DATASET) as archive:
        races = {
            row["raceId"]
            for row in _rows(archive, "races.csv")
            if int(row["year"]) >= year
        }
        drivers = {
            row["driverId"]
            for row in _rows(archive, "results.csv")
            if row["raceId"] in races
        }
        return [
            f"{row['forename']} {row['surname']}"
            for row in _rows(archive, "drivers.csv")
            if row["driverId"] in drivers
        ]


def _dataset_names() -> list[str]:
    """Nomes como o backend os mostra, para casar com os das fontes."""

    with zipfile.ZipFile(DATASET) as archive:
        return [
            f"{row['forename']} {row['surname']}"
            for row in _rows(archive, "drivers.csv")
        ]


def main() -> None:
    folder = driver_photos.media_dir()
    folder.mkdir(parents=True, exist_ok=True)
    silhouette = folder / driver_photos.SILHOUETTE_FILE
    if not silhouette.is_file():
        silhouette.write_bytes(_polite_download(driver_photos.SILHOUETTE_URL))
    names = _dataset_names()
    done: set[str] = set()
    for source, headshots in (
        ("fastf1", _fastf1_headshots),
        ("openf1", _openf1_history),
    ):
        portraits = driver_photos.match_portraits(
            [name for name in names if name not in done], headshots()
        )
        kept = driver_photos.store_portraits(
            portraits, folder, source, _polite_download
        )
        done.update(kept)
        print(f"{source}: {len(kept)} retratos", flush=True)
    # Por ultimo, tenta o endereco antigo de quem correu em anos recentes.
    guesses = {
        name: driver_photos.archive_url(name)
        for name in _names_racing_since(_ARCHIVE_SINCE)
        if name not in done
    }
    kept = driver_photos.store_portraits(guesses, folder, "f1", _polite_download)
    print(f"f1: {len(kept)} retratos de {len(guesses)} tentativas", flush=True)
    grid = track_client.fetch_current_grid()["grid"]
    names = [entry["driver_name"] for entry in grid]
    teams = list(dict.fromkeys(entry["team_name"] for entry in grid))
    logos = fetch_team_logos(teams, folder, _polite_download)
    photos = driver_photos.fetch_driver_photos(names, folder, _polite_download)
    print(f"logos {len(logos)}/{len(teams)}, fotos {len(photos)}/{len(names)}")
    for missing in [*(set(teams) - set(logos)), *(set(names) - set(photos))]:
        print(f"sem imagem: {missing}")


if __name__ == "__main__":
    main()
