from __future__ import annotations

import gc
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from threading import Event, Thread

BASE_URL = os.environ.get("F1_API_BASE_URL", "http://localhost:8000").rstrip("/")

# Build urllib's handlers on the Arcade/UI thread. Lazily constructing the
# default opener inside a worker also initializes an unused HTTPS context and
# fails with ``ssl.SSLError`` on the Fedora/Pyglet combination used by the
# project, even though this client talks to the local backend over plain HTTP.
_OPENER = urllib.request.build_opener()


# Rodar o grid leva minutos em corridas longas (40 pilotos, 200 voltas): o
# limite vale para o silencio da conexao, entao precisa cobrir a montagem do
# resultado completo. As consultas de catalogo continuam com o limite curto.
RUN_TIMEOUT_S = 600
# Salvar corrida ou torneio envia o registro completo (com a trajetoria de todos
# os carros): com 40 pilotos o pedido passa dos 10 s do padrao.
SAVE_TIMEOUT_S = 60
# Carregar as corridas e os torneios salvos le registros completos do disco; com
# 40 pilotos a resposta passa dos 10 s do padrao.
LOAD_TIMEOUT_S = 60


class SimulationCancelled(Exception):
    """O backend confirmou o cancelamento da corrida."""


class BackendError(RuntimeError):
    """Resposta de erro do backend, com o ``detail`` do FastAPI quando houver."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{detail} (HTTP {status})")
        self.status = status
        self.detail = detail


def _get(path: str, base_url: str, timeout: float = 10) -> dict:
    with _OPENER.open(f"{base_url}{path}", timeout=timeout) as response:
        return json.loads(response.read())


def _post(
    path: str,
    payload: dict,
    base_url: str,
    timeout: float = 10,
    method: str = "POST",
) -> dict:
    request = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise BackendError(error.code, _error_detail(error)) from error


def _error_detail(error: urllib.error.HTTPError) -> str:
    """Extraia o ``detail`` do corpo de erro, que pode ser texto ou lista."""

    try:
        detail = json.loads(error.read()).get("detail")
    except (ValueError, AttributeError):
        return error.reason or "erro no backend"
    finally:
        error.close()
    if isinstance(detail, list):
        # Erros de validacao do Pydantic: uma entrada por campo.
        return "; ".join(str(item.get("msg", item)) for item in detail)
    return str(detail) if detail else (error.reason or "erro no backend")


def fetch_track(circuit_id: int | str, base_url: str = BASE_URL) -> dict:
    return _get(f"/simulation/track/{circuit_id}", base_url)


def fetch_tracks(base_url: str = BASE_URL) -> dict:
    """Return the backend catalog of circuits with available geometry."""

    return _get("/simulation/tracks", base_url)


def fetch_race(base_url: str = BASE_URL) -> dict:
    return _get("/simulation/race", base_url)


def _page_query(offset: int, limit: int | None) -> str:
    query = f"offset={int(offset)}"
    if limit is not None:
        query += f"&limit={int(limit)}"
    return f"?{query}"


def fetch_saved_races(
    base_url: str = BASE_URL, *, offset: int = 0, limit: int | None = None
) -> dict:
    """Uma pagina das corridas salvas: ``count`` e o total, ``saved`` a pagina."""

    return _get(
        f"/simulation/saved{_page_query(offset, limit)}",
        base_url,
        timeout=LOAD_TIMEOUT_S,
    )


def fetch_saved_race(race_id: str, base_url: str = BASE_URL) -> dict:
    return _get(f"/simulation/saved/{race_id}", base_url, timeout=LOAD_TIMEOUT_S)


def fetch_current_grid(base_url: str = BASE_URL) -> dict | None:
    """Grid atual do backend, ou ``None`` se nenhum foi montado ainda."""

    try:
        return _get("/catalog/grid", base_url)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise BackendError(error.code, _error_detail(error)) from error


def build_grid(
    size: int | None = None,
    mode: str = "random",
    seed: int | None = None,
    race_id: str | None = None,
    base_url: str = BASE_URL,
) -> dict:
    """Monte um grid novo no backend (``POST /catalog/grid``).

    ``mode="race"`` usa a largada de ``race_id``; ai o tamanho vem da corrida.
    """

    payload: dict = {"mode": mode}
    if size is not None:
        payload["size"] = size
    if race_id is not None:
        payload["race_id"] = race_id
    if seed is not None:
        payload["seed"] = seed
    return _post("/catalog/grid", payload, base_url)


def edit_grid(
    overrides: list[dict] | None = None,
    base_url: str = BASE_URL,
    *,
    order: list[str] | None = None,
    add: list[str] | None = None,
    remove: list[str] | None = None,
) -> dict:
    """Edite elenco, ordem e atributos do grid atual em um unico ``PATCH``.

    ``add`` recebe pares ``piloto@equipe``; ``remove`` recebe ``driver_id``.
    """

    payload = {}
    if overrides is not None:
        payload["overrides"] = overrides
    if order is not None:
        payload["order"] = order
    if add is not None:
        payload["add"] = add
    if remove is not None:
        payload["remove"] = remove
    return _post("/catalog/grid", payload, base_url, method="PATCH")


def fetch_catalog(base_url: str = BASE_URL) -> dict:
    """Pares piloto-equipe disponiveis no historico (``GET /catalog``).

    Um piloto que trocou de equipe aparece mais de uma vez.
    """

    return _get("/catalog", base_url)


def fetch_history_races(season: int | None = None, base_url: str = BASE_URL) -> dict:
    """Corridas historicas para montar grids de largada.

    Sem ``season``, devolve as corridas de todas as temporadas do historico.
    """

    query = "" if season is None else f"?season={int(season)}"
    try:
        return _get(f"/api/history/races{query}", base_url)
    except urllib.error.HTTPError as error:
        raise BackendError(error.code, _error_detail(error)) from error


def run_grid(setup: dict, base_url: str = BASE_URL) -> dict:
    """Rode o grid atual com ``setup`` e devolva a corrida salva pelo backend."""

    return _post("/catalog/grid/run", {"setup": setup}, base_url, RUN_TIMEOUT_S)


def run_grid_stream(
    setup: dict,
    base_url: str = BASE_URL,
    on_progress: Callable[[int, int], None] = lambda lap, total: None,
    cancelled: Callable[[], bool] = lambda: False,
    on_trajectory: Callable[[dict], None] = lambda series: None,
    on_meta: Callable[[dict], None] = lambda meta: None,
) -> dict:
    """Rode o grid transmitindo o progresso por volta (SSE) e devolva a corrida.

    Le o fluxo ``POST /catalog/grid/run/stream`` evento a evento: ``meta`` (uma
    vez, no inicio) chama ``on_meta(meta)`` com ``track_space_2d``/``total_laps``
    para a tela ao vivo desenhar a faixa 2D desde o primeiro chunk; cada
    ``progress`` chama ``on_progress(lap, total)``; cada ``trajectory`` chama
    ``on_trajectory(series)`` com uma fatia da trajetoria (``{driver_id:
    [pontos]}``), para o playback incremental tocar antes do fim; ``done`` traz a
    corrida; ``error`` vira ``BackendError``. O backend deve suportar
    cancelamento; nao se recorre a uma execucao sincrona que nao possa ser
    interrompida.
    """

    if cancelled():
        raise SimulationCancelled()
    run_id = uuid.uuid4().hex
    request = urllib.request.Request(
        f"{base_url}/catalog/grid/run/stream",
        data=json.dumps({"setup": setup}).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "X-Run-Id": run_id,
        },
        method="POST",
    )
    try:
        response = _OPENER.open(request, timeout=RUN_TIMEOUT_S)
    except urllib.error.HTTPError as error:
        raise BackendError(error.code, _error_detail(error)) from error

    finished = Event()

    def watch_cancel() -> None:
        while not finished.wait(0.05):
            if cancelled():
                try:
                    _post(f"/catalog/grid/run/stream/{run_id}/cancel", {}, base_url)
                except (BackendError, OSError):
                    # Tente novamente enquanto o stream estiver ativo.
                    continue
                return

    Thread(target=watch_cancel, name="simulation-cancel", daemon=True).start()
    result: dict | None = None
    try:
        with response:
            for event, data in _iter_sse(response):
                if event == "progress":
                    on_progress(int(data["lap"]), int(data["total"]))
                elif event == "meta":
                    on_meta(data)
                elif event == "trajectory":
                    on_trajectory(data.get("series", {}))
                elif event == "done":
                    result = data
                elif event == "error":
                    raise BackendError(500, str(data.get("detail", "erro no backend")))
                elif event == "cancelled":
                    raise SimulationCancelled()
    finally:
        finished.set()
    if result is None:
        raise BackendError(500, "stream encerrou sem resultado da corrida")
    return result


#: Acima deste tamanho (caracteres) o JSON e lido aos pedacos.
_LARGE_JSON_CHARS = 1_000_000
#: Niveis de objetos/listas percorridos em Python; abaixo disso, decodificador C.
_LARGE_JSON_DEPTH = 4
#: Fatia de leitura e pausa (s) cedida ao desenho entre fatias.
_PARSE_SLICE_S = 0.004
_PARSE_PAUSE_S = 0.012
_JSON_DECODER = json.JSONDecoder()
_JSON_SPACE = re.compile(r"[ \t\n\r]*")


def _loads_responsive(text: str):
    """``json.loads`` que nao congela a janela em respostas grandes.

    O resultado final tem dezenas de MB. Rodar em outra thread nao basta: o
    desenho faz milhares de chamadas GL e, a cada uma, tem de retomar o GIL de
    quem esta lendo, e um quadro passa a levar segundos. Por isso a leitura e
    fatiada e DORME entre as fatias, deixando o laco do Arcade livre.
    """

    if len(text) < _LARGE_JSON_CHARS:
        return json.loads(text)
    # Sem coletas do GC no meio: sao pausas longas e nada aqui forma ciclos.
    gc_was_enabled = gc.isenabled()
    gc.disable()
    try:
        value, end = _decode_nested(
            text, _skip_space(text, 0), _LARGE_JSON_DEPTH, _Pacer()
        )
    finally:
        # O resultado vive ate o fim da tela: fora das coletas, que senao o
        # percorreriam inteiro e travariam quadros por centenas de ms.
        gc.freeze()
        if gc_was_enabled:
            gc.enable()
    if _skip_space(text, end) != len(text):
        raise json.JSONDecodeError("dados extras", text, end)
    return value


def _skip_space(text: str, index: int) -> int:
    return _JSON_SPACE.match(text, index).end()


class _Pacer:
    """Pausa a thread leitora sempre que sua fatia de tempo acaba."""

    def __init__(self) -> None:
        self._slice_start = time.perf_counter()

    def __call__(self) -> None:
        if time.perf_counter() - self._slice_start >= _PARSE_SLICE_S:
            time.sleep(_PARSE_PAUSE_S)
            self._slice_start = time.perf_counter()


def _decode_nested(text: str, index: int, depth: int, pace: _Pacer):
    """``(valor, fim)`` do JSON que comeca em ``index``."""

    opening = text[index : index + 1]
    if depth == 0 or opening not in ("{", "["):
        return _JSON_DECODER.raw_decode(text, index)
    is_object = opening == "{"
    closing = "}" if is_object else "]"
    result = {} if is_object else []
    index = _skip_space(text, index + 1)
    if text[index : index + 1] == closing:
        return result, index + 1
    while True:
        if is_object:
            key, index = _JSON_DECODER.raw_decode(text, index)
            index = _skip_space(text, index)
            if not isinstance(key, str) or text[index : index + 1] != ":":
                raise json.JSONDecodeError("chave invalida", text, index)
            index = _skip_space(text, index + 1)
        # As trajetorias sao quase todo o volume: ponto a ponto, onde quer que
        # o bloco esteja no envelope.
        child_depth = 2 if is_object and key == "trajectories_2d" else depth - 1
        value, index = _decode_nested(text, index, child_depth, pace)
        pace()
        if is_object:
            result[key] = value
        else:
            result.append(value)
        index = _skip_space(text, index)
        separator = text[index : index + 1]
        if separator == closing:
            return result, index + 1
        if separator != ",":
            raise json.JSONDecodeError("separador esperado", text, index)
        index = _skip_space(text, index + 1)


def _iter_lines(response):
    """Linhas da resposta, lidas em blocos e com pausas para o desenho.

    O ``readline`` do ``http.client`` percorre a linha do resultado final
    (dezenas de MB) sem folga para a thread do Arcade.
    """

    read = getattr(response, "read1", None)
    if read is None:
        yield from response
        return
    pace = _Pacer()
    parts: list[bytes] = []
    while block := read(65536):
        start = 0
        while (end := block.find(b"\n", start)) >= 0:
            parts.append(block[start : end + 1])
            yield b"".join(parts)
            parts = []
            start = end + 1
        parts.append(block[start:])
        pace()
    if any(parts):
        yield b"".join(parts)


def _iter_sse(response):
    """Itere ``(event, data)`` de um fluxo SSE; ``data`` e o JSON decodificado.

    Um evento termina numa linha em branco; acumula ``event:`` e ``data:`` ate
    la. So emite eventos cujo ``data`` e JSON valido.
    """

    event = "message"
    data_lines: list[str] = []
    for raw in _iter_lines(response):
        line = raw.decode("utf-8").rstrip("\n").rstrip("\r")
        if line == "":
            if data_lines:
                payload = "\n".join(data_lines)
                try:
                    value = _loads_responsive(payload)
                except ValueError:
                    pass
                else:
                    yield event, value
                    # Os pontos acumulados ao vivo duram ate o fim da tela:
                    # congela-los evita coletas do GC cada vez mais longas.
                    gc.freeze()
            event = "message"
            data_lines = []
            continue
        if line.startswith("event:"):
            event = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].strip())


def fetch_championship_standings(request: dict, base_url: str = BASE_URL) -> dict:
    """Tabela do campeonato calculada pelo backend para as etapas enviadas."""

    return _post("/championship/standings", request, base_url)


def save_race(race: dict, name: str | None = None, base_url: str = BASE_URL) -> dict:
    """Grave uma corrida avulsa (``POST /simulation/saved``); sem nome, o backend escolhe."""

    payload: dict = {"race": race}
    if name:
        payload["name"] = name
    return _post("/simulation/saved", payload, base_url, timeout=SAVE_TIMEOUT_S)


def rename_saved_race(race_id: str, name: str, base_url: str = BASE_URL) -> dict:
    return _post(f"/simulation/saved/{race_id}", {"name": name}, base_url, method="PATCH")


def delete_saved_race(race_id: str, base_url: str = BASE_URL) -> dict:
    return _post(f"/simulation/saved/{race_id}", {}, base_url, method="DELETE")


def rename_saved_tournament(tournament_id: str, name: str, base_url: str = BASE_URL) -> dict:
    return _post(f"/tournaments/{tournament_id}", {"name": name}, base_url, method="PATCH")


def delete_saved_tournament(tournament_id: str, base_url: str = BASE_URL) -> dict:
    return _post(f"/tournaments/{tournament_id}", {}, base_url, method="DELETE")


def save_tournament(payload: dict, base_url: str = BASE_URL) -> dict:
    """Salve um torneio ja simulado (``POST /tournaments``); devolve o resumo."""

    return _post("/tournaments", payload, base_url, timeout=SAVE_TIMEOUT_S)


def fetch_saved_tournaments(
    base_url: str = BASE_URL, *, offset: int = 0, limit: int | None = None
) -> dict:
    """Uma pagina dos torneios salvos, do mais recente ao mais antigo."""

    try:
        return _get(
            f"/tournaments{_page_query(offset, limit)}",
            base_url,
            timeout=LOAD_TIMEOUT_S,
        )
    except urllib.error.HTTPError as error:
        raise BackendError(error.code, _error_detail(error)) from error


def fetch_saved_tournament(tournament_id: str, base_url: str = BASE_URL) -> dict:
    """Registro completo de um torneio salvo, com as corridas de cada etapa."""

    try:
        return _get(f"/tournaments/{tournament_id}", base_url, timeout=LOAD_TIMEOUT_S)
    except urllib.error.HTTPError as error:
        raise BackendError(error.code, _error_detail(error)) from error


def restore_tournament_grid(tournament_id: str, base_url: str = BASE_URL) -> dict:
    """Torne o grid congelado do torneio o grid atual, antes de reexecuta-lo."""

    return _post(f"/tournaments/{tournament_id}/restore-grid", {}, base_url)
