"""Logos de equipes obtidos da pagina de cada uma na Wikipedia.

So ilustram a interface. Muitos sao marcas registradas e imagens nao livres:
uso local e academico, em pasta fora do Git; nao versionar nem redistribuir.
Os logos atuais trazem patrocinadores; na hora de guardar, fica so o recorte do
emblema ou do nome da equipe (ver ``_EMBLEMS``). O unico dado enviado e o nome da equipe. Melhor esforco: sem rede
ou sem logo, a equipe fica fora do resultado.
"""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image

from frontend.arcade import driver_photos

_MANIFEST = "teams.json"
_THUMB_PX = 960
# Recorte (esquerda, topo, direita, base, em fracoes) que deixa so o emblema da
# equipe, por trecho do nome do arquivo de origem. Se a Wikipedia trocar o
# arquivo, o trecho deixa de casar e o logo fica inteiro, em vez de mal cortado.
_EMBLEMS = {
    "Scuderia_Ferrari_HP": (0.0, 0.0, 0.31, 1.0),
    "McLarenF1Team": (0.0, 0.28, 0.5, 0.56),
    "Mercedes-AMG_Petronas": (0.0, 0.0, 1.0, 0.57),
    "Red_Bull_Racing_Logo_2026": (0.57, 0.33, 1.0, 0.68),
    "Atlassian_Williams": (0.0, 0.45, 1.0, 0.78),
    "Aston_Martin_Aramco": (0.0, 0.15, 0.46, 0.7),
    "BWT_Alpine": (0.0, 0.52, 1.0, 0.74),
    "TGR_Haas": (0.0, 0.0, 1.0, 0.58),
    "VCARB": (0.31, 0.0, 0.68, 0.9),
    "Audif1": (0.0, 0.0, 1.0, 0.4),
    "Cadillac_Formula_1": (0.0, 0.0, 1.0, 0.5),
}
# Nomes do catalogo cujo titulo na Wikipedia e outro.
_TITLES = {
    "Audi": "Audi in Formula One",
    "Alpine": "Alpine F1 Team",
    "Alfa Romeo": "Alfa Romeo in Formula One",
    "AlphaTauri": "Scuderia AlphaTauri",
    "Aston Martin": "Aston Martin in Formula One",
    "BRM": "British Racing Motors",
    "Cadillac": "Cadillac in Formula One",
    "Cooper": "Cooper Car Company",
    "Ferrari": "Scuderia Ferrari",
    "Haas": "Haas F1 Team",
    "Jordan": "Jordan Grand Prix",
    "Lotus": "Team Lotus",
    "March": "March Engineering",
    "Mercedes": "Mercedes-Benz in Formula One",
    "Pacific": "Pacific Racing",
    "RB": "Racing Bulls",
    "Red Bull": "Red Bull Racing",
    "Renault": "Renault in Formula One",
    "Rial": "Rial Racing",
    "Sauber": "Sauber Motorsport",
    "Scarab": "Scarab (constructor)",
    "Toro Rosso": "Scuderia Toro Rosso",
    "Williams": "Williams Racing",
}


def page_title(team: str) -> str:
    """Titulo provavel da equipe; "Cooper-Climax" e a Cooper com motor Climax."""

    name = team.strip().removesuffix(" F1 Team")
    chassis = name.split("-")[0]
    return _TITLES.get(name) or _TITLES.get(chassis) or chassis


def looks_like_logo(file: str) -> bool:
    """A imagem principal da pagina as vezes e a foto de um carro."""

    lower = file.lower()
    return "logo" in lower or lower.endswith((".svg", ".png", ".gif"))


def emblem(url: str, data: bytes) -> bytes:
    """PNG so com o emblema, se ``url`` tiver recorte conhecido; senao ``data``."""

    box = next((box for part, box in _EMBLEMS.items() if part in url), None)
    if box is None:
        return data
    with Image.open(io.BytesIO(data)) as source:
        image = source.convert("RGBA")
    width, height = image.size
    left, top, right, bottom = box
    out = io.BytesIO()
    image.crop(
        (
            round(left * width),
            round(top * height),
            round(right * width),
            round(bottom * height),
        )
    ).save(out, "PNG")
    return out.getvalue()


def _find(
    teams: Sequence[str], download: Callable[[str], bytes]
) -> dict[str, str]:
    """``{equipe: url da miniatura do logo}``."""

    titles = {team: page_title(team) for team in teams}
    query = driver_photos._query(
        download,
        titles="|".join(dict.fromkeys(titles.values())),
        redirects=1,
        prop="pageimages",
        piprop="thumbnail|name",
        pithumbsize=_THUMB_PX,
        pilicense="any",
        pilimit=50,
    )
    moved = {
        item["from"]: item["to"]
        for key in ("normalized", "redirects")
        for item in query.get(key, ())
    }
    pages = {page.get("title"): page for page in query.get("pages", {}).values()}
    found = {}
    for team, title in titles.items():
        for _ in range(3):
            title = moved.get(title, title)
        page = pages.get(title, {})
        source = page.get("thumbnail", {}).get("source")
        if source and looks_like_logo(page.get("pageimage", "")):
            found[team] = source
    return found


def load_team_logos(
    teams: Sequence[str], folder: Path | None = None
) -> dict[str, Path]:
    """Logos ja baixados para ``teams``, sem nenhum acesso a rede."""

    folder = folder or driver_photos.media_dir()
    try:
        manifest = json.loads((folder / _MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        team: path
        for team in teams
        if team in manifest
        and (path := folder / manifest[team]["local_file"]).is_file()
    }


def fetch_team_logos(
    teams: Sequence[str],
    cache_dir: Path | None = None,
    download: Callable[[str], bytes] = driver_photos._download,
) -> dict[str, Path]:
    """Logos disponiveis; o que ja esta no cache nao volta a rede."""

    try:
        cache_dir = cache_dir or driver_photos.default_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return {}
    try:
        manifest = json.loads((cache_dir / _MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    logos = {
        team: path
        for team in teams
        if team in manifest
        and (path := cache_dir / manifest[team]["local_file"]).is_file()
    }
    missing = [t for t in dict.fromkeys(teams) if t and t not in logos]
    if not missing:
        return logos
    try:
        found = _find(missing, download)
    except (OSError, ValueError, KeyError, AttributeError):
        return logos
    for team, url in found.items():
        if local := driver_photos._store(
            cache_dir, url, lambda u: emblem(u, download(u))
        ):
            manifest[team] = {
                "local_file": local,
                "url": url,
                "accessed": datetime.now(UTC).date().isoformat(),
            }
            logos[team] = cache_dir / local
    try:
        (cache_dir / _MANIFEST).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass
    return logos
