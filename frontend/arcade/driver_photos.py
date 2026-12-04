"""Fotos de pilotos: so os retratos oficiais da F1, via FastF1 e OpenF1.

``scripts/download_media.py`` baixa tambem, pelo FastF1, os retratos de todas as
temporadas que a fonte tiver. No OpenF1, vale o retrato da sessao mais recente e, para quem nao o tiver, o da ultima
corrida de 2025.

Servem apenas para ilustrar a interface: nada daqui entra no motor, no ETL ou nos
parametros. Ficam numa pasta fora do Git, com um ``manifest.json`` que registra a
fonte, a URL e a data do acesso. Sao imagens da Formula 1 protegidas por direitos
autorais: uso local e academico; nao versionar nem redistribuir. Nenhum dado e
enviado. O arquivo vem com 432 px de lado e e usado sem alteracao.

Tudo e "melhor esforco": sem rede ou sem retrato, o piloto fica fora do resultado
e a tela mostra a silhueta.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API_URL = "https://en.wikipedia.org/w/api.php"
OPENF1_URL = "https://api.openf1.org/v1/drivers?session_key=latest"
# Ultima corrida de 2025 (Abu Dhabi, 2025-12-07): completa quem a sessao mais
# recente nao traz com retrato.
OPENF1_2025_URL = "https://api.openf1.org/v1/drivers?session_key=9839"
# A Wikimedia exige um User-Agent identificavel; generico, sem dados pessoais.
_USER_AGENT = "f1-sim-edu/0.1 (educational race simulator)"
_TIMEOUT_S = 15
_MANIFEST = "manifest.json"
# Busto generico que o CDN da F1 entrega para quem nao tem retrato (o endereco
# usado e o de Arvid Lindblad, sem retrato em 2026-12-04). Mesmas restricoes de
# direitos dos retratos.
SILHOUETTE_FILE = "silhouette.img"
SILHOUETTE_URL = (
    "https://media.formula1.com/d_driver_fallback_image.png/content/dam/"
    "fom-website/drivers/A/ARVLIN01_Arvid_Lindblad/arvlin01.png.transform/"
    "4col/image.png"
)
_SOURCES = {"openf1": "OpenF1", "fastf1": "FastF1", "f1": "formula1.com"}


@dataclass(frozen=True, slots=True)
class DriverPhoto:
    path: Path
    #: Linha de atribuicao mostrada junto da foto grande.
    credit: str


def media_dir() -> Path:
    """Pasta com as imagens ja baixadas por ``scripts/download_media.py``."""

    configured = os.environ.get("F1_SIM_MEDIA_DIR")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "data" / "media"


def load_driver_photos(
    names: Sequence[str], folder: Path | None = None
) -> dict[str, DriverPhoto]:
    """Fotos ja baixadas para ``names``, sem nenhum acesso a rede."""

    folder = folder or media_dir()
    manifest = _read_manifest(folder)
    return {
        name: photo
        for name in names
        if name in manifest and (photo := _photo(folder, manifest[name]))
    }


def store_portraits(
    portraits: Mapping[str, str],
    folder: Path,
    source: str,
    download: Callable[[str], bytes],
) -> list[str]:
    """Baixa ``{nome: url}`` para ``folder``; devolve os nomes guardados.

    Quem ja tem retrato na pasta nao e baixado de novo.
    """

    folder.mkdir(parents=True, exist_ok=True)
    manifest = _read_manifest(folder)
    today = datetime.now(UTC).date().isoformat()
    kept = []
    for name, url in portraits.items():
        if name not in manifest or not _photo(folder, manifest[name]):
            local = _store(folder, url, download)
            if local is None:
                continue
            manifest[name] = {
                "source": source,
                "local_file": local,
                "url": url,
                "accessed": today,
            }
        kept.append(name)
    (folder / _MANIFEST).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return kept


def default_cache_dir() -> Path:
    """Cache do usuario; se nao der para criar, a pasta temporaria."""

    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    path = base / "f1-sim" / "driver-photos"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        path = Path(tempfile.gettempdir()) / "f1-sim-driver-photos"
        path.mkdir(parents=True, exist_ok=True)
    return path


def _download(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": _USER_AGENT})
    with urlopen(request, timeout=_TIMEOUT_S) as response:
        return response.read()


def _query(download: Callable[[str], bytes], **params: object) -> dict:
    url = API_URL + "?" + urlencode({"action": "query", "format": "json", **params})
    return json.loads(download(url)).get("query", {})


def _read_manifest(cache_dir: Path) -> dict:
    try:
        return json.loads((cache_dir / _MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _photo(cache_dir: Path, record: Mapping) -> DriverPhoto | None:
    path = cache_dir / str(record.get("local_file", ""))
    # Registros de outras fontes, de versoes anteriores, sao ignorados.
    source = _SOURCES.get(str(record.get("source")))
    if source is None or not path.is_file():
        return None
    return DriverPhoto(path, f"Foto: Formula 1 · via {source}")


def _name_key(name: str) -> tuple[str, str]:
    """(primeiro, ultimo) nome sem acentos nem caixa, para casar as fontes."""

    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    words = plain.lower().split()
    return (words[0], words[-1]) if words else ("", "")


def _portrait_url(url: str) -> str:
    """Retrato grande, sem a imagem generica que o CDN usa quando ele falta.

    Sem o prefixo de reserva, um retrato inexistente responde 404 e a tela
    desenha a propria silhueta. "1col" tem 93 px; "4col", 432 px.
    """

    return url.replace("/d_driver_fallback_image.png", "").replace("/1col/", "/4col/")


def archive_url(name: str) -> str:
    """Endereco provavel de um retrato antigo no servidor da F1.

    Padrao observado, nao documentado: inicial do nome, codigo com tres letras do
    nome e do sobrenome e o nome completo. Como o nome vai no endereco, um palpite
    errado responde 404 em vez de trazer outra pessoa.
    """

    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    first, _, last = plain.partition(" ")
    code = f"{first[:3]}{last.replace(' ', '')[:3]}01"
    return (
        f"https://media.formula1.com/content/dam/fom-website/drivers/{first[:1]}/"
        f"{code.upper()}_{plain.replace(' ', '_')}/{code.lower()}.png"
        ".transform/4col/image.png"
    )


def match_portraits(
    names: Sequence[str], headshots: Mapping[str, str]
) -> dict[str, str]:
    """``{nome pedido: url}``, casando ``headshots`` (nome na fonte -> url)."""

    portraits = {}
    surnames: dict[str, list[tuple[str, str]]] = {}
    for full, url in headshots.items():
        first, last = _name_key(full)
        portraits[first, last] = _portrait_url(url)
        surnames.setdefault(last, []).append((first, last))

    def match(name: str) -> str | None:
        first, last = _name_key(name)
        if (first, last) in portraits:
            return portraits[first, last]
        # "Andrea Kimi Antonelli" e "Kimi Antonelli" na outra fonte: vale se o
        # sobrenome for unico e o primeiro nome de la constar no nome pedido.
        same = surnames.get(last, [])
        plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore")
        if len(same) == 1 and same[0][0] in plain.decode().lower().split():
            return portraits[same[0]]
        return None

    return {n: url for n in names if (url := match(n))}


def _openf1_portraits(
    names: Sequence[str],
    download: Callable[[str], bytes],
    source: str = OPENF1_URL,
) -> dict[str, str]:
    """``{nome: url do retrato}`` dos pilotos que o OpenF1 conhece."""

    headshots = {
        f"{row.get('first_name', '')} {row.get('last_name', '')}": url
        for row in json.loads(download(source))
        if (url := row.get("headshot_url"))
    }
    return match_portraits(names, headshots)


def _store(
    cache_dir: Path, url: str, download: Callable[[str], bytes]
) -> str | None:
    """Baixa ``url`` para o cache e devolve o nome do arquivo."""

    local = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16] + ".img"
    try:
        (cache_dir / local).write_bytes(download(url))
    except OSError:
        return None
    return local


def fetch_driver_photos(
    names: Sequence[str],
    cache_dir: Path | None = None,
    download: Callable[[str], bytes] = _download,
) -> dict[str, DriverPhoto]:
    """Fotos disponiveis para ``names``; o que ja esta no cache nao volta a rede.

    Falhas de rede ou de resposta nunca sobem: devolve o que conseguiu.
    """

    try:
        cache_dir = cache_dir or default_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return {}
    manifest = _read_manifest(cache_dir)
    photos = {
        name: photo
        for name in dict.fromkeys(names)
        if name in manifest and (photo := _photo(cache_dir, manifest[name]))
    }
    today = datetime.now(UTC).date().isoformat()

    def keep(name: str, record: dict) -> None:
        manifest[name] = {**record, "accessed": today}
        if photo := _photo(cache_dir, manifest[name]):
            photos[name] = photo

    missing = [n for n in dict.fromkeys(names) if n and n not in photos]
    portraits: dict[str, str] = {}
    for source in (OPENF1_URL, OPENF1_2025_URL):
        pending = [n for n in missing if n not in portraits]
        if not pending:
            break
        try:
            portraits.update(_openf1_portraits(pending, download, source))
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            continue
    for name, url in portraits.items():
        if local := _store(cache_dir, url, download):
            keep(name, {"source": "openf1", "local_file": local, "url": url})
    try:
        (cache_dir / _MANIFEST).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass
    return photos
