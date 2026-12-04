"""Tela de carregamento enquanto o backend simula as etapas do plano.

A esquerda destaca um piloto (com a posicao de largada, fixa) sobre um
carrossel com o grid; a direita, a etapa em foco (voltas, sessao, clima e
tracado) com setas para as demais etapas; embaixo o status da simulacao, o
botao de assistir e o de abortar.

Os retratos vem do OpenF1 (ver ``driver_photos``); sem retrato, sem rede ou sem
``photo_loader``, fica a silhueta generica baixada junto (ou, sem o arquivo, uma
desenhada por codigo). A simulacao roda numa thread; a
tela so le a fila de resultados em ``on_update``, na thread do Arcade.

Todo o layout usa o canvas de design de 1280x720 (o mesmo de ``grid_view.py``).
Formas saem pela camera do canvas, que escala e centraliza na janela; textos
saem por ``_draw_label``, que os rasteriza na escala da janela para ficarem
nitidos. Os ponteiros chegam em unidades da janela e sao convertidos antes de
qualquer teste de area.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from typing import Any

import arcade
from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat

from frontend.arcade import driver_photos, track_client
from frontend.arcade.button_text import fit_button_text
from frontend.arcade.canvas_fit import CanvasFit, make_canvas_camera
from frontend.arcade.configuration_state import PlannedRace, SimulationPlan
from frontend.arcade.country_flags import flag_for
from frontend.arcade.drawing import draw_rounded_panel
from frontend.arcade.menu_decor import (
    draw_icon,
    draw_preview_background,
    draw_shadow,
    draw_sharp_image,
    draw_slash,
)
from frontend.arcade.race_launcher import (
    LaunchCancelled,
    LaunchedRace,
    LaunchOutcome,
    LaunchProgress,
)
from frontend.arcade.screen_chrome import content_fit, draw_card, draw_header
from frontend.arcade.theme import (
    ACCENT_COLOR,
    ERROR_COLOR,
    MENU_BACKGROUND_COLOR,
    PANEL_BORDER_COLOR,
    PREVIEW_BACKGROUND_COLOR,
    PRIMARY_TEXT_COLOR,
    SECONDARY_TEXT_COLOR,
    WEATHER_TIMELINE_COLORS,
)
from frontend.arcade.tournament_session import TournamentSession
from frontend.arcade.track_map import TrackMap

# Canvas de design: todo o layout usa estas medidas fixas, e a janela so recebe
# a escala uniforme de CanvasFit. E a mesma referencia das outras telas.
DESIGN_WIDTH = 1280
DESIGN_HEIGHT = 720
_WEATHER_FALLBACK_COLOR = (90, 90, 90)
_BUTTON_BG = (27, 31, 41)
_BUTTON_HOVER = (45, 52, 66)
_PRIMARY_BG = (222, 8, 30)
_PRIMARY_HOVER = (250, 35, 55)
_CARD_BG = (16, 19, 26)
_TILE_BG = (27, 31, 41)
_SELECTED_BG = (62, 20, 28)
_TRACK_BG = (30, 35, 45)
# Pilotos por pagina do carrossel.
_CAROUSEL_SIZE = 5
# Segundos sem interacao ate o destaque passar ao piloto seguinte.
_AUTO_STEP_S = 4.0
# Duracao da transicao entre pilotos e paginas do carrossel, e quanto o piloto
# novo desliza (unidades de design) enquanto aparece.
_FADE_S = 0.45
_SLIDE = 28
# Titillium Web (licenca OFL, ao lado do arquivo): a familia que a Formula 1
# usou antes da fonte propria, que e proprietaria e nao pode ser distribuida.
# A regular so existe para o Arcade achar a familia: ele resolve o nome sem peso
# e, sem esse arquivo, troca pela fonte padrao antes de pedir a negrito-italico.
_NUMBER_FONT_FILES = tuple(
    Path(__file__).parent / "assets" / "fonts" / f"TitilliumWeb-{style}.ttf"
    for style in ("Regular", "BoldItalic")
)
_NUMBER_FONT = "Titillium Web"


def progress_text(progress: LaunchProgress) -> str:
    """Frase de status: a da etapa com a volta em curso, ou a do passo."""

    if progress.stage_index and progress.lap:
        return (
            f"Simulando etapa {progress.stage_index} de {progress.total_stages} - "
            f"{progress.stage_name}. Volta {progress.lap} de {progress.laps}."
        )
    if progress.stage_index:
        return (
            f"Simulando etapa {progress.stage_index} de {progress.total_stages} - "
            f"{progress.stage_name}. Iniciando a corrida…"
        )
    return progress.message


def progress_fraction(progress: LaunchProgress) -> float:
    """Fracao 0-1 do plano todo: etapas concluidas mais a volta em curso.

    Sem etapa informada (passo de preparo), vale 0. A volta conta so como
    fracao da etapa; a barra nunca passa de 1.
    """

    if progress.total_stages <= 0:
        return 0.0
    finished = max(progress.stage_index - 1, 0)
    lap_part = 0.0
    if progress.stage_index and progress.laps > 0:
        lap_part = min(progress.lap / progress.laps, 1.0)
    return min((finished + lap_part) / progress.total_stages, 1.0)


def next_index(current: int, step: int, count: int) -> int:
    """Etapa vizinha no carrossel, voltando ao inicio ou ao fim."""

    return (current + step) % count


def short_name(name: str) -> str:
    """"Lando Norris" vira "L. Norris"; nome de uma palavra fica como esta."""

    first, _, rest = name.strip().partition(" ")
    return f"{first[0]}. {rest.split()[-1]}" if rest else first


def fade_progress(elapsed: float) -> float:
    """0 no inicio e 1 no fim da transicao, com partida e chegada suaves."""

    t = min(max(elapsed / _FADE_S, 0.0), 1.0)
    return t * t * (3 - 2 * t)


def stage_state(finished: bool, buffer: Mapping[str, Any] | None) -> str:
    """Estado de uma etapa para as setas: ``"done"``, ``"running"`` ou ``"missing"``.

    "running" vale com metadados ou com alguma fatia de trajetoria, porque a view
    ao vivo so abre com as duas coisas. Sem nada no buffer, a etapa ainda nao
    comecou (ou o backend ainda nao a alcancou).
    """

    if finished:
        return "done"
    if buffer is not None and (buffer["meta"] is not None or buffer["chunks"]):
        return "running"
    return "missing"


class SimulationLoadingView(arcade.View):
    """Acompanha ``runner(plan, progress, cancelled)`` e leva ao resultado."""

    def __init__(
        self,
        plan: SimulationPlan,
        runner: Callable[..., LaunchOutcome],
        return_view: arcade.View | None,
        on_done: Callable[[LaunchOutcome], None],
        grid_loader: Callable[[], Any] = track_client.fetch_current_grid,
        track_loader: Callable[[str], dict] = track_client.fetch_track,
        on_live_start: Callable[..., Any] | None = None,
        photo_loader: Callable[[list[str]], Mapping[str, Any]] | None = None,
        logo_loader: Callable[[list[str]], Mapping[str, Any]] | None = None,
    ) -> None:
        """``return_view`` precisa aceitar ``show_message(texto, cor)``; e a
        tela da configuracao, para onde o botao de abortar volta.

        ``on_live_start(meta, first_chunk, track_payload, live_poll,
        on_abort_live, navigator=..., stage_index=...)`` (Opcao A), quando dado,
        e chamado na thread do Arcade quando uma etapa tem metadados e a primeira
        fatia de trajetoria. Deve montar e exibir a visualizacao ao vivo da etapa
        e devolve-la (um objeto com ``apply_live_chunk``, ``finish_stage`` e
        ``finish_run``). ``navigator`` e esta tela, que troca de etapa pelas setas.
        Sem ele, a tela espera o ``done`` e abre normal.

        Quando o usuario troca de etapa durante a corrida, a janela passa a ser
        uma ``TrackView`` dessa etapa (reproducao se ela ja terminou, ao vivo se
        ainda calcula). Esta tela continua drenando a fila enquanto isso.
        """

        super().__init__()
        for font_file in _NUMBER_FONT_FILES:
            arcade.load_font(font_file)
        self._idle_s = 0.0  # tempo desde a ultima troca de piloto
        # Transicoes: o que esta na tela, o que esta saindo e ha quanto tempo.
        self._shown_driver: int | None = None
        self._previous_driver: int | None = None
        self._driver_fade_s = _FADE_S
        self._shown_page: int | None = None
        self._page_fade_s = _FADE_S
        self._plan = plan
        self._runner = runner
        self._return_view = return_view
        self._on_done = on_done
        self._grid_loader = grid_loader
        self._track_loader = track_loader
        self._on_live_start = on_live_start
        # Sem loader nao ha acesso a rede (padrao, usado pelos testes).
        self._photo_loader = photo_loader
        self._photos: dict[str, Any] = {}  # por nome do piloto
        self._logo_loader = logo_loader
        self._logos: dict[str, Any] = {}  # arquivo, por nome da equipe
        self._logo_textures: dict[tuple, arcade.Texture | None] = {}
        # Retratos ja recortados, por (arquivo, lado em pixels).
        self._portraits: dict[tuple, arcade.Texture | None] = {}
        # Visualizacao ao vivo: NAO abre sozinha; so quando o usuario clica
        # "Assistir ao vivo". Ate la, a trajetoria de cada etapa fica guardada em
        # ``_live_stages`` para ser reproduzida de uma vez ao abrir.
        self._live_view: Any = None
        # Etapa (1-based) que a visualizacao ao vivo acompanha. Ha no maximo uma
        # view ao vivo: ao trocar de etapa, a anterior e descartada.
        self._watched_stage = 1
        # View de etapa atualmente na janela (ao vivo ou reproducao), ou None
        # enquanto a tela de carregamento e a que esta visivel.
        self._stage_view: Any = None
        # Buffers por etapa: ``meta`` (metadados da pista, ``track_space_2d`` etc.) e
        # ``chunks`` (fatias de trajetoria, cumulativas por deltas). As fatias ficam
        # guardadas mesmo depois de aplicadas, para recriar a view ao vivo ao voltar
        # a etapa. ``RacePlayback`` nao altera as fatias recebidas.
        self._live_stages: dict[int, dict[str, Any]] = {}
        # Corrida completa de cada etapa concluida (``on_stage_done``), para as
        # reproducoes. O resultado do plano inteiro chega em ``_outcome`` e o
        # torneio, montado uma vez, em ``_tournament``.
        self._launched: dict[int, LaunchedRace] = {}
        self._outcome: LaunchOutcome | None = None
        self._tournament: TournamentSession | None = None
        # Geometria bruta por circuito (buscada uma vez) e prévias ajustadas
        # a area do canvas de design. A area nunca muda com a janela, entao a
        # previa so e refeita quando o circuito ou a area mudam.
        self._track_payloads: dict[str, dict] = {}
        self._track_errors: dict[str, str] = {}
        self._previews: dict[tuple, TrackMap] = {}
        self._results: SimpleQueue[tuple[str, object]] = SimpleQueue()
        self._cancel = Event()
        self._started = False
        self._grid: list[dict] = []
        self._grid_loaded = False
        self._driver_index = 0  # piloto em destaque (indice no grid)
        self._progress = LaunchProgress("Preparando a simulação…")
        self._error: str | None = None
        self._race_index = 0
        self._hover: str | None = None
        self._texts: dict[str, arcade.Text] = {}
        # Tamanho de design de cada texto (fonte em unidades do canvas). A fonte
        # real do texto e esse valor vezes a escala da janela, aplicada em _draw_label.
        self._label_sizes: dict[arcade.Text, float] = {}
        # Largura de quebra de linha de design dos textos que quebram (multilinha).
        self._label_widths: dict[arcade.Text, float] = {}

    # -- trabalho em segundo plano ---------------------------------------------

    def on_show_view(self) -> None:
        arcade.set_background_color(MENU_BACKGROUND_COLOR)
        if not self._started:
            self._started = True
            self._start_workers()

    def _start_workers(self) -> None:
        def load_grid() -> None:
            try:
                payload = self._grid_loader()
            except (RuntimeError, OSError, ValueError):
                payload = None
            self._results.put(("grid", payload))
            # Na mesma thread, depois do grid: a tela ja aparece com os nomes.
            if not isinstance(payload, dict):
                return
            entries = payload.get("grid", [])
            if self._logo_loader is not None:
                teams = [str(e.get("team_name", "")) for e in entries]
                self._results.put(("logos", self._logo_loader(teams)))
            if self._photo_loader is not None:
                names = [str(e.get("driver_name", "")) for e in entries]
                self._results.put(("photos", self._photo_loader(names)))

        def run() -> None:
            def progress(item: object) -> None:
                if not isinstance(item, LaunchProgress):
                    item = LaunchProgress(str(item))
                self._results.put(("progress", item))

            def trajectory(chunk: dict) -> None:
                # So faz sentido com a visualizacao ao vivo habilitada; a fila
                # garante que a view seja tocada na thread do Arcade.
                if self._on_live_start is not None:
                    self._results.put(("trajectory", chunk))

            def meta(payload: dict) -> None:
                if self._on_live_start is not None:
                    self._results.put(("meta", payload))

            def stage_done(number: int, launched: LaunchedRace) -> None:
                self._results.put(("stage_done", (number, launched)))

            try:
                outcome = self._runner(
                    self._plan,
                    progress,
                    self._cancel.is_set,
                    trajectory,
                    meta,
                    stage_done,
                )
            except LaunchCancelled:
                self._results.put(("cancelled", None))
                return
            except (RuntimeError, OSError, ValueError, KeyError) as error:
                # BackendError e RuntimeError; URLError e OSError.
                self._results.put(("error", str(error)))
                return
            self._results.put(("done", outcome))

        def load_tracks() -> None:
            for circuit_id in dict.fromkeys(race.circuit_id for race in self._plan.races):
                try:
                    payload = self._track_loader(circuit_id)
                except (RuntimeError, OSError, ValueError, KeyError) as error:
                    self._results.put(("track", (circuit_id, False, str(error))))
                else:
                    self._results.put(("track", (circuit_id, True, payload)))

        Thread(target=load_grid, name="loading-grid", daemon=True).start()
        Thread(target=load_tracks, name="loading-tracks", daemon=True).start()
        Thread(target=run, name="simulation-launcher", daemon=True).start()

    def on_update(self, delta_time: float) -> None:
        self._pump()
        self._idle_s += delta_time
        self._driver_fade_s = min(self._driver_fade_s + delta_time, _FADE_S)
        self._page_fade_s = min(self._page_fade_s + delta_time, _FADE_S)
        if self._idle_s >= _AUTO_STEP_S:
            self._step_driver(1)

    def _pump(self) -> None:
        """Drene a fila de eventos do backend e despache cada um.

        Chamado pelo ``on_update`` desta tela e, depois que uma view de etapa
        assume a janela, pelo ``on_update`` dela (via ``live_poll``): a tela de
        carregamento deixa de receber ``on_update``, mas os workers continuam
        enfileirando chunks, fins de etapa e o ``done`` aqui.
        """

        while True:
            try:
                kind, payload = self._results.get_nowait()
            except Empty:
                return
            if kind == "grid":
                self._grid_loaded = True
                entries = payload.get("grid", []) if isinstance(payload, dict) else []
                self._grid = list(entries)
            elif kind == "photos":
                self._photos = dict(payload)  # type: ignore[arg-type]
            elif kind == "logos":
                self._logos = dict(payload)  # type: ignore[arg-type]
            elif kind == "track":
                circuit_id, ok, value = payload  # type: ignore[misc]
                if ok:
                    self._track_payloads[circuit_id] = value  # type: ignore[assignment]
                else:
                    self._track_errors[circuit_id] = str(value)
            elif kind == "progress":
                self._progress = payload  # type: ignore[assignment]
                # Ao vivo: alimenta o contador de voltas calculadas na TrackView.
                if self._live_view is not None and isinstance(payload, LaunchProgress):
                    if payload.lap and payload.laps:
                        self._live_view.set_live_progress(payload.lap, payload.laps)
            elif kind == "meta":
                self._handle_meta(payload)  # type: ignore[arg-type]
            elif kind == "trajectory":
                self._handle_trajectory(payload)  # type: ignore[arg-type]
            elif kind == "error":
                self._error = str(payload)
                self._progress = LaunchProgress(
                    f"Não foi possível simular: {payload}"
                )
                # Com a visualizacao ao vivo ja aberta, a tela de loading nao
                # esta visivel: sem isto a TrackView ao vivo ficaria em
                # "Calculando..." para sempre. Volta a configuracao com o erro.
                if self._live_view is not None:
                    self._return_to_form(
                        f"Não foi possível simular: {payload}", ERROR_COLOR
                    )
                    return
            elif kind == "cancelled":
                self._return_to_form("Simulação cancelada.", SECONDARY_TEXT_COLOR)
                return
            elif kind == "stage_done":
                number, launched = payload  # type: ignore[misc]
                self._handle_stage_done(number, launched)
            elif kind == "done":
                # Com uma etapa na janela (ao vivo ou reproducao), ela recebe o
                # resultado do plano no lugar; senao, abre a tela de resultados.
                self._finish_run(payload)  # type: ignore[arg-type]
                return

    def _handle_trajectory(self, chunk: Mapping[str, Any]) -> None:
        """Guarde a fatia na etapa dela; se a view ao vivo a acompanha, aplique-a.

        Toda fatia entra no buffer da etapa, mesmo quando ja foi aplicada, porque
        ao trocar de etapa a view ao vivo e recriada a partir dele (ver
        ``_build_live_view``). A view ao vivo so existe para a etapa em foco.
        """

        if self._on_live_start is None or not chunk:
            return
        stage = int(chunk.get("__stage__", 1))
        series = {key: value for key, value in chunk.items() if key != "__stage__"}
        self._stage_buffer(stage)["chunks"].append(series)
        if self._live_view is not None and stage == self._watched_stage:
            self._live_view.apply_live_chunk(series)

    def _handle_meta(self, payload: Mapping[str, Any]) -> None:
        """Guarde os metadados da etapa indicada em ``__stage__`` (padrao 1)."""

        stage = int(payload.get("__stage__", 1))
        meta = {key: value for key, value in payload.items() if key != "__stage__"}
        self._stage_buffer(stage)["meta"] = meta

    def _stage_buffer(self, stage: int) -> dict[str, Any]:
        """Buffer de metadados e trajetoria da etapa ``stage``, criado sob demanda."""

        return self._live_stages.setdefault(stage, {"meta": None, "chunks": []})

    def _watchable(self, stage: int) -> bool:
        """Se a etapa ``stage`` tem metadados, fatias e a geometria da pista."""

        if self._on_live_start is None:
            return False
        buffer = self._live_stages.get(stage)
        if buffer is None or buffer["meta"] is None or not buffer["chunks"]:
            return False
        circuit = self._plan.races[stage - 1].circuit_id
        return self._track_payloads.get(circuit) is not None

    def _can_watch(self) -> bool:
        """Se o botao "Assistir ao vivo" da tela de carregamento vale agora."""

        return self._live_view is None and self._watchable(self._watched_stage)

    def _open_live_view(self) -> None:
        """Abra a visualizacao ao vivo da etapa em foco (botao "Assistir ao vivo")."""

        if self._can_watch():
            self._build_live_view(self._watched_stage)

    def _build_live_view(self, stage: int) -> None:
        """Monte a visualizacao ao vivo da etapa ``stage`` a partir do buffer dela.

        ``on_live_start`` abre e exibe a view com o ``meta`` e a primeira fatia; as
        demais fatias do buffer sao reproduzidas de uma vez, para chegar ao
        instante atual do calculo. Depois disso, cada chunk novo chega por
        ``_handle_trajectory``. Esta view substitui qualquer view ao vivo anterior.
        """

        buffer = self._live_stages[stage]
        circuit = self._plan.races[stage - 1].circuit_id
        track_payload = self._track_payloads[circuit]
        first, rest = buffer["chunks"][0], buffer["chunks"][1:]
        view = self._on_live_start(
            buffer["meta"],
            first,
            track_payload,
            self._pump,
            self.abort_live,
            navigator=self,
            stage_index=stage,
        )
        for chunk in rest:
            view.apply_live_chunk(chunk)
        self._live_view = view
        self._stage_view = view
        self._watched_stage = stage
        self._give_outcome(view)

    def abort_live(self) -> None:
        """Aborte o calculo a partir da visualizacao ao vivo e volte a config.

        A tela de loading ja nao esta visivel (a TrackView ao vivo a substituiu),
        mas o ``Event`` de cancelamento continua observado pelo worker/SSE:
        seta-lo interrompe o backend. Em seguida volta para a configuracao.
        """

        self._cancel.set()
        self._return_to_form("Simulação abortada.", SECONDARY_TEXT_COLOR)

    # -- etapas durante a corrida -----------------------------------------------
    #
    # Esta tela e o ``StageNavigator`` das views de etapa (ver track_view.py): diz
    # o estado de cada etapa e troca a janela quando o usuario usa as setas. As
    # views nunca leem os buffers diretamente.

    def _handle_stage_done(self, number: int, launched: LaunchedRace) -> None:
        """Etapa ``number`` terminou. Se a view ao vivo a acompanhava, ela vira replay.

        A view recebe a corrida completa da etapa e deixa de ser alimentada, pois
        nao ha mais fatias dela. Continua na janela, agora como reproducao.
        """

        self._launched[number] = launched
        if self._live_view is not None and self._watched_stage == number:
            view, self._live_view = self._live_view, None
            view.finish_stage(launched.race)

    def _finish_run(self, outcome: LaunchOutcome) -> None:
        """O plano inteiro terminou: entregue o resultado a view que esta na janela.

        Sem view de etapa na janela, o resultado segue pelo ``on_done``, como antes.
        """

        self._outcome = outcome
        if self._stage_view is None:
            self._on_done(outcome)
            return
        self._give_outcome(self._stage_view)

    def _give_outcome(self, view: Any) -> None:
        """Entregue o resultado do plano a uma view de etapa, se ele ja existir.

        O torneio (``TournamentSession``) e montado uma unica vez e reaproveitado
        pelas demais views. Se o backend mandar uma corrida sem classificacao, o
        torneio nao se monta: "Resultados" fica indisponivel, sem derrubar a tela.
        """

        outcome = self._outcome
        if outcome is None:
            return
        if self._tournament is None:
            try:
                self._tournament = TournamentSession(
                    outcome.races,
                    outcome.rules,
                    (outcome.grid_note, *outcome.warnings),
                    outcome.tournament_seed,
                )
            except (KeyError, TypeError, ValueError):
                return
        view.finish_run(outcome, self._tournament)

    def _show_stage(self, number: int) -> None:
        """Troque a janela pela etapa ``number`` (pedido das setas).

        Etapa concluida vira reproducao completa, sem alimentacao. Etapa em curso
        abre a view ao vivo a partir do buffer dela. Etapa sem dados nao troca nada.
        """

        status = self.stage_status(number)
        if status == "done":
            from frontend.arcade.track_view import TrackView

            self._live_view = None
            launched = self._launched[number]
            view = TrackView(
                launched.track,
                launched.race,
                notices=(),
                live=False,
                live_poll=self._pump,
                on_abort_live=self.abort_live,
                navigator=self,
                stage_index=number,
            )
            self._stage_view = view
            self._give_outcome(view)
            self.window.show_view(view)
        elif status == "running" and self._watchable(number):
            self._build_live_view(number)

    # -- StageNavigator (ver frontend.arcade.track_view.StageNavigator) ---------

    @property
    def total_stages(self) -> int:
        return len(self._plan.races)

    def stage_status(self, number: int) -> str:
        """``"done"``, ``"running"`` (ja tem dados) ou ``"missing"`` para a etapa."""

        return stage_state(number in self._launched, self._live_stages.get(number))

    def planned_of(self, number: int) -> PlannedRace:
        return self._plan.races[number - 1]

    def go_to(self, number: int) -> None:
        self._show_stage(number)

    # -- acoes -------------------------------------------------------------------

    def abort(self) -> None:
        """Solicite o cancelamento e volte a configuracao."""

        if self._error is not None:
            self._return_to_form(f"Não foi possível simular: {self._error}", ERROR_COLOR)
        else:
            self._cancel.set()
            self._progress = LaunchProgress("Cancelando simulação…")

    def _return_to_form(self, message: str, color) -> None:
        if self._return_view is not None:
            self._return_view.show_message(message, color)
            # Abortar age no press: o release do mesmo clique cairia na tela de
            # volta, sobre o botao que inicia a simulacao.
            ignore = getattr(self._return_view, "ignore_pending_release", None)
            if ignore is not None:
                ignore()
            self.window.show_view(self._return_view)

    # -- canvas de design ----------------------------------------------------------

    def _canvas_fit(self) -> CanvasFit:
        """Mapeamento atual entre o canvas de design e a janela.

        Recalculado a cada chamada, e so aritmetica: assim um redimensionamento
        nunca deixa uma escala antiga para o proximo evento de mouse ou quadro.
        """

        return content_fit(self.window.get_size())

    def _canvas_camera(self) -> arcade.Camera2D:
        """Camera que desenha formas em unidades de design, escaladas e centralizadas."""

        return make_canvas_camera(self._canvas_fit(), self.window)

    def _logical_pointer(self, x: float, y: float) -> tuple[float, float]:
        """Converte o ponteiro (unidades da janela) para unidades de design."""

        return self._canvas_fit().to_logical(x, y)

    # -- geometria ---------------------------------------------------------------

    def _rects(self) -> dict[str, tuple[float, float, float, float]]:
        return {
            "driver": (40, 130, 620, 480),
            "race": (680, 130, 560, 480),
            "driver_prev": (54, 188, 30, 54),
            "driver_next": (616, 188, 30, 54),
            "prev": (1100, 566, 34, 30),
            "next": (1188, 566, 34, 30),
            "abort": (1020, 50, 220, 46),
            # Botao "Assistir ao vivo", a esquerda do abortar.
            "watch": (806, 50, 200, 46),
        }

    def _page_start(self) -> int:
        return self._driver_index - self._driver_index % _CAROUSEL_SIZE

    def _tile_rects(self) -> list[tuple[int, tuple[float, float, float, float]]]:
        """(indice no grid, area) de cada piloto da pagina atual do carrossel."""

        start = self._page_start()
        count = min(_CAROUSEL_SIZE, len(self._grid) - start)
        return [(start + n, (94 + n * 104, 162, 96, 108)) for n in range(count)]

    def _step_driver(self, step: int) -> None:
        self._idle_s = 0.0
        if self._grid:
            self._driver_index = next_index(self._driver_index, step, len(self._grid))

    # -- eventos -----------------------------------------------------------------

    def on_mouse_motion(self, x: int, y: int, dx: int, dy: int) -> None:
        x, y = self._logical_pointer(x, y)
        rects = self._rects()
        self._hover = next(
            (
                key
                for key in (
                    "watch", "abort", "prev", "next", "driver_prev", "driver_next"
                )
                if _inside(x, y, rects[key])
            ),
            None,
        )

    def on_mouse_scroll(self, x: int, y: int, scroll_x: int, scroll_y: int) -> None:
        """Roda do mouse sobre o cartao do piloto passa de um em um."""

        x, y = self._logical_pointer(x, y)
        if scroll_y and _inside(x, y, self._rects()["driver"]):
            self._step_driver(-1 if scroll_y > 0 else 1)

    def on_mouse_press(self, x: int, y: int, button: int, modifiers: int) -> None:
        x, y = self._logical_pointer(x, y)
        if button != arcade.MOUSE_BUTTON_LEFT:
            return
        rects = self._rects()
        if self._can_watch() and _inside(x, y, rects["watch"]):
            self._open_live_view()
            return
        if _inside(x, y, rects["abort"]):
            self.abort()
            return
        for index, rect in self._tile_rects():
            if _inside(x, y, rect):
                self._driver_index = index
                self._idle_s = 0.0
                return
        if _inside(x, y, rects["driver_prev"]):
            self._step_driver(-1)
        elif _inside(x, y, rects["driver_next"]):
            self._step_driver(1)
        elif len(self._plan.races) > 1:
            if _inside(x, y, rects["prev"]):
                self._step_race(-1)
            elif _inside(x, y, rects["next"]):
                self._step_race(1)

    def on_key_press(self, symbol: int, modifiers: int) -> None:
        if symbol == arcade.key.LEFT:
            self._step_race(-1)
        elif symbol == arcade.key.RIGHT:
            self._step_race(1)

    def _step_race(self, step: int) -> None:
        self._race_index = next_index(self._race_index, step, len(self._plan.races))

    # -- textos ------------------------------------------------------------------
    #
    # Formas usam a camera de design. Textos sao rasterizados pela camera padrao
    # da janela (escalar glifos pela camera de design os deixaria borrados). Por
    # isso a posicao e o tamanho dos textos ficam em unidades de design, e
    # _draw_label os converte na hora de desenhar. Mesmo padrao de grid_view.py.

    def _text(
        self,
        key: str,
        value: str,
        color,
        size: float = 12,
        *,
        width: float | None = None,
        **style,
    ) -> arcade.Text:
        """Texto reutilizado entre quadros, sem posicao: ela vem em _draw_label.

        ``size`` e o tamanho de design. ``width`` e a largura de quebra de linha
        em unidades de design; sem ela o texto nao quebra.
        """

        text = self._texts.get(key)
        if text is None:
            # pyglet exige largura para texto multilinha, mesmo na criacao. A largura
            # de design vale aqui; _apply_label_size a converte para a janela depois.
            if width is not None:
                style.setdefault("width", int(width))
            text = arcade.Text(value, 0, 0, color, size, **style)
            self._texts[key] = text
        if text.text != value:
            text.text = value
        if text.color != color:
            text.color = color
        self._label_sizes[text] = size
        if width is not None:
            self._label_widths[text] = width
        return text

    def _draw_text(
        self,
        key: str,
        value: str,
        x: float,
        y: float,
        color,
        size: float = 12,
        *,
        width: float | None = None,
        **style,
    ) -> None:
        """Desenha um texto em (x, y) de design, sem precisar guardar o objeto."""

        text = self._text(key, value, color, size, width=width, **style)
        self._draw_label(text, x, y)

    def _apply_label_size(self, text: arcade.Text) -> None:
        """Aplica ao texto o tamanho de design na escala atual da janela.

        A largura de quebra tambem e convertida, pois pyglet a mede em pixels.
        Fonte e largura so sao trocadas quando mudam, porque cada troca refaz o
        layout do texto.
        """

        fit = self._canvas_fit()
        target = self._label_sizes[text] * fit.scale
        if abs(text.font_size - target) > 1e-6:
            text.font_size = target
        wrap = self._label_widths.get(text)
        if wrap is not None:
            target_width = int(wrap * fit.scale)
            if text.width is None or abs(text.width - target_width) > 1e-6:
                text.width = target_width

    def _fit_label(self, text: arcade.Text, max_width: float, base_size: float) -> None:
        """Reduz a fonte de ``text`` para caber em ``max_width`` (unidades de design).

        Mesmo caminho de grid_view.py: ``fit_button_text`` mede em tamanho de design,
        e o tamanho final vira o tamanho de design do texto.
        """

        fit_button_text(text, max_width, base_size)
        self._label_sizes[text] = text.font_size

    def _draw_label(self, text: arcade.Text, x: float, y: float) -> None:
        """Desenha ``text`` em (x, y) de design, rasterizado na escala da janela.

        Um texto desenhado pela camera escalada sairia borrado, entao a posicao
        e o tamanho viram unidades da janela e o desenho usa a camera padrao. Ao
        sair dela, a camera de design e restaurada. As ancoragens do texto
        (anchor_x/anchor_y) continuam valendo.
        """

        self._apply_label_size(text)
        text.x, text.y = self._canvas_fit().to_window(x, y)
        # Ativar uma camera zera a tesoura (scissor) do Arcade. Por isso a tesoura
        # atual e guardada antes e reaplicada dentro da ativacao, e depois restaurada.
        clip = self.window.ctx.scissor
        with self.window.default_camera.activate():
            self.window.ctx.scissor = clip
            text.draw()
        # Sair do bloco restaura a camera do canvas, que tambem zera a tesoura.
        self.window.ctx.scissor = clip

    # -- desenho -----------------------------------------------------------------

    def on_draw(self) -> None:
        self.clear(color=MENU_BACKGROUND_COLOR)
        rects = self._rects()
        title = (
            "Simulando o torneio" if len(self._plan.races) > 1 else "Simulando a corrida"
        )
        # Formas ficam na camera de design; os textos saem por _draw_label, que
        # volta para a camera padrao da janela e depois restaura a de design.
        with self._canvas_camera().activate():
            draw_header(self.window, 30)
            self._draw_text("title", title, 56, 660, PRIMARY_TEXT_COLOR, 26, bold=True)
            self._draw_text(
                "subtitle", self._plan.rules.name, 56, 630, SECONDARY_TEXT_COLOR, 12
            )
            self._draw_driver(rects["driver"])
            self._draw_race(rects["race"])
            self._draw_status(rects)

    def _preview_for(self, circuit_id: str, bounds: tuple) -> tuple[
        TrackMap | None, str | None
    ]:
        """Prévia da pista dentro de ``bounds``, ou o motivo de nao existir."""

        if circuit_id in self._track_errors:
            return None, self._track_errors[circuit_id]
        payload = self._track_payloads.get(circuit_id)
        if payload is None:
            return None, None
        key = (circuit_id, bounds)
        geometry = self._previews.get(key)
        if geometry is None:
            try:
                geometry = TrackMap(payload, bounds, padding=16)
            except ValueError as error:
                return None, str(error)
            self._previews.clear()
            self._previews[key] = geometry
        return geometry, None

    def _draw_track_preview(self, race, x: float, bottom: float, w: float, h: float) -> None:
        """Mesmo desenho da tela de configuracao, com o comprimento da volta."""

        geometry, error = self._preview_for(race.circuit_id, (x, bottom, w, h))
        _rounded(x, bottom, w, h, PREVIEW_BACKGROUND_COLOR, PANEL_BORDER_COLOR, radius=8)
        draw_preview_background(x, bottom, w, h)
        if geometry is None:
            message = error or "Carregando geometria…"
            self._draw_text(
                "preview-message",
                message,
                x + w / 2,
                bottom + h / 2,
                ERROR_COLOR if error else SECONDARY_TEXT_COLOR,
                10,
                anchor_x="center",
                anchor_y="center",
                width=w - 20,
                multiline=True,
            )
            return
        geometry.draw()
        length = f"{geometry.lap_length_m / 1000:.3f}".replace(".", ",")
        draw_icon("gauge", x + 8, bottom - 18, SECONDARY_TEXT_COLOR)
        self._draw_text(
            "preview-length",
            f"Comprimento da volta: {length} km",
            x + 22,
            bottom - 18,
            PRIMARY_TEXT_COLOR,
            11,
            anchor_y="center",
        )

    # -- piloto em destaque ------------------------------------------------------

    def _driver_color(self, index: int) -> tuple:
        """Mesma cor que o carro tera na tela da corrida (ordem do grid)."""

        from frontend.arcade.track_view import _PALETTE

        return _PALETTE[index % len(_PALETTE)]

    def _bust(self, path, side: int) -> arcade.Texture | None:
        """Busto inteiro com ``side`` px; ``None`` se ilegivel."""

        key = (str(path), side, "bust")
        if key not in self._portraits:
            try:
                self._portraits[key] = _bust_texture(path, side)
            except (OSError, ValueError):
                self._portraits[key] = None
        return self._portraits[key]

    def _draw_bust(
        self, name: str, left: float, bottom: float, side: float, alpha: int = 255
    ) -> None:
        """Busto recortado de ``name``, ou a silhueta cinza se nao houver foto."""

        pixels = self._canvas_fit().scale * self.window.get_pixel_ratio()
        size = max(1, round(side * pixels))
        photo = self._photos.get(name)
        texture = self._bust(photo.path, size) if photo else None
        if texture is None:
            generic = driver_photos.media_dir() / driver_photos.SILHOUETTE_FILE
            texture = self._bust(generic, size) if generic.is_file() else None
        if texture is None:
            texture = self._bust(None, size)
        arcade.draw_texture_rect(
            texture, arcade.LBWH(left, bottom, side, side), alpha=alpha
        )

    def _draw_logo(
        self, team: str, rect, alpha: int = 255, align_left: bool = False
    ) -> bool:
        """Logo da equipe em ``rect``; ``False`` se nao houver.

        Centrado, ou encostado a esquerda com ``align_left``, para que os logos
        estreitos do fundo nao fiquem atras da cabeca.
        """

        path = self._logos.get(team)
        if path is None:
            return False
        left, bottom, width, height = rect
        pixels = self._canvas_fit().scale * self.window.get_pixel_ratio()
        box = (max(1, round(width * pixels)), max(1, round(height * pixels)))
        key = (str(path), box)
        if key not in self._logo_textures:
            try:
                self._logo_textures[key] = _logo_texture(path, box)
            except (OSError, ValueError):
                self._logo_textures[key] = None
        texture = self._logo_textures[key]
        if texture is None:
            return False
        w, h = texture.width / pixels, texture.height / pixels
        x = left if align_left else left + (width - w) / 2
        y = bottom + (height - h) / 2
        arcade.draw_texture_rect(texture, arcade.LBWH(x, y, w, h), alpha=alpha)
        return True

    def _draw_driver(self, rect) -> None:
        left, bottom, w, h = rect
        _rounded(left, bottom, w, h, _CARD_BG, radius=14)
        if not self._grid:
            message = (
                "Sem grid no backend: ele será montado ao iniciar."
                if self._grid_loaded
                else "Carregando o grid…"
            )
            self._draw_text(
                "grid-message",
                message,
                left + w / 2,
                bottom + h / 2,
                SECONDARY_TEXT_COLOR,
                12,
                anchor_x="center",
                anchor_y="center",
            )
            return
        self._driver_index = min(self._driver_index, len(self._grid) - 1)
        entry = self._grid[self._driver_index]
        color = self._driver_color(self._driver_index)
        # O grid ja vem na ordem de largada.
        position = self._driver_index + 1
        name = str(entry.get("driver_name", ""))
        team_name = str(entry.get("team_name", ""))
        if self._driver_index != self._shown_driver:
            if self._shown_driver is not None:
                self._previous_driver = self._shown_driver
                self._driver_fade_s = 0.0
            self._shown_driver = self._driver_index
        progress = fade_progress(self._driver_fade_s)
        slide = (1 - progress) * _SLIDE
        # O anterior some na primeira metade, para os rostos nao se misturarem.
        leaving = max(0.0, 1 - 2 * progress)
        previous = self._previous_driver
        if leaving and previous is not None and previous < len(self._grid):
            old = self._grid[previous]
            self._draw_watermark(str(old.get("team_name", "")), leaving)
            self._draw_bust(
                str(old.get("driver_name", "")), 62, 286, 290, round(255 * leaving)
            )
        alpha = round(255 * progress)
        # Marca d'agua translucida no canto superior esquerdo, atras da cabeca.
        self._draw_watermark(team_name, progress)
        self._draw_bust(name, 62 + slide, 286, 290, alpha)
        if name in self._photos:
            # Credito da fonte, sob a foto.
            self._draw_text(
                "photo-credit",
                self._photos[name].credit,
                207,
                283,
                _faded(SECONDARY_TEXT_COLOR, alpha),
                7.5,
                width=270,
                multiline=True,
                align="center",
                anchor_x="center",
                anchor_y="top",
            )

        info_x, info_w = 336, 300
        if self._draw_logo(team_name, (info_x, 542, 52, 32), alpha):
            text_x = info_x + 62
        else:
            draw_card(info_x, 546, 6, 24, color)
            text_x = info_x + 16
        team = self._text(
            "driver-team",
            str(entry.get("team_name", "")).upper(),
            _faded(PRIMARY_TEXT_COLOR, alpha),
            13,
            bold=True,
            anchor_y="center",
        )
        self._fit_label(team, info_x + info_w - text_x, 13)
        self._draw_label(team, text_x + slide, 558)
        first, _, rest = str(entry.get("driver_name", "")).partition(" ")
        for key, value, y in (("driver-first", first, 500), ("driver-last", rest, 460)):
            text = self._text(
                key, value, _faded(PRIMARY_TEXT_COLOR, alpha), 29, bold=True
            )
            self._fit_label(text, info_w, 29)
            self._draw_label(text, info_x + slide, y)
        arcade.draw_line(info_x, 436, info_x + info_w, 436, PANEL_BORDER_COLOR, 1)
        self._draw_text(
            "driver-position-label",
            "Posição de largada",
            info_x,
            408,
            SECONDARY_TEXT_COLOR,
            13,
        )
        self._draw_text(
            "driver-position",
            f"{position}º",
            info_x + slide,
            336,
            _faded(ACCENT_COLOR, alpha),
            62,
            bold=True,
            italic=True,
            font_name=_NUMBER_FONT,
        )
        self._draw_carousel()

    def _draw_watermark(self, team: str, strength: float) -> None:
        self._draw_logo(
            team, (46, 462, 196, 140), alpha=round(130 * strength), align_left=True
        )

    def _draw_carousel(self) -> None:
        rects = self._rects()
        page = self._page_start()
        if page != self._shown_page:
            if self._shown_page is not None:
                self._page_fade_s = 0.0
            self._shown_page = page
        progress = fade_progress(self._page_fade_s)
        alpha = round(255 * progress)
        slide = (1 - progress) * _SLIDE
        for index, (x, y, w, h) in self._tile_rects():
            entry = self._grid[index]
            selected = index == self._driver_index
            _rounded(
                x, y, w, h,
                _SELECTED_BG if selected else _TILE_BG,
                ACCENT_COLOR if selected else PANEL_BORDER_COLOR,
                radius=10,
            )
            tile_name = str(entry.get("driver_name", ""))
            self._draw_logo(
                str(entry.get("team_name", "")), (x + w - 38 + slide, y + h - 29, 34, 24), alpha
            )
            self._draw_bust(tile_name, x + 2 + slide, y + 29, 72, alpha)
            self._draw_text(
                f"tile-p:{index % _CAROUSEL_SIZE}",
                f"{index + 1}º",
                x + 7 + slide,
                y + h - 15,
                _faded(SECONDARY_TEXT_COLOR, alpha),
                11,
                bold=True,
                italic=True,
                font_name=_NUMBER_FONT,
                anchor_y="center",
            )
            name = self._text(
                f"tile-n:{index % _CAROUSEL_SIZE}",
                short_name(str(entry.get("driver_name", ""))),
                _faded(PRIMARY_TEXT_COLOR, alpha),
                10,
                anchor_x="center",
                anchor_y="center",
            )
            self._fit_label(name, w - 10, 10)
            self._draw_label(name, x + w / 2 + slide, y + 16)
        for key, symbol in (("driver_prev", "‹"), ("driver_next", "›")):
            self._draw_arrow(key, symbol, rects[key])
        pages = (len(self._grid) + _CAROUSEL_SIZE - 1) // _CAROUSEL_SIZE
        current = self._page_start() // _CAROUSEL_SIZE
        left = 350 - (pages - 1) * 9
        for page in range(pages):
            arcade.draw_circle_filled(
                left + page * 18,
                146,
                4,
                ACCENT_COLOR if page == current else _BUTTON_HOVER,
                num_segments=24,
            )

    def _draw_arrow(self, key: str, symbol: str, rect) -> None:
        left, bottom, w, h = rect
        _rounded(
            left, bottom, w, h,
            _BUTTON_HOVER if self._hover == key else _BUTTON_BG,
            radius=8,
        )
        self._draw_text(
            f"arrow-{key}",
            symbol,
            left + w / 2,
            bottom + h / 2,
            PRIMARY_TEXT_COLOR,
            18,
            anchor_x="center",
            anchor_y="center",
        )

    # -- etapa em foco -----------------------------------------------------------

    def _draw_race(self, rect) -> None:
        left, bottom, w, h = rect
        _rounded(left, bottom, w, h, _CARD_BG, radius=14)
        race = self._plan.races[self._race_index]
        config = race.configuration
        session = race.session
        laps = config.laps
        first = session.first_lap if session else 1
        last = session.last_lap if session else laps
        draw_slash(700, 574)
        self._draw_text(
            "race-title", "ETAPA EM FOCO", 724, 584, ACCENT_COLOR, 10, bold=True
        )
        several = len(self._plan.races) > 1
        name = self._text("race-name", race.name, PRIMARY_TEXT_COLOR, 19, bold=True)
        flag = flag_for(race.circuit_id, 22)
        reserved = flag[1] + 12 if flag else 0
        self._fit_label(name, (352 if several else 496) - reserved, 19)
        self._draw_label(name, 724, 558)
        if flag:
            path, flag_w = flag
            draw_sharp_image(
                path, 724 + name.content_width / self._canvas_fit().scale + 12, 556, flag_w, 22
            )

        schedule = config.weather_schedule
        ranges = schedule.ranges()
        weather = ranges[0].weather if len(ranges) == 1 else "variável"
        stats = (
            ("flag", f"{laps} voltas"),
            ("repeat", f"Voltas {first}–{last}"),
            ("sun" if weather == "Seco" else "rain", f"Clima: {weather}"),
        )
        for index, (icon, value) in enumerate(stats):
            x = 708 + index * 174
            draw_icon(icon, x, 522, SECONDARY_TEXT_COLOR)
            self._draw_text(
                f"race-stat:{index}",
                value,
                x + 18,
                522,
                PRIMARY_TEXT_COLOR,
                11,
                anchor_y="center",
            )
            if index:
                arcade.draw_line(x - 20, 506, x - 20, 538, PANEL_BORDER_COLOR, 1)
        # Faixa do clima por volta, da primeira (esquerda) a ultima.
        for weather_range in ranges:
            start = (weather_range.start_lap - 1) / schedule.total_laps * 520
            span = (
                (weather_range.end_lap - weather_range.start_lap + 1)
                / schedule.total_laps
                * 520
            )
            arcade.draw_lbwh_rectangle_filled(
                700 + start,
                492,
                span,
                4,
                WEATHER_TIMELINE_COLORS.get(
                    weather_range.weather, _WEATHER_FALLBACK_COLOR
                ),
            )
        self._draw_track_preview(race, 700, 170, 520, 310)
        if several:
            self._draw_stepper()

    def _draw_stepper(self) -> None:
        rects = self._rects()
        self._draw_text(
            "stepper-count",
            f"{self._race_index + 1} / {len(self._plan.races)}",
            1161,
            581,
            SECONDARY_TEXT_COLOR,
            11,
            anchor_x="center",
            anchor_y="center",
        )
        self._draw_arrow("prev", "‹", rects["prev"])
        self._draw_arrow("next", "›", rects["next"])

    # -- rodape ------------------------------------------------------------------

    def _draw_status(self, rects) -> None:
        failed = self._error is not None
        status_color = ERROR_COLOR if failed else PRIMARY_TEXT_COLOR
        arcade.draw_line(40, 114, 1240, 114, PANEL_BORDER_COLOR, 1)
        draw_icon("flag", 50, 90, status_color)
        self._draw_text(
            "status",
            progress_text(self._progress),
            68,
            90,
            status_color,
            12,
            width=700,
            multiline=True,
            anchor_y="center",
        )
        fraction = progress_fraction(self._progress)
        fill = ERROR_COLOR if failed else ACCENT_COLOR
        draw_card(40, 60, 730, 6, _TRACK_BG)
        if fraction > 0:
            draw_card(40, 60, 730 * fraction, 6, fill)
        arcade.draw_circle_filled(
            40 + 730 * fraction, 63, 8, PRIMARY_TEXT_COLOR, num_segments=48
        )
        self._draw_action(
            "abort",
            rects["abort"],
            "Voltar à configuração" if failed else "Abortar simulação",
            _BUTTON_HOVER if self._hover == "abort" else _BUTTON_BG
            if failed
            else _PRIMARY_HOVER if self._hover == "abort" else _PRIMARY_BG,
            None if failed else "stop",
        )
        self._draw_watch_button(rects)

    def _draw_action(
        self, key: str, rect, label: str, background, icon: str | None,
        color=PRIMARY_TEXT_COLOR,
    ) -> None:
        """Botao do rodape, com o par icone e texto centralizado."""

        left, bottom, w, h = rect
        _rounded(left, bottom, w, h, background, radius=10)
        text = self._text(
            f"{key}-label", label, color, 12, bold=True, anchor_y="center"
        )
        self._fit_label(text, w - (46 if icon else 20), 12)
        self._apply_label_size(text)
        width = text.content_width / self._canvas_fit().scale
        x = left + (w - width - (24 if icon else 0)) / 2
        if icon:
            draw_icon(icon, x + 7, bottom + h / 2, color)
            x += 24
        self._draw_label(text, x, bottom + h / 2)

    def _draw_watch_button(self, rects) -> None:
        """Botao "Assistir ao vivo": leva a visualizacao de fundo sob demanda.

        So aparece com o playback incremental ligado (``_on_live_start``) e sem
        erro. Fica habilitado quando ja ha trajetoria, metadados e geometria
        (``_can_watch``); antes disso, aparece apagado (aguardando as primeiras
        voltas serem calculadas).
        """

        if self._on_live_start is None or self._error is not None:
            return
        ready = self._can_watch()
        self._draw_action(
            "watch",
            rects["watch"],
            "Assistir ao vivo" if ready else "Preparando visualização…",
            _BUTTON_HOVER if ready and self._hover == "watch" else _BUTTON_BG,
            "eye" if ready else None,
            PRIMARY_TEXT_COLOR if ready else SECONDARY_TEXT_COLOR,
        )


def _faded(color: tuple, alpha: int) -> tuple:
    return (*color[:3], alpha)


def _logo_texture(path, box: tuple[int, int]) -> arcade.Texture:
    """Logo ajustado a ``box`` px e adaptado ao fundo escuro da tela.

    Fundo solido (os quatro cantos iguais e quase opacos) vira transparente, as
    sobras sao aparadas. Um desenho quase todo escuro e clareado; os demais ficam
    com as cores originais (o cavalo da Ferrari continua preto no escudo).
    """

    with Image.open(path) as source:
        image = source.convert("RGBA")
    width, height = image.size
    corners = [
        image.getpixel(point)
        for point in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1))
    ]
    corner = corners[0]
    # Tolerancia: em JPEG os cantos do mesmo fundo variam alguns tons.
    solid = all(
        c[3] > 200 and max(abs(a - b) for a, b in zip(c[:3], corner[:3])) < 12
        for c in corners
    )
    # Desenho feito para fundo claro: todo o escuro dele precisa ser clareado.
    for_light_background = solid and min(corner[:3]) > 220
    if solid:
        difference = ImageChops.difference(
            image.convert("RGB"), Image.new("RGB", image.size, corner[:3])
        ).convert("L")
        mask = difference.point(lambda v: 0 if v < 16 else 255)
        image.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
    image = image.crop(image.getbbox())
    # contain tambem amplia: origens pequenas (McLaren) preenchem a area.
    image = ImageOps.contain(image, box, Image.Resampling.LANCZOS)
    # Escuro pelo canal mais claro: vermelho puro tem pouca luminancia, mas
    # aparece bem no fundo e nao deve virar branco.
    red, green, blue = image.convert("RGB").split()
    brightest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    shadows = brightest.point(lambda v: 255 if v < 90 else 0)
    opaque = image.getchannel("A").point(lambda a: 255 if a > 128 else 0)
    # Fracao escura entre os pixels visiveis.
    mostly_dark = ImageStat.Stat(shadows, opaque).mean[0] / 255 >= 0.7
    if not (mostly_dark or for_light_background):
        return arcade.Texture(image, hash=f"logo:{path}:{box}")
    light = Image.new("RGBA", image.size, (232, 235, 242, 255))
    light.putalpha(image.getchannel("A"))
    image.paste(light, mask=shadows)
    return arcade.Texture(image, hash=f"logo:{path}:{box}")


def _silhouette(side: int) -> Image.Image:
    """Cabeca, pescoco e ombros cinza, no enquadramento dos retratos."""

    big = side * 3  # superamostrado, para a borda nao serrilhar
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    gray = (148, 148, 152, 255)

    def box(*fractions: float) -> list[float]:
        return [value * big for value in fractions]

    draw.ellipse(box(0.33, 0.08, 0.67, 0.52), fill=gray)  # cabeca
    draw.rectangle(box(0.40, 0.40, 0.60, 0.66), fill=gray)  # pescoco
    draw.polygon(
        [
            (x * big, y * big)
            for x, y in ((0.40, 0.58), (0.60, 0.58), (0.80, 0.70), (0.20, 0.70))
        ],
        fill=gray,
    )
    draw.rounded_rectangle(box(0.07, 0.66, 0.93, 1.3), radius=big * 0.2, fill=gray)
    return image.resize((side, side), Image.Resampling.LANCZOS)


def _bust_texture(path, side: int) -> arcade.Texture:
    """Retrato (``path`` ``None``: silhueta) com a base esmaecida."""

    if path is None:
        image = _silhouette(side)
    else:
        with Image.open(path) as source:
            image = ImageOps.fit(
                source.convert("RGBA"), (side, side), Image.Resampling.LANCZOS
            )
    fade = max(1, side // 6)
    # linear_gradient vai de 0 (topo) a 255; invertido, some na base.
    ramp = ImageOps.flip(Image.linear_gradient("L")).resize((side, fade))
    alpha = Image.new("L", (side, side), 255)
    alpha.paste(ramp, (0, side - fade))
    image.putalpha(ImageChops.multiply(image.getchannel("A"), alpha))
    return arcade.Texture(image, hash=f"bust:{path}:{side}")


def _rounded(
    left: float,
    bottom: float,
    width: float,
    height: float,
    fill: tuple[int, ...],
    border: tuple[int, ...] = PANEL_BORDER_COLOR,
    *,
    radius: float,
) -> None:
    """Painel de cantos arredondados, o mesmo desenho das outras telas."""

    if min(width, height) >= 12:
        draw_shadow(left, bottom, width, height, radius)
    draw_rounded_panel(left, bottom, width, height, radius, fill, border)


def _inside(x: float, y: float, rect) -> bool:
    left, bottom, width, height = rect
    return left <= x <= left + width and bottom <= y <= bottom + height
