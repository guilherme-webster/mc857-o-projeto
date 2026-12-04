"""Arcade implementation of the MVP's initial ``ParametersView``."""

from __future__ import annotations

import random
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from types import SimpleNamespace

import arcade
from arcade.gui import UIDropdown, UIFlatButton, UIInputText, UIView

from frontend.arcade.button_text import fit_button_text
from frontend.arcade.canvas_fit import (
    MINIMUM_WINDOW_SIZE,
    CanvasFit,
    initial_window_size,
    make_canvas_camera,
    screen_size_in_window_units,
)
from frontend.arcade.clipboard import handle_clipboard_shortcut
from frontend.arcade.configuration_layout import (
    Control,
    build_initial_configuration_layout,
)
from frontend.arcade.configuration_state import (
    PRESET_OPTIONS,
    SCORING_OPTIONS,
    TIEBREAK_OPTIONS,
    WEATHER_MODE_OPTIONS,
    WEATHER_MODE_RANDOM,
    WEATHER_OPTIONS,
    ConfigurationFormData,
    ConfigurationFormError,
    CrashResponseChances,
    IncidentChances,
    MechanicalResponseChances,
    PlannedRace,
    SessionConfiguration,
    SimulationPlan,
    TournamentRules,
    WeatherSchedule,
    automatic_track_order,
    configuration_for_track,
    default_laps_from_track,
    generate_seed,
    parse_optional_seed,
)
from frontend.arcade.drawing import caret_visible
from frontend.arcade.driver_photos import load_driver_photos
from frontend.arcade.menu_decor import (
    draw_backdrop,
    draw_icon,
    draw_preview_background,
    draw_shadow,
    draw_sharp_image,
    draw_slash,
    fill_convex,
    rounded_points,
)
from frontend.arcade.race_launcher import (
    HttpRaceClient,
    LaunchedRace,
    LaunchOutcome,
    LaunchProgress,
    launch_plan,
)
from frontend.arcade.team_logos import load_team_logos
from frontend.arcade.theme import (
    ACCENT_COLOR,
    ERROR_COLOR,
    MENU_BACKGROUND_COLOR,
    PANEL_BORDER_COLOR,
    PANEL_COLOR,
    PREVIEW_BACKGROUND_COLOR,
    PRIMARY_TEXT_COLOR,
    SECONDARY_TEXT_COLOR,
    SUCCESS_COLOR,
)
from frontend.arcade.track_client import fetch_track, fetch_tracks
from frontend.arcade.track_map import TrackMap
from frontend.arcade.track_thumbnails import TrackThumbnails

RULES_PANEL_BOUNDS = (42, 38, 522, 510)
TRACK_CARD_BOUNDS = (585, 100, 671, 448)
SCHEDULER_BOUNDS = TRACK_CARD_BOUNDS
TRACK_PREVIEW_BOUNDS = (611, 134, 364, 264)
NAME_INPUT_BOUNDS = (268, 451, 272, 34)
SEED_INPUT_BOUNDS = (268, 157, 152, 34)
NEW_SEED_BOUNDS = (428, 157, 112, 34)
TRACK_GRID_BOUNDS = (1030, 424, 38, 38)
PREVIOUS_TRACK_BOUNDS = (1076, 424, 38, 38)
NEXT_TRACK_BOUNDS = (1198, 424, 38, 38)
# A coluna da sequência ocupa a mesma faixa vertical da prévia (134 a 398):
# base do último botão na base da prévia, título encostado no topo dela.
TOGGLE_TRACK_BOUNDS = (994, 184, 242, 42)
AUTOMATIC_BOUNDS = (994, 134, 242, 42)
# Lado a lado na base do painel de regras.
DRIVERS_BOUNDS = (66, 60, 232, 48)
SAVED_TOURNAMENTS_BOUNDS = (308, 60, 232, 48)
CONFIGURE_TRACK_BOUNDS = TRACK_PREVIEW_BOUNDS
CONFIRM_SERIES_BOUNDS = (898, 30, 358, 52)
SCORING_BOUNDS = (268, 409, 272, 34)
STAGES_DECREASE_BOUNDS = (268, 367, 40, 34)
STAGES_INCREASE_BOUNDS = (360, 367, 40, 34)
LAPS_BOUNDS = (268, 325, 272, 34)
WEATHER_BOUNDS = (268, 283, 272, 34)
REPEATS_BOUNDS = (268, 244, 52, 28)
TIEBREAK_BOUNDS = (268, 199, 272, 34)
# Altura de cada opcao na lista suspensa das regras.
OPTION_HEIGHT = 30
# Modos do campo "Voltas padrao": o texto da opcao "Customizavel" e so o rotulo.
LAPS_MODE_OPTIONS = ("Padrão", "Customizável")
# Limite de caracteres do nome do torneio, para caber no campo.
TOURNAMENT_NAME_LIMIT = 40
# Campo do nome: fonte, recuo do texto na caixa e repeticao de teclas seguradas
# (o SO nao repete as teclas de edicao de forma confiavel; o proprio view repete).
_NAME_FONT_SIZE = 12
_NAME_TEXT_PAD = 10
_NAME_REPEAT_DELAY = 0.4
# A repeticao comeca em _NAME_REPEAT_START segundos entre passos e acelera a cada
# passo (fator _NAME_REPEAT_ACCEL) ate o minimo _NAME_REPEAT_MIN.
_NAME_REPEAT_START = 0.12
_NAME_REPEAT_MIN = 0.03
_NAME_REPEAT_ACCEL = 0.9
# Sem eventos dessa tecla por este tempo, ela e tratada como solta, mesmo que o
# evento de soltar nao tenha chegado (senao a proxima pressao seria ignorada).
_NAME_HOLD_TIMEOUT = 1.0
_NAME_EDIT_KEYS = (
    arcade.key.BACKSPACE,
    arcade.key.DELETE,
    arcade.key.LEFT,
    arcade.key.RIGHT,
    arcade.key.HOME,
    arcade.key.END,
)
SEQUENCE_ROW_BOUNDS = tuple((994, 330 - 46 * index, 242, 40) for index in range(3))
SEQUENCE_SCROLL_BOUNDS = (1241, 238, 4, 132)
LOGO_PATH = Path(__file__).with_name("assets") / "f1-logo.png"
# Preferred size of the desktop window. It is only the starting point: the
# window is resizable and starts smaller when the screen cannot hold it.
TOURNAMENT_WINDOW_SIZE = (1672, 900)
# Design canvas of this screen; every *_BOUNDS constant is in these units and
# is scaled uniformly to the current window size (see ``canvas_fit``).
CONFIGURATION_WINDOW_SIZE = (1280, 720)


class _NativeText:
    """Defer a physical-resolution label until after logical shapes are drawn."""

    def __init__(self, label: arcade.Text, pending: list[arcade.Text]) -> None:
        self.label = label
        self.pending = pending

    def draw(self) -> None:
        self.pending.append(self.label)


class ParametersView(UIView):
    """Choose and configure an ordered sequence of circuits from the catalog."""

    def __init__(
        self,
        initial: ConfigurationFormData | None = None,
        on_start: Callable[[SimulationPlan], None] | None = None,
        track_catalog_loader: Callable[[], dict] = fetch_tracks,
        track_loader: Callable[[str], dict] = fetch_track,
        simulation_runner: (
            Callable[[SimulationPlan, Callable[[str], None]], LaunchOutcome] | None
        ) = None,
    ) -> None:
        """``on_start`` recebe o plano e encerra o fluxo aqui (usado em testes).

        ``simulation_runner`` executa o plano no backend fora do laco do
        Arcade; ao terminar, a view abre a corrida da primeira etapa. Sem
        nenhum dos dois, o botao apenas valida o plano.
        """

        super().__init__()
        self._simulation_runner = simulation_runner
        self.layout = build_initial_configuration_layout()
        self._initial_supplied = initial is not None
        self.initial = initial or ConfigurationFormData()
        self.configuration = self.initial
        self._on_start = on_start
        self._track_catalog_loader = track_catalog_loader
        self._track_loader = track_loader
        self._catalog_results: SimpleQueue[tuple[str, object]] = SimpleQueue()
        self._preview_results: SimpleQueue[tuple[str, str, object]] = SimpleQueue()
        self._preview: TrackMap | None = None
        # Mapas ja montados e pedidos em andamento, por circuito: as pistas
        # vizinhas sao buscadas antes, para a troca nao piscar "Carregando".
        self._preview_cache: dict[str, TrackMap] = {}
        self._preview_pending: set[str] = set()
        # Miniaturas da grade, montadas aos poucos enquanto esta tela esta aberta.
        self._thumbnails: TrackThumbnails | None = None
        self._preview_error: str | None = None
        self._text_cache: dict[tuple, arcade.Text] = {}
        # Ultima posicao do ponteiro, em unidades de design (hover da sequencia).
        self._pointer: tuple[float, float] = (-1.0, -1.0)
        self._catalog_loading = False
        self._tracks: tuple[dict, ...] = ()
        self._selected_track_index = 0
        self._selected_track_ids: list[str] = []
        self._track_configurations: dict[str, ConfigurationFormData] = {}
        self._session_configurations: dict[str, SessionConfiguration] = {}
        self._incident_chances: dict[str, IncidentChances] = {}
        self._crash_responses: dict[str, CrashResponseChances] = {}
        self._mechanical_responses: dict[str, MechanicalResponseChances] = {}
        self.rules = TournamentRules()
        self._sequence_scroll_index = 0
        self._catalog_error: str | None = None
        self._status_message = (
            "Adicione as pistas na ordem desejada e configure cada etapa."
        )
        self._status_color = SECONDARY_TEXT_COLOR
        self._controls = {
            control.identifier: control for control in self.layout.controls
        }

        self.preset_dropdown = self._add_dropdown(
            "preset", self.initial.preset, list(PRESET_OPTIONS)
        )
        self.laps_input = self._add_input("laps", str(self.initial.laps))
        self.weather_button = self._add_button(
            "weather_schedule", self.open_weather_configuration
        )
        self.reset_button = self._add_button(
            "reset_configuration", self.reset_configuration
        )
        self.start_button = self._add_button(
            "start_simulation", self.submit_configuration, primary=True
        )
        # Estes widgets existem apenas como guardadores de dados: a tela
        # desenha a propria UI e roteia cliques em ``on_mouse_release``. O
        # ``UIInteractiveWidget`` do Arcade, porem, trata o clique pela area do
        # widget **sem** olhar ``visible`` -- um botao invisivel ainda engole o
        # evento e dispara ``on_click``. O ``weather_button`` (448..752, 360..416)
        # cobria a seta "anterior" (622..656, 382..413) e abria a configuracao
        # da pista; a seta "proximo" (816..850) ficava fora e por isso
        # funcionava. Esconder nao basta: e preciso tirar a area de clique do
        # caminho. Movemos os widgets para longe da tela, preservando ``.text``
        # e ``.value`` usados como dados.
        for widget in (
            self.preset_dropdown,
            self.laps_input,
            self.weather_button,
            self.reset_button,
            self.start_button,
        ):
            widget.visible = False
            widget.move(-100_000, -100_000)
        self._configure_pressed = False
        self._configure_hovered = False
        self._dragged_sequence_index: int | None = None
        self._editing_name = False
        self._editing_seed = False
        # Campo do nome: posicao do cursor (indice), rolagem do texto em pixels,
        # piscada do cursor e a tecla segurada com o proximo passo de repeticao.
        # Cursor comeca no fim do nome padrao.
        self._name_caret = len(TournamentRules().name)
        self._name_shift = 0.0
        self._seed_shift = 0.0
        self._name_blink = 0.0
        self._name_hold: int | None = None
        self._name_hold_time = 0.0
        self._name_next_repeat = 0.0
        self._name_interval = _NAME_REPEAT_START
        # Relogio proprio do campo e instante do ultimo evento da tecla segurada.
        self._name_clock = 0.0
        self._name_last_event = 0.0
        self._name_measure = arcade.Text("", 0, 0, PRIMARY_TEXT_COLOR, _NAME_FONT_SIZE)
        self._name_label = arcade.Text(
            "", 0, 0, PRIMARY_TEXT_COLOR, _NAME_FONT_SIZE, anchor_y="center"
        )
        # Voltas padrao: None e o modo "Padrao"; um texto e o modo "Customizavel"
        # com o numero digitado. Nao vai para as regras salvas no torneio.
        self._custom_laps: str | None = None
        self._editing_laps = False
        # Lista de opcoes aberta ("scoring", "laps", "weather" ou "tiebreak").
        self._open_rule: str | None = None
        # Proximo digito substitui o valor atual do campo customizado.
        self._laps_replace_on_type = False
        self._screen_camera: arcade.Camera2D | None = None
        self._native_labels: list[arcade.Text] = []
        name_style = deepcopy(UIInputText.DEFAULT_STYLE)
        name_style["normal"].border = PANEL_BORDER_COLOR
        self.tournament_name_input = self.add_widget(
            UIInputText(
                x=NAME_INPUT_BOUNDS[0],
                y=NAME_INPUT_BOUNDS[1],
                width=NAME_INPUT_BOUNDS[2],
                height=NAME_INPUT_BOUNDS[3],
                text=self.rules.name,
                font_size=12,
                text_color=PRIMARY_TEXT_COLOR,
                caret_color=PRIMARY_TEXT_COLOR,
                style=name_style,
            )
        )
        self.tournament_name_input.visible = False
        self.tournament_name_input.move(-100_000, -100_000)
        self.tournament_seed_input = self.add_widget(
            UIInputText(
                x=SEED_INPUT_BOUNDS[0],
                y=SEED_INPUT_BOUNDS[1],
                width=SEED_INPUT_BOUNDS[2],
                height=SEED_INPUT_BOUNDS[3],
                text="",
                font_size=12,
                text_color=PRIMARY_TEXT_COLOR,
                caret_color=PRIMARY_TEXT_COLOR,
                style=name_style,
            )
        )
        self.tournament_seed_input.visible = False
        self.tournament_seed_input.move(-100_000, -100_000)
        self._status_text = arcade.Text(
            self._status_message,
            590,
            68,
            self._status_color,
            10,
            width=290,
            multiline=True,
        )
        weather_control = self._controls["weather_summary"]
        self._weather_summary_text = arcade.Text(
            self.configuration.weather_schedule.compact_summary(),
            weather_control.bounds.x,
            weather_control.bounds.y - 18,
            PRIMARY_TEXT_COLOR,
            12,
            width=weather_control.bounds.width,
            multiline=True,
        )

    @property
    def status_message(self) -> str:
        """Return the current user-facing validation or submission message."""

        return self._status_message

    @property
    def selected_track(self) -> dict | None:
        """Return the circuit selected from the backend catalog, if loaded."""

        return self._tracks[self._selected_track_index] if self._tracks else None

    @property
    def selected_track_ids(self) -> tuple[str, ...]:
        """IDs das pistas participantes, em ordem de inclusão."""

        return tuple(self._selected_track_ids)

    def _load_track_catalog(self) -> None:
        """Fetch the catalog in a worker so the Arcade window stays responsive."""

        if self._catalog_loading or self._tracks:
            return
        self._catalog_loading = True
        self._catalog_error = None
        self._set_status("Carregando pistas disponíveis...", SECONDARY_TEXT_COLOR)

        def load() -> None:
            try:
                result = self._track_catalog_loader()
            except Exception as error:  # noqa: BLE001 - external HTTP boundary
                self._catalog_results.put(("error", type(error).__name__))
                return
            self._catalog_results.put(("success", result))

        Thread(target=load, name="track-catalog-loader", daemon=True).start()

    def on_update(self, delta_time: float) -> None:
        """Accept completed catalog responses on the Arcade thread."""

        self._tick_name_keys(delta_time)

        del delta_time
        try:
            outcome, payload = self._catalog_results.get_nowait()
        except Empty:
            self._accept_track_preview()
            if self._thumbnails is not None:
                self._thumbnails.step()
            return
        self._catalog_loading = False
        if outcome == "error":
            self._catalog_error = str(payload)
        else:
            try:
                entries = payload["tracks"]
                if not isinstance(entries, list) or not entries:
                    raise ValueError("catálogo vazio")
                tracks = tuple(
                    {
                        "circuit_id": str(entry["circuit_id"]),
                        "name": str(entry["name"]),
                        "lap_length_m": float(entry["lap_length_m"]),
                        "default_laps": default_laps_from_track(entry),
                        "default_laps_source": entry.get("default_laps_source"),
                        "default_laps_race": entry.get("default_laps_race"),
                    }
                    for entry in entries
                )
                if any(
                    not track["circuit_id"].startswith("circuit:") or not track["name"]
                    for track in tracks
                ):
                    raise ValueError("pista sem identificação")
            except (KeyError, TypeError, ValueError) as error:
                self._catalog_error = f"resposta inválida: {error}"
            else:
                selected_id = (
                    self.selected_track["circuit_id"]
                    if self.selected_track
                    else "circuit:18"
                )
                self._tracks = tracks
                self._selected_track_index = next(
                    (
                        i
                        for i, track in enumerate(tracks)
                        if track["circuit_id"] == selected_id
                    ),
                    0,
                )
                if not self._initial_supplied:
                    self.configuration = self._fresh_configuration(self.selected_track)
                    self.initial = self.configuration
                    self.laps_input.text = str(self.configuration.laps)
                    self._update_weather_summary()
                self._catalog_error = None
                self._set_status(
                    f"{len(tracks)} pistas disponíveis. Monte sua sequência.",
                    SUCCESS_COLOR,
                )
                self._load_track_preview()
                self._thumbnails = TrackThumbnails(tracks, self._track_loader)
                return
        self._set_status(
            f"Não foi possível listar as pistas ({self._catalog_error}). Clique em tentar novamente.",
            ERROR_COLOR,
        )

    def _load_track_preview(self) -> None:
        """Show the highlighted circuit, reusing and prefetching geometry."""

        track = self.selected_track
        self._preview = None
        self._preview_error = None
        if track is None:
            return
        self._preview = self._preview_cache.get(track["circuit_id"])
        self._request_preview(track["circuit_id"])
        self._prefetch_neighbors()

    def _prefetch_neighbors(self) -> None:
        for step in (1, -1, 2, -2):
            index = (self._selected_track_index + step) % len(self._tracks)
            self._request_preview(self._tracks[index]["circuit_id"])

    def _request_preview(self, circuit_id: str) -> None:
        """Fetch one circuit in background unless cached or already requested."""

        if circuit_id in self._preview_cache or circuit_id in self._preview_pending:
            return
        self._preview_pending.add(circuit_id)

        def load() -> None:
            try:
                payload = self._track_loader(circuit_id)
            except Exception as error:  # noqa: BLE001 - HTTP boundary
                self._preview_results.put((circuit_id, "error", type(error).__name__))
            else:
                self._preview_results.put((circuit_id, "success", payload))

        Thread(target=load, name="tournament-track-preview", daemon=True).start()

    def _accept_track_preview(self) -> None:
        """Cache every geometry; only the current selection reaches the screen."""

        while True:
            try:
                circuit_id, outcome, payload = self._preview_results.get_nowait()
            except Empty:
                return
            self._preview_pending.discard(circuit_id)
            selected = (
                self.selected_track is not None
                and circuit_id == self.selected_track["circuit_id"]
            )
            if outcome == "error":
                if selected:
                    self._preview_error = str(payload)
                continue
            try:
                preview = TrackMap(payload, TRACK_PREVIEW_BOUNDS, padding=16)
            except ValueError as error:
                if selected:
                    self._preview_error = str(error)
                continue
            self._preview_cache[circuit_id] = preview
            if selected:
                self._preview = preview

    def _change_track(self, step: int) -> None:
        """Move the selection through the complete catalog, wrapping at ends."""

        if self._tracks:
            if not self._store_current_form_configuration():
                return
            self._selected_track_index = (self._selected_track_index + step) % len(
                self._tracks
            )
            existing = self._track_configurations.get(self.selected_track["circuit_id"])
            self.configuration = (
                existing
                if existing is not None
                else self._fresh_configuration(self.selected_track)
            )
            self.laps_input.text = str(self.configuration.laps)
            self._update_weather_summary()
            self._load_track_preview()

    def select_track(self, index: int) -> None:
        """Destaque a pista de posicao ``index`` no catalogo."""

        self._change_track(index - self._selected_track_index)

    def open_track_grid(self) -> None:
        """Abra a grade com todas as pistas; ela volta para esta tela."""

        from frontend.arcade.track_grid_view import TrackGridView

        if self._thumbnails is None:
            self._thumbnails = TrackThumbnails(self._tracks, self._track_loader)
        self.window.show_view(
            TrackGridView(self, self._thumbnails, self._selected_track_index)
        )

    def toggle_selected_track(self) -> None:
        """Inclua/remova a pista atual sem alterar as demais configurações."""

        track = self.selected_track
        if track is None:
            return
        circuit_id = track["circuit_id"]
        if circuit_id in self._selected_track_ids and not self.rules.allow_repeats:
            self._set_status("Esta pista já está na sequência.", SECONDARY_TEXT_COLOR)
            return
        if len(self._selected_track_ids) >= self.rules.total_stages:
            self._set_status("O total de etapas já foi atingido.", ERROR_COLOR)
            return
        if not self._store_current_form_configuration():
            return
        self._selected_track_ids.append(circuit_id)
        self._track_configurations.setdefault(circuit_id, self.configuration)
        self._set_status(
            f"{track['name']} adicionada como etapa {len(self._selected_track_ids)}.",
            SUCCESS_COLOR,
        )
        self._sequence_scroll_index = self._max_sequence_scroll()

    def remove_selected_track(self) -> None:
        """Remove the last occurrence of the highlighted circuit."""

        track = self.selected_track
        if track is None or track["circuit_id"] not in self._selected_track_ids:
            self._set_status("Esta pista não está na sequência.", SECONDARY_TEXT_COLOR)
            return
        index = (
            len(self._selected_track_ids)
            - 1
            - self._selected_track_ids[::-1].index(track["circuit_id"])
        )
        self._selected_track_ids.pop(index)
        self._sequence_scroll_index = min(
            self._sequence_scroll_index, self._max_sequence_scroll()
        )
        self._set_status(
            f"{track['name']} removida da sequência.", SECONDARY_TEXT_COLOR
        )

    def remove_sequence_stage(self, index: int) -> None:
        """Remova a etapa de posicao ``index`` (o "X" da linha da sequencia)."""

        circuit_id = self._selected_track_ids.pop(index)
        self._sequence_scroll_index = min(
            self._sequence_scroll_index, self._max_sequence_scroll()
        )
        name = next(t["name"] for t in self._tracks if t["circuit_id"] == circuit_id)
        self._set_status(f"{name} removida da sequência.", SECONDARY_TEXT_COLOR)

    def _on_remove_mark(self, index: int, x: float, y: float) -> bool:
        """Se o ponteiro esta sobre o "X" da etapa ``index``."""

        left, bottom, width, height = SEQUENCE_ROW_BOUNDS[
            index - self._sequence_scroll_index
        ]
        return self._contains((left + width - 34, bottom, 34, height), x, y)

    def generate_automatic_sequence(self) -> None:
        """Sorteie uma ordem nova a cada chamada, sem tocar na seed do torneio.

        A ordem nao depende da seed visivel: ela fica registrada nas proprias
        etapas do torneio.
        """

        if not self._tracks:
            self._set_status("Aguarde o catálogo de pistas carregar.", ERROR_COLOR)
            return
        if not self.rules.allow_repeats and self.rules.total_stages > len(self._tracks):
            self._set_status(
                "Não há pistas únicas suficientes para as etapas.", ERROR_COLOR
            )
            return
        if not self._store_current_form_configuration():
            return
        try:
            circuit_ids = tuple(track["circuit_id"] for track in self._tracks)

            # Ordens diferentes podem coincidir (poucas etapas): tenta algumas
            # vezes ate mudar.
            for _ in range(50):
                order = list(
                    automatic_track_order(
                        circuit_ids,
                        self.rules.total_stages,
                        generate_seed(),
                        allow_repeats=self.rules.allow_repeats,
                    )
                )
                if order != self._selected_track_ids:
                    break
            self._selected_track_ids = order
        except ConfigurationFormError as error:
            self._set_status(str(error), ERROR_COLOR)
            return
        catalog = {track["circuit_id"]: track for track in self._tracks}
        for circuit_id in self._selected_track_ids:
            self._track_configurations.setdefault(
                circuit_id, self._fresh_configuration(catalog[circuit_id])
            )
        self._sequence_scroll_index = 0
        # A prévia passa a mostrar a primeira pista da sequência gerada.
        first = self._selected_track_ids[0]
        first_index = next(
            index
            for index, track in enumerate(self._tracks)
            if track["circuit_id"] == first
        )
        if first_index != self._selected_track_index:
            self._selected_track_index = first_index
            self.configuration = self._track_configurations[first]
            self.laps_input.text = str(self.configuration.laps)
            self._update_weather_summary()
            self._load_track_preview()
        self._set_status("Sequência automática gerada.", SUCCESS_COLOR)

    def _tournament_seed(self) -> int:
        """Leia a seed ou gere uma vez, mantendo o valor visível para reuso."""

        seed = parse_optional_seed(self.tournament_seed_input.text)
        if seed is None:
            seed = generate_seed()
            self.tournament_seed_input.text = str(seed)
        return seed

    def _update_rules(self, **changes: object) -> bool:
        """Validate general rules and preserve already selected races."""

        try:
            self.rules = TournamentRules(
                **{
                    "name": self.tournament_name_input.text,
                    "total_stages": self.rules.total_stages,
                    "scoring": self.rules.scoring,
                    "generation_mode": self.rules.generation_mode,
                    "weather_mode": self.rules.weather_mode,
                    "allow_repeats": self.rules.allow_repeats,
                    "tiebreak": self.rules.tiebreak,
                    **changes,
                }
            )
        except ConfigurationFormError as error:
            self._set_status(str(error), ERROR_COLOR)
            return False
        self._set_status("Regras do torneio atualizadas.", SUCCESS_COLOR)
        return True

    def build_simulation_plan(self) -> SimulationPlan:
        """Congele a seleção e as configurações de cada etapa em dados puros."""

        catalog = {track["circuit_id"]: track for track in self._tracks}
        if len(self._selected_track_ids) != self.rules.total_stages:
            raise ConfigurationFormError(
                f"Selecione {self.rules.total_stages} pista(s) para confirmar o torneio."
            )
        tournament_seed = self._tournament_seed()
        return SimulationPlan(
            tuple(
                PlannedRace(
                    circuit_id=circuit_id,
                    name=catalog[circuit_id]["name"],
                    configuration=self._track_configurations[circuit_id],
                    session=self._session_configurations.get(
                        circuit_id,
                        SessionConfiguration(
                            1, self._track_configurations[circuit_id].laps
                        ),
                    ),
                    incidents=self._incident_chances.get(circuit_id, IncidentChances()),
                    crash_response=self._crash_responses.get(
                        circuit_id, CrashResponseChances()
                    ),
                    mechanical_response=self._mechanical_responses.get(
                        circuit_id, MechanicalResponseChances()
                    ),
                )
                for circuit_id in self._selected_track_ids
            ),
            self.rules,
            tournament_seed,
        )

    def _add_input(self, identifier: str, value: str) -> UIInputText:
        """Create one text input at the position declared by the layout."""

        control = self._controls[identifier]
        style = deepcopy(UIInputText.DEFAULT_STYLE)
        style["normal"].border = PANEL_BORDER_COLOR
        widget = UIInputText(
            x=control.bounds.x,
            y=control.bounds.y,
            width=control.bounds.width,
            height=30,
            text=value,
            font_size=14,
            text_color=PRIMARY_TEXT_COLOR,
            caret_color=PRIMARY_TEXT_COLOR,
            style=style,
        )
        return self.add_widget(widget)

    def _add_dropdown(
        self, identifier: str, value: str, options: list[str]
    ) -> UIDropdown:
        """Create one dropdown at the position declared by the layout."""

        control = self._controls[identifier]
        widget = UIDropdown(
            x=control.bounds.x,
            y=control.bounds.y,
            width=control.bounds.width,
            height=32,
            default=value,
            options=options,
        )
        return self.add_widget(widget)

    def _add_button(
        self,
        identifier: str,
        action: Callable[[], None],
        *,
        primary: bool = False,
    ) -> UIFlatButton:
        """Create one button and connect it to a no-argument presentation action."""

        control = self._controls[identifier]
        style = UIFlatButton.STYLE_RED if primary else UIFlatButton.STYLE_BLUE
        widget = UIFlatButton(
            x=control.bounds.x,
            y=control.bounds.y,
            width=control.bounds.width,
            height=control.bounds.height,
            text=control.value,
            style=style,
        )

        @widget.event("on_click")
        def handle_click(_event: object) -> None:
            action()

        return self.add_widget(widget)

    def submit_configuration(self) -> None:
        """Finalize the ordered plan; execution requires an injected action."""

        if not self._update_rules():
            return
        try:
            configuration = ConfigurationFormData.from_text(
                preset=self.preset_dropdown.value or "",
                laps=self.laps_input.text,
                weather_schedule=self.configuration.weather_schedule,
                new_lap_weather=self._new_lap_weather(),
            )
        except ConfigurationFormError as error:
            self._set_status(str(error), ERROR_COLOR)
            return

        self.configuration = configuration
        track = self.selected_track
        if track is not None:
            self._track_configurations[track["circuit_id"]] = configuration
        try:
            plan = self.build_simulation_plan()
        except ConfigurationFormError as error:
            self._set_status(str(error), ERROR_COLOR)
            return
        if self._on_start is not None:
            self._on_start(plan)
            message = "Sequência enviada para iniciar a simulação."
        elif self._simulation_runner is not None:
            self._start_simulation(plan)
            return
        else:
            message = "Sequência válida; execução pela interface ainda pendente."
        self._set_status(message, SUCCESS_COLOR)

    def _start_simulation(self, plan: SimulationPlan) -> None:
        """Leve a configuracao para a tela de carregamento enquanto simula.

        A tela de carregamento roda o plano e, ao terminar, abre a corrida da
        primeira etapa; abortar volta a esta configuracao.
        """

        from frontend.arcade.simulation_loading_view import SimulationLoadingView

        self.window.show_view(
            SimulationLoadingView(
                plan,
                self._simulation_runner,
                return_view=self,
                on_done=self._open_simulated_race,
                on_live_start=self._open_live_race,
                photo_loader=load_driver_photos,
                logo_loader=load_team_logos,
            )
        )

    def _open_live_race(
        self, meta: dict, first_chunk: dict, track_payload: dict, live_poll,
        on_abort_live=None, navigator=None, stage_index: int = 1,
    ):
        """Abra a visualizacao ao vivo de uma etapa com a trajetoria ja calculada.

        Monta um ``race`` parcial com os metadados da pista (``track_space_2d``,
        ``total_laps``) e a primeira fatia de trajetoria, e abre a ``TrackView``
        em modo ``live``, com ``navigator`` para as setas entre etapas. As fatias
        seguintes chegam por ``apply_live_chunk``; o fim da etapa e o resultado do
        plano chegam pela tela de carregamento (``finish_stage``/``finish_run``),
        que preenche a view no lugar, sem recria-la. Devolve a view para a tela de
        carregamento alimenta-la.
        """

        from frontend.arcade.track_view import TrackView

        # A primeira fatia pode trazer dados nas chaves reservadas (paradas e
        # estado da pista); separa-os da trajetoria para o grid e o clima iniciais.
        series = dict(first_chunk)
        first_pit_events = series.pop("__pit_events__", None)
        first_weather = series.pop("__track_conditions__", None)
        first_race_control = series.pop("__race_control__", None)
        partial_race = {
            "total_laps": meta.get("total_laps"),
            "track_space_2d": meta.get("track_space_2d", {}),
            "trajectories_2d": series,
        }
        if first_pit_events:
            partial_race["pit_stop_events"] = first_pit_events
        if first_weather:
            partial_race["track_conditions_live"] = list(first_weather)
        if first_race_control:
            partial_race["race_control_by_lap"] = first_race_control.get(
                "race_control_by_lap", []
            )
            partial_race["race_control_events"] = first_race_control.get(
                "race_control_events", []
            )
            partial_race["contact_events_2d"] = first_race_control.get(
                "contact_events_2d", []
            )
            partial_race["retirement_log"] = first_race_control.get(
                "retirement_log", []
            )
        pit_lane_2d = meta.get("pit_lane_2d")
        if pit_lane_2d:
            partial_race["pit_lane_2d"] = pit_lane_2d
        # Grid de largada (piloto, equipe, posicao, pneu/combustivel iniciais):
        # alimenta a classificacao ao vivo com nome, posicao ganha/perdida,
        # composto e combustivel de partida.
        starting_grid = meta.get("starting_grid")
        if starting_grid:
            partial_race["starting_grid"] = starting_grid
        # Eco do setup (cronograma de chuva por volta): o rotulo de clima le
        # ``setup.weather``; sem ele, a tela ao vivo mostraria sempre "Seco".
        setup_echo = meta.get("setup")
        if setup_echo:
            partial_race["setup"] = setup_echo
        # Nome da pista (senao a tela mostra o ID "circuit:18").
        track_reference = meta.get("track_reference")
        if track_reference:
            partial_race["track_reference"] = track_reference
        # Decomposicao de velocidade: teto fisico por ponto e invariante por
        # carro; as fatias por tick vem da trajetoria. Habilita o painel e a
        # selecao de pilotos durante o ao vivo.
        speed_profiles = meta.get("speed_profiles")
        if speed_profiles:
            partial_race["speed_profiles"] = speed_profiles
        speed_breakdown = meta.get("speed_breakdown")
        if speed_breakdown:
            partial_race["speed_breakdown"] = speed_breakdown
        view = TrackView(
            track_payload,
            partial_race,
            notices=(),
            stage_index=stage_index,
            live=True,
            live_poll=live_poll,
            on_abort_live=on_abort_live,
            navigator=navigator,
        )
        self.window.show_view(view)
        return view

    #: Release de um clique comecado em outra tela, a descartar.
    _ignore_release = False

    def ignore_pending_release(self) -> None:
        self._ignore_release = True

    def show_message(self, message: str, color) -> None:
        """Mostra um aviso na barra de status (ex.: simulacao abortada)."""

        self._set_status(message, color)

    def _open_simulated_race(self, outcome: LaunchOutcome) -> None:
        from frontend.arcade.tournament_session import TournamentSession
        from frontend.arcade.track_view import TrackView

        first = outcome.races[0]
        notices = (outcome.grid_note, *outcome.warnings)
        try:
            tournament = TournamentSession(
                outcome.races, outcome.rules, notices, outcome.tournament_seed
            )
            view = TrackView(
                first.track,
                first.race,
                notices=notices,
                tournament=tournament,
                stage_index=1,
            )
        except (KeyError, TypeError, ValueError) as error:
            self._set_status(
                f"Corrida simulada, mas não foi possível exibi-la: {error}",
                ERROR_COLOR,
            )
            return
        self._set_status("Simulação concluída.", SUCCESS_COLOR)
        self.window.show_view(view)

    def reset_configuration(self) -> None:
        """Restore the values that were supplied when the view was created."""

        self._custom_laps = None
        self._editing_laps = False
        self.configuration = (
            self.initial
            if self._initial_supplied or self.selected_track is None
            else self._fresh_configuration(self.selected_track)
        )
        self._selected_track_ids.clear()
        self._track_configurations.clear()
        self._session_configurations.clear()
        self._incident_chances.clear()
        self._crash_responses.clear()
        self._mechanical_responses.clear()
        self.rules = TournamentRules()
        self.tournament_name_input.text = self.rules.name
        self._name_caret = len(self.rules.name)
        self.tournament_seed_input.text = ""
        self.preset_dropdown.value = self.initial.preset
        self.laps_input.text = str(self.configuration.laps)
        self._update_weather_summary()
        self._set_status("Configuração restaurada.", SECONDARY_TEXT_COLOR)

    def _store_current_form_configuration(self) -> bool:
        """Congele edições digitadas antes de trocar ou adicionar a pista."""

        track = self.selected_track
        if track is None:
            return True
        try:
            configuration = ConfigurationFormData.from_text(
                preset=self.preset_dropdown.value or "",
                laps=self.laps_input.text,
                weather_schedule=self.configuration.weather_schedule,
                new_lap_weather=self._new_lap_weather(),
            )
        except ConfigurationFormError as error:
            self._set_status(str(error), ERROR_COLOR)
            return False
        self.configuration = configuration
        self._track_configurations[track["circuit_id"]] = configuration
        return True

    def open_track_configuration(self, stage_index: int | None = None) -> None:
        """Open the configurator for the highlighted circuit."""

        track = self.selected_track
        if track is None:
            self._set_status("Aguarde o catálogo de pistas carregar.", ERROR_COLOR)
            return
        # Um clique na previa abre so pistas que estao na sequencia do torneio.
        # Pista destacada fora dela (ex.: a previa mostra Interlagos, mas a
        # sequencia e Suzuka e Monaco) nao pode ter configuracao aberta: salvar
        # essa tela gravaria clima para uma pista que nao participa do torneio.
        if stage_index is None and track["circuit_id"] not in self._selected_track_ids:
            if not self._selected_track_ids:
                self._set_status(
                    "Adicione uma pista à sequência antes de configurá-la.",
                    ERROR_COLOR,
                )
                return
            self.open_tournament_stage(1)
            return
        try:
            self.configuration = ConfigurationFormData.from_text(
                preset=self.preset_dropdown.value or "",
                laps=self.laps_input.text,
                weather_schedule=self.configuration.weather_schedule,
                new_lap_weather=self._new_lap_weather(),
            )
        except ConfigurationFormError as error:
            self._set_status(str(error), ERROR_COLOR)
            return

        self._track_configurations[track["circuit_id"]] = self.configuration

        from frontend.arcade.race_configuration_view import RaceConfigurationView

        if stage_index is None:
            stage_index = (
                self._selected_track_ids.index(track["circuit_id"]) + 1
                if track["circuit_id"] in self._selected_track_ids
                else 1
            )
        self.window.show_view(
            RaceConfigurationView(
                parent=self,
                schedule=self.configuration.weather_schedule,
                circuit_id=track["circuit_id"],
                track_name=track["name"],
                stage_index=stage_index,
                session=self._session_configurations.get(track["circuit_id"]),
                incidents=self._incident_chances.get(track["circuit_id"]),
                crash_response=self._crash_responses.get(track["circuit_id"]),
                mechanical_response=self._mechanical_responses.get(
                    track["circuit_id"]
                ),
            )
        )

    def open_tournament_stage(self, stage_index: int) -> None:
        """Open a particular selected stage without changing its saved settings."""

        circuit_id = self._selected_track_ids[stage_index - 1]
        self._selected_track_index = next(
            index
            for index, track in enumerate(self._tracks)
            if track["circuit_id"] == circuit_id
        )
        self.configuration = self._track_configurations[circuit_id]
        self.laps_input.text = str(self.configuration.laps)
        # Sem isto, ao voltar a previa mostraria a pista destacada antes.
        self._load_track_preview()
        self.open_track_configuration(stage_index)

    def restore_tournament_defaults(self) -> None:
        """Volta o clima padrão e as voltas padrão de cada pista da sequência.

        O número de voltas volta ao padrão da pista; a sessão mantém só o modo
        de início escolhido, com a volta inicial 1 e a final igual ao novo total.
        """

        self._custom_laps = None
        self._editing_laps = False
        catalog = {track["circuit_id"]: track for track in self._tracks}
        for circuit_id in self._selected_track_ids:
            self._incident_chances.pop(circuit_id, None)
            self._crash_responses.pop(circuit_id, None)
            self._mechanical_responses.pop(circuit_id, None)
            default = self._fresh_configuration(catalog[circuit_id])
            self._track_configurations[circuit_id] = default
            session = self._session_configurations.get(circuit_id)
            if session is not None:
                self._session_configurations[circuit_id] = SessionConfiguration(
                    1, default.laps, session.start_mode
                )

    def accept_session_configuration(
        self, circuit_id: str, session: SessionConfiguration
    ) -> None:
        """Preserve session settings when returning from the per-race screen."""

        self._session_configurations[circuit_id] = session

    def accept_incident_chances(
        self, circuit_id: str, incidents: IncidentChances
    ) -> None:
        """Guarde os multiplicadores de incidente escolhidos para a etapa."""

        self._incident_chances[circuit_id] = incidents

    def accept_crash_response(
        self, circuit_id: str, response: CrashResponseChances
    ) -> None:
        """Guarde as porcentagens de resposta a acidente da etapa."""

        self._crash_responses[circuit_id] = response

    def accept_mechanical_response(
        self, circuit_id: str, response: MechanicalResponseChances
    ) -> None:
        """Guarde as porcentagens de resposta a quebra da etapa."""

        self._mechanical_responses[circuit_id] = response

    def open_weather_configuration(self) -> None:
        """Keep the former navigation entry compatible during the UI migration."""

        self.open_track_configuration()

    def accept_weather_schedule(self, schedule: WeatherSchedule) -> None:
        """Receive a weather schedule saved by the secondary Arcade view."""

        self.configuration = ConfigurationFormData(
            preset=self.preset_dropdown.value or "",
            laps=schedule.total_laps,
            weather_schedule=schedule,
        )
        if self.selected_track is not None:
            self._track_configurations[self.selected_track["circuit_id"]] = (
                self.configuration
            )
        self.laps_input.text = str(schedule.total_laps)
        self._update_weather_summary()
        self._set_status("Clima por volta atualizado.", SUCCESS_COLOR)

    def _update_weather_summary(self) -> None:
        """Refresh the cached main-card summary after schedule changes."""

        self._weather_summary_text.text = (
            self.configuration.weather_schedule.compact_summary()
        )

    def _set_status(
        self,
        message: str,
        color: tuple[int, int, int],
    ) -> None:
        """Update both the state and cached Arcade text for the status line."""

        self._status_message = message
        self._status_color = color
        self._status_text.text = message
        self._status_text.color = color

    def on_show_view(self) -> None:
        """Enable Arcade GUI input and apply the screen background color."""

        super().on_show_view()
        # The window may have been resized while another view was shown.
        self._sync_screen_camera()
        arcade.set_background_color(MENU_BACKGROUND_COLOR)
        self._load_track_catalog()

    def on_resize(self, width: int, height: int) -> None:
        """Refit the design canvas whenever the user resizes the window."""

        super().on_resize(width, height)
        self._sync_screen_camera()

    def _canvas_fit(self) -> CanvasFit:
        """Current uniform mapping between the design canvas and the window."""

        return CanvasFit.fit(CONFIGURATION_WINDOW_SIZE, self.window.get_size())

    def _sync_screen_camera(self) -> None:
        self._screen_camera = make_canvas_camera(self._canvas_fit(), self.window)

    def on_draw(self) -> None:
        """Scale shapes while rasterizing text at the window's native resolution."""

        self.clear()
        self._native_labels.clear()
        if self._screen_camera is None:
            self.on_draw_before_ui()
        else:
            with self._screen_camera.activate():
                self.on_draw_before_ui()
        # Ativar a camera padrao zera a tesoura (scissor) do Arcade. A tesoura atual
        # e guardada antes, reaplicada dentro da ativacao e restaurada depois.
        clip = self.window.ctx.scissor
        with self.window.default_camera.activate():
            self.window.ctx.scissor = clip
            for label in self._native_labels:
                label.draw()
        self.window.ctx.scissor = clip

    def _native_text(
        self,
        text: str,
        x: float,
        y: float,
        color: tuple[int, ...] = PRIMARY_TEXT_COLOR,
        font_size: float = 12,
        fit_width: float | None = None,
        **kwargs: object,
    ) -> _NativeText:
        """Place a label in logical layout units but render its glyphs natively.

        ``fit_width`` (unidades logicas) e a largura do botao: o rotulo reduz a
        fonte ate caber nela, para janelas menores ou fontes mais largas.
        """

        fit = self._canvas_fit()
        # Criar um arcade.Text refaz o layout dos glifos; por quadro, isso
        # deixava a tela lenta. Rotulos iguais sao reaproveitados.
        key = (
            text,
            fit,
            x,
            y,
            tuple(color),
            font_size,
            fit_width,
            tuple(sorted(kwargs.items())),
        )
        cached = self._text_cache.get(key)
        if cached is not None:
            return _NativeText(cached, self._native_labels)
        if len(self._text_cache) > 600:
            self._text_cache.clear()
        width = kwargs.get("width")
        if width is not None:
            kwargs["width"] = int(width * fit.scale)
        label = self._text_cache[key] = arcade.Text(
            text,
            *fit.to_window(x, y),
            color,
            font_size * fit.scale,
            **kwargs,
        )
        if fit_width is not None:
            fit_button_text(label, (fit_width - 12) * fit.scale, font_size * fit.scale)
        return _NativeText(label, self._native_labels)

    def _logical_pointer(self, x: int, y: int) -> tuple[int, int]:
        """Map window pointer coordinates back to the 1280×720 design canvas."""

        logical_x, logical_y = self._canvas_fit().to_logical(x, y)
        return int(logical_x), int(logical_y)

    def _scissor_rect(
        self,
        left: float,
        bottom: float,
        width: float,
        height: float,
        previous: tuple[int, int, int, int] | None,
    ) -> tuple[int, int, int, int]:
        """Retangulo de design, em pixels do framebuffer, dentro do recorte ``previous``.

        A tesoura do OpenGL usa pixels do framebuffer: o retangulo de design vira
        unidades da janela (``fit.to_window``) e depois pixels (fator do monitor).
        Com um recorte ja ativo, o resultado e a interseccao dos dois, para o texto
        nao sair de uma area ja recortada. Os cantos sao limitados a zero.
        """

        fit = self._canvas_fit()
        # Unidades da janela: o setter ``ctx.scissor`` do Arcade ja multiplica pelo
        # fator do monitor. Multiplicar aqui tambem aplicava a escala duas vezes.
        x0, y0 = fit.to_window(left, bottom)
        x1, y1 = fit.to_window(left + width, bottom + height)
        x0, y0 = int(x0), int(y0)
        x1, y1 = int(x1), int(y1)
        if previous is not None:
            prev_x, prev_y, prev_w, prev_h = previous
            x0, y0 = max(x0, prev_x), max(y0, prev_y)
            x1, y1 = min(x1, prev_x + prev_w), min(y1, prev_y + prev_h)
        x0, y0 = max(0, x0), max(0, y0)
        return (x0, y0, max(0, x1 - x0), max(0, y1 - y0))

    def on_draw_before_ui(self) -> None:
        """Draw the track-selection screen before hidden controller widgets."""

        arcade.draw_lbwh_rectangle_filled(0, 0, 1280, 720, MENU_BACKGROUND_COLOR)
        arcade.draw_lbwh_rectangle_filled(0, 650, 1280, 70, (7, 8, 12))
        draw_backdrop(650)
        arcade.draw_line(0, 650, 1280, 650, (*ACCENT_COLOR, 150), 1)
        draw_sharp_image(LOGO_PATH, 34, 671, 60, 28)
        arcade.draw_line(116, 668, 116, 702, (*ACCENT_COLOR, 190), 1.5)
        self._draw_rounded_panel(
            *RULES_PANEL_BOUNDS, 14, (16, 19, 26), PANEL_BORDER_COLOR
        )
        self._draw_rounded_panel(
            *TRACK_CARD_BOUNDS, 14, (16, 19, 26), PANEL_BORDER_COLOR
        )
        draw_slash(66, 516)
        draw_slash(608, 516)
        arcade.draw_line(612, 486, 1236, 486, PANEL_BORDER_COLOR, 1)
        self._draw_rule_controls()
        self._draw_selection_button()
        self._draw_automatic_button()
        self._draw_drivers_button()
        self._draw_saved_tournaments_button()
        self._draw_confirmation_button()
        self._draw_track_navigation()
        self._draw_preview()
        self._draw_track_texts()
        self._draw_open_dropdown()
        self._native_text(
            self._status_message,
            590,
            68,
            self._status_color,
            10,
            width=290,
            multiline=True,
        ).draw()

    def on_mouse_motion(self, x: int, y: int, dx: int, dy: int) -> None:
        """Provide hover feedback for the selected track action."""

        x, y = self._logical_pointer(x, y)
        self._pointer = (x, y)
        self._configure_hovered = self.selected_track is not None and self._contains(
            CONFIGURE_TRACK_BOUNDS, x, y
        )

    def on_mouse_press(self, x: int, y: int, button: int, modifiers: int) -> None:
        """Begin the custom configure-button interaction."""

        self._ignore_release = False
        x, y = self._logical_pointer(x, y)
        if button == arcade.MOUSE_BUTTON_LEFT:
            was_editing = self._editing_name
            was_editing_seed = self._editing_seed
            self._editing_name = self._contains(NAME_INPUT_BOUNDS, x, y)
            self._editing_seed = self._contains(SEED_INPUT_BOUNDS, x, y)
            if self._editing_name or self._editing_seed:
                # Ao ganhar o foco, o cursor vai para o fim do texto; cliques com o
                # campo ja em edicao posicionam o cursor no ponto clicado.
                focused = was_editing if self._editing_name else was_editing_seed
                self._name_caret = (
                    self._name_index_at(x)
                    if focused
                    else len(self._text_field()[0].text)
                )
                self._name_blink = 0.0
                self._name_hold = None
            self._editing_laps = self._contains(LAPS_BOUNDS, x, y)
        if button == arcade.MOUSE_BUTTON_LEFT and self.selected_track is not None:
            self._configure_pressed = self._contains(CONFIGURE_TRACK_BOUNDS, x, y)
        if button == arcade.MOUSE_BUTTON_LEFT:
            self._dragged_sequence_index = self._sequence_index_at(x, y)

    def on_mouse_release(self, x: int, y: int, button: int, modifiers: int) -> None:
        """Open the track configurator when the button click completes."""

        if self._ignore_release:
            self._ignore_release = False
            return
        x, y = self._logical_pointer(x, y)
        if button != arcade.MOUSE_BUTTON_LEFT:
            return
        # Consuma o estado do press imediatamente: ele so vale para este par
        # press->release. Varios ramos abaixo terminam com ``return`` e, se o
        # flag permanecesse ligado, um clique seguinte nas setas (ou em outro
        # controle) poderia ser reinterpretado como clique na previa e abrir a
        # configuracao da pista. Capturar e limpar aqui elimina esse vazamento.
        configure_pressed = self._configure_pressed
        self._configure_pressed = False
        target_index = self._sequence_index_at(x, y)
        if target_index is not None:
            source_index = self._dragged_sequence_index
            if source_index is not None and source_index != target_index:
                circuit_id = self._selected_track_ids.pop(source_index)
                self._selected_track_ids.insert(target_index, circuit_id)
                self._set_status("Ordem das etapas atualizada.", SUCCESS_COLOR)
            elif source_index is not None and self._on_remove_mark(target_index, x, y):
                self.remove_sequence_stage(target_index)
            else:
                circuit_id = self._selected_track_ids[target_index]
                self._selected_track_index = next(
                    index
                    for index, track in enumerate(self._tracks)
                    if track["circuit_id"] == circuit_id
                )
                self.configuration = self._track_configurations[circuit_id]
                self.laps_input.text = str(self.configuration.laps)
                self._load_track_preview()
            self._dragged_sequence_index = None
            return
        self._dragged_sequence_index = None
        if self._open_rule is not None:
            # Lista aberta: clique numa opcao aplica; clique fora fecha. Clique na
            # mesma caixa so fecha; em outra caixa, ela abre logo em seguida.
            rule = self._open_rule
            self._open_rule = None
            index = self._dropdown_index_at(rule, x, y)
            if index is not None:
                self._choose_rule_option(rule, index)
                return
            if self._contains(self._rule_bounds(rule), x, y):
                return
        for rule in ("scoring", "laps", "weather", "tiebreak"):
            if self._contains(self._rule_bounds(rule), x, y):
                self._press_rule(rule, x)
                return
        if self._contains(STAGES_DECREASE_BOUNDS, x, y):
            self._step_total_stages(-1)
            return
        if self._contains(STAGES_INCREASE_BOUNDS, x, y):
            self._step_total_stages(1)
            return
        if self._contains(REPEATS_BOUNDS, x, y):
            self._update_rules(allow_repeats=not self.rules.allow_repeats)
            return
        if self._tracks and self._contains(TRACK_GRID_BOUNDS, x, y):
            self.open_track_grid()
            return
        if self._contains(PREVIOUS_TRACK_BOUNDS, x, y):
            self._change_track(-1)
            return
        if self._contains(NEXT_TRACK_BOUNDS, x, y):
            self._change_track(1)
            return
        if self._contains(TOGGLE_TRACK_BOUNDS, x, y):
            self.toggle_selected_track()
            return
        if self._contains(NEW_SEED_BOUNDS, x, y):
            self.tournament_seed_input.text = str(generate_seed())
            self._set_status("Nova semente gerada.", SUCCESS_COLOR)
            return
        if self._contains(AUTOMATIC_BOUNDS, x, y):
            self._update_rules(generation_mode="Automática")
            self.generate_automatic_sequence()
            return
        if self._contains(DRIVERS_BOUNDS, x, y):
            self.open_grid_view()
            return
        if self._contains(SAVED_TOURNAMENTS_BOUNDS, x, y):
            self.open_saved_tournaments()
            return
        if self._contains(CONFIRM_SERIES_BOUNDS, x, y):
            self.submit_configuration()
            return
        if self._catalog_error and self._contains(CONFIGURE_TRACK_BOUNDS, x, y):
            self._load_track_catalog()
            return
        should_open = configure_pressed and self._contains(
            CONFIGURE_TRACK_BOUNDS, x, y
        )
        if should_open:
            self.open_track_configuration()

    def on_mouse_scroll(self, x: int, y: int, scroll_x: int, scroll_y: int) -> None:
        """Scroll the sequence one stage at a time within its visible area."""

        x, y = self._logical_pointer(x, y)
        if 994 <= x <= 1245 and 256 <= y <= 378:
            self._sequence_scroll_index = min(
                self._max_sequence_scroll(),
                max(0, self._sequence_scroll_index - int(scroll_y)),
            )

    def _max_sequence_scroll(self) -> int:
        """Keep the last stage visible without exposing empty row slots."""

        return max(0, len(self._selected_track_ids) - len(SEQUENCE_ROW_BOUNDS))

    # -- campo do nome: cursor, clique, rolagem e teclas ---------------------------

    def _name_px(self, text: str) -> float:
        """Largura em pixels da janela de ``text`` na fonte do campo do nome."""

        if not text:
            # O texto vazio do pyglet pode devolver a largura medida antes.
            return 0.0
        measure = self._name_measure
        measure.font_size = _NAME_FONT_SIZE * self._canvas_fit().scale
        measure.text = text
        return measure.content_width

    def _text_field(self):
        """``(campo, limites, rolagem)`` do campo de texto em edicao (nome ou semente)."""

        if self._editing_seed:
            return self.tournament_seed_input, SEED_INPUT_BOUNDS, self._seed_shift
        return self.tournament_name_input, NAME_INPUT_BOUNDS, self._name_shift

    def _name_index_at(self, x: float) -> int:
        """Indice do cursor mais proximo de ``x`` (unidades de design) no campo focado."""

        fit = self._canvas_fit()
        field, bounds, shift = self._text_field()
        target = (x - bounds[0] - _NAME_TEXT_PAD) * fit.scale + shift
        text = field.text
        best, best_distance = 0, float("inf")
        for index in range(len(text) + 1):
            distance = abs(self._name_px(text[:index]) - target)
            if distance < best_distance:
                best, best_distance = index, distance
        return best

    def _name_edit(self, symbol: int) -> None:
        """Aplica uma tecla de edicao no campo focado, na posicao do cursor."""

        field = self._text_field()[0]
        text = field.text
        caret = min(self._name_caret, len(text))
        if symbol == arcade.key.BACKSPACE and caret > 0:
            text = text[: caret - 1] + text[caret:]
            caret -= 1
        elif symbol == arcade.key.DELETE and caret < len(text):
            text = text[:caret] + text[caret + 1 :]
        elif symbol == arcade.key.LEFT:
            caret = max(0, caret - 1)
        elif symbol == arcade.key.RIGHT:
            caret = min(len(text), caret + 1)
        elif symbol == arcade.key.HOME:
            caret = 0
        elif symbol == arcade.key.END:
            caret = len(text)
        field.text = text
        self._name_caret = caret
        self._name_blink = 0.0

    def _tick_name_keys(self, delta_time: float) -> None:
        """Piscada do cursor e repeticao da tecla segurada (BACKSPACE, setas...)."""

        self._name_blink += delta_time
        self._name_clock += delta_time
        if self._name_hold is None or not (self._editing_name or self._editing_seed):
            return
        if self._name_clock - self._name_last_event > _NAME_HOLD_TIMEOUT:
            self._name_hold = None
            return
        self._name_hold_time += delta_time
        while self._name_hold_time >= self._name_next_repeat:
            self._name_edit(self._name_hold)
            # Cada passo e um pouco mais rapido: a tecla acelera enquanto segura.
            self._name_interval = max(
                _NAME_REPEAT_MIN, self._name_interval * _NAME_REPEAT_ACCEL
            )
            self._name_next_repeat += self._name_interval

    def _draw_name_field(
        self, left: float, bottom: float, width: float, height: float, *, seed: bool = False
    ) -> None:
        """Texto do nome (ou da semente) com cursor piscando; o texto rola para o cursor ficar visivel.

        O desenho e adiado (como os textos da tela) e recortado a caixa, entao o
        comeco do texto some pela borda esquerda quando ele passa da caixa.
        """

        fit = self._canvas_fit()
        field = self.tournament_seed_input if seed else self.tournament_name_input
        editing = self._editing_seed if seed else self._editing_name
        text = field.text
        color = PRIMARY_TEXT_COLOR
        if seed and not text and not editing:
            text, color = "Automática", SECONDARY_TEXT_COLOR
        caret = min(self._name_caret, len(text)) if editing else 0
        if editing:
            self._name_caret = caret
        field_px = (width - 2 * _NAME_TEXT_PAD) * fit.scale
        caret_px = self._name_px(text[:caret])
        full_px = self._name_px(text)
        shift = self._seed_shift if seed else self._name_shift
        if caret_px - shift > field_px:
            shift = caret_px - field_px
        if caret_px - shift < 0:
            shift = caret_px
        shift = min(max(0.0, shift), max(0.0, full_px - field_px))
        if seed:
            self._seed_shift = shift
        else:
            self._name_shift = shift
        px, py = fit.to_window(left + _NAME_TEXT_PAD, bottom + height / 2)
        blink_on = editing and (self._name_blink % 1.0) < 0.55
        span = 8 * fit.scale

        def draw() -> None:
            label = self._name_label
            label.font_size = _NAME_FONT_SIZE * fit.scale
            label.text = text
            label.color = color
            label.x, label.y = px - shift, py
            # O recorte da caixa se soma ao recorte ativo, sem sair dele.
            previous = self.window.ctx.scissor
            self.window.ctx.scissor = self._scissor_rect(
                left, bottom, width, height, previous
            )
            try:
                label.draw()
                if blink_on:
                    cx = px - shift + caret_px
                    arcade.draw_line(cx, py - span, cx, py + span, PRIMARY_TEXT_COLOR, 1.5)
            finally:
                self.window.ctx.scissor = previous

        self._native_labels.append(SimpleNamespace(text=text, draw=draw))

    def on_key_release(self, symbol: int, modifiers: int) -> None:
        if symbol == self._name_hold:
            self._name_hold = None

    def on_text(self, text: str) -> None:
        """Edit the tournament name with the same data field used by validation."""

        if self._editing_name and text.isprintable():
            current = self.tournament_name_input.text
            caret = min(self._name_caret, len(current))
            chunk = text[: max(0, TOURNAMENT_NAME_LIMIT - len(current))]
            self.tournament_name_input.text = current[:caret] + chunk + current[caret:]
            self._name_caret = caret + len(chunk)
            self._name_blink = 0.0
        elif self._editing_seed and text.isprintable():
            current = self.tournament_seed_input.text
            caret = min(self._name_caret, len(current))
            self.tournament_seed_input.text = current[:caret] + text + current[caret:]
            self._name_caret = caret + len(text)
            self._name_blink = 0.0
        elif self._editing_laps and self._custom_laps is not None and text.isdigit():
            # Primeiro digito apos abrir o campo substitui o valor atual.
            base = "" if self._laps_replace_on_type else self._custom_laps
            self._laps_replace_on_type = False
            if len(base) < 3:
                self._type_custom_laps(base + text)

    def on_key_press(self, symbol: int, modifiers: int) -> None:
        if symbol == arcade.key.ESCAPE and self._open_rule is not None:
            self._open_rule = None
            return
        if not (self._editing_name or self._editing_seed or self._editing_laps):
            return
        if self._editing_seed:
            pasted = handle_clipboard_shortcut(
                self.window, symbol, modifiers, self.tournament_seed_input.text
            )
            if pasted is not None:
                if pasted.text != self.tournament_seed_input.text:
                    self.tournament_seed_input.text = pasted.text
                    self._name_caret = len(pasted.text)
                self._set_status(
                    pasted.message, SUCCESS_COLOR if pasted.ok else ERROR_COLOR
                )
                return
        if (self._editing_name or self._editing_seed) and symbol in _NAME_EDIT_KEYS:
            # Repeticoes do SO chegam como novos eventos da mesma tecla: elas so
            # atualizam o instante do evento; a repeticao propria cuida do resto.
            if symbol == self._name_hold:
                self._name_last_event = self._name_clock
                return
            self._name_hold = symbol
            self._name_last_event = self._name_clock
            self._name_hold_time = 0.0
            self._name_next_repeat = _NAME_REPEAT_DELAY
            self._name_interval = _NAME_REPEAT_START
            self._name_edit(symbol)
            return
        if (
            symbol == arcade.key.BACKSPACE
            and self._editing_laps
            and self._custom_laps is not None
        ):
            self._type_custom_laps(self._custom_laps[:-1])
        elif symbol in (arcade.key.ENTER, arcade.key.ESCAPE):
            self._editing_name = False
            self._editing_seed = False
            self._editing_laps = False

    def _sequence_index_at(self, x: int, y: int) -> int | None:
        for slot, bounds in enumerate(SEQUENCE_ROW_BOUNDS):
            index = self._sequence_scroll_index + slot
            if index < len(self._selected_track_ids) and self._contains(bounds, x, y):
                return index
        return None


    def _default_weather(self) -> str:
        """Clima padrão atual; valores legados contam como Seco."""

        current = self.rules.weather_mode
        return current if current in WEATHER_MODE_OPTIONS else WEATHER_OPTIONS[0]

    def _new_lap_weather(self) -> str:
        """Clima das voltas acrescentadas à pista destacada.

        Com sorteio, a pista já tem um clima sorteado: as voltas novas seguem o das
        voltas existentes. Caso contrário, valem o clima padrão da pista.
        """

        track = self.selected_track
        circuit_id = track["circuit_id"] if track is not None else ""
        if self._default_weather() == WEATHER_MODE_RANDOM:
            return self.configuration.weather_schedule.by_lap[-1]
        if circuit_id in self._selected_track_ids:
            index = self._selected_track_ids.index(circuit_id)
        else:
            index = len(self._selected_track_ids)
        return self._default_weather_for(circuit_id, index)

    def _default_weather_for(self, circuit_id: str, index: int) -> str:
        """Clima da etapa ``index`` pela regra do padrão: o escolhido ou um sorteio.

        Com "Aleatório", cada etapa recebe um clima de WEATHER_OPTIONS. Com a semente
        digitada, o sorteio segue dela (pista e posição entram na chave), entao a
        mesma sequencia sorteia os mesmos climas. Sem semente, o sorteio e livre e
        fica gravado na etapa.
        """

        current = self._default_weather()
        if current != WEATHER_MODE_RANDOM:
            return current
        try:
            seed = parse_optional_seed(self.tournament_seed_input.text)
        except ConfigurationFormError:
            seed = None
        if seed is None:
            rng = random.Random()
        else:
            rng = random.Random(f"{seed}:clima:{index}:{circuit_id}")
        return rng.choice(WEATHER_OPTIONS)

    def _fresh_configuration(self, track: dict) -> ConfigurationFormData:
        """Configuração inicial de uma pista: padrão de voltas e clima padrão."""

        base = configuration_for_track(track)
        # Etapas novas herdam as voltas customizadas enquanto o modo estiver ativo.
        laps = self._custom_laps_value() or base.laps
        return ConfigurationFormData(
            preset=base.preset,
            laps=laps,
            weather_schedule=WeatherSchedule.uniform(
                laps,
                self._default_weather_for(
                    track["circuit_id"], len(self._selected_track_ids)
                ),
            ),
        )

    # -- voltas padrao da sequencia -------------------------------------------

    def _laps_display(self) -> str:
        if self._custom_laps is None:
            return "Padrão"
        caret = "|" if self._editing_laps and caret_visible() else ""
        return f"Customizável: {self._custom_laps}{caret}"

    def _custom_laps_value(self) -> int | None:
        """Voltas digitadas, ou None fora do modo customizado ou se o valor for invalido."""

        if self._custom_laps is None or not self._custom_laps.isdigit():
            return None
        laps = int(self._custom_laps)
        try:
            WeatherSchedule.dry(laps)
        except ConfigurationFormError:
            return None
        return laps

    def _step_total_stages(self, step: int) -> None:
        """Carrossel de 1 a 24 etapas: voltar em 1 vai para 24, avancar em 24 vai para 1."""

        last = 24
        total = (self.rules.total_stages - 1 + step) % last + 1
        self._update_rules(total_stages=total)

    # -- listas suspensas das regras ---------------------------------------------

    def _rule_bounds(self, rule: str) -> tuple[int, int, int, int]:
        return {
            "scoring": SCORING_BOUNDS,
            "laps": LAPS_BOUNDS,
            "weather": WEATHER_BOUNDS,
            "tiebreak": TIEBREAK_BOUNDS,
        }[rule]

    def _rule_options(self, rule: str) -> tuple[str, ...]:
        return {
            "scoring": SCORING_OPTIONS,
            "laps": LAPS_MODE_OPTIONS,
            "weather": WEATHER_MODE_OPTIONS,
            "tiebreak": TIEBREAK_OPTIONS,
        }[rule]

    def _rule_value(self, rule: str) -> str:
        if rule == "scoring":
            return self.rules.scoring
        if rule == "tiebreak":
            return self.rules.tiebreak
        if rule == "weather":
            return self.rules.weather_mode
        return LAPS_MODE_OPTIONS[0] if self._custom_laps is None else LAPS_MODE_OPTIONS[1]

    def _press_rule(self, rule: str, x: float) -> None:
        """Clique numa caixa de regra: abre a lista; no texto de voltas customizadas, edita."""

        if rule == "laps" and self._custom_laps is not None:
            left, _, width, _ = LAPS_BOUNDS
            if x < left + width - 36:
                self._editing_laps = True
                self._laps_replace_on_type = True
                return
        self._open_rule = rule

    def _dropdown_index_at(self, rule: str, x: float, y: float) -> int | None:
        """Indice da opcao sob o ponteiro; a lista abre logo abaixo da caixa."""

        left, bottom, width, _ = self._rule_bounds(rule)
        for index in range(len(self._rule_options(rule))):
            top = bottom - OPTION_HEIGHT * index
            if self._contains((left, top - OPTION_HEIGHT, width, OPTION_HEIGHT), x, y):
                return index
        return None

    def _choose_rule_option(self, rule: str, index: int) -> None:
        option = self._rule_options(rule)[index]
        if rule == "scoring":
            self._update_rules(scoring=option)
        elif rule == "tiebreak":
            self._update_rules(tiebreak=option)
        elif rule == "weather":
            if option != self.rules.weather_mode and self._update_rules(weather_mode=option):
                self._apply_default_weather()
        elif option == LAPS_MODE_OPTIONS[1] and self._custom_laps is None:
            self._enable_custom_laps()
        elif option == LAPS_MODE_OPTIONS[0] and self._custom_laps is not None:
            self._disable_custom_laps()

    def _defer_panel(
        self,
        left: float,
        bottom: float,
        width: float,
        height: float,
        fill: tuple[int, ...],
        border: tuple[int, ...],
        highlight: tuple[float, float, float, float] | None = None,
    ) -> None:
        """Enfileira o fundo na mesma fila dos textos, para cobrir os que ja foram desenhados.

        As formas saem antes de todos os textos. Um fundo desenhado direto deixaria
        os textos das linhas de cima visiveis por cima da lista.
        """

        def paint() -> None:
            self._draw_rounded_panel(left, bottom, width, height, 6, fill, border)
            if highlight is not None:
                self._draw_rounded_rectangle(*highlight, 6, (38, 44, 56))

        def draw() -> None:
            if self._screen_camera is None:
                paint()
                return
            # Ativar a camera de design zera a tesoura: o recorte de quem desenha a
            # lista e reaplicado dentro da ativacao e restaurado para os rotulos seguintes.
            clip = self.window.ctx.scissor
            with self._screen_camera.activate():
                self.window.ctx.scissor = clip
                paint()
            self.window.ctx.scissor = clip

        self._native_labels.append(SimpleNamespace(text="", draw=draw))

    def _draw_open_dropdown(self) -> None:
        """Desenha a lista aberta por cima de tudo, com a opcao atual destacada."""

        rule = self._open_rule
        if rule is None:
            return
        left, bottom, width, _ = self._rule_bounds(rule)
        current = self._rule_value(rule)
        options = self._rule_options(rule)
        # Uma caixa so para a lista: um painel por opcao empilhava bordas e
        # sombras umas sobre as outras.
        selected = None
        if current in options:
            y = bottom - OPTION_HEIGHT * (options.index(current) + 1)
            selected = (left + 4, y + 3, width - 8, OPTION_HEIGHT - 6)
        height = OPTION_HEIGHT * len(options)
        self._defer_panel(
            left,
            bottom - height - 2,
            width,
            height,
            (21, 25, 34),
            PANEL_BORDER_COLOR,
            selected and (selected[0], selected[1] - 2, *selected[2:]),
        )
        for index, option in enumerate(options):
            self._native_text(
                option,
                left + 12,
                bottom - OPTION_HEIGHT * (index + 0.5) - 2,
                PRIMARY_TEXT_COLOR,
                11,
                anchor_y="center",
            ).draw()

    def _enable_custom_laps(self) -> None:
        self._custom_laps = str(self.configuration.laps)
        self._editing_laps = True
        self._laps_replace_on_type = True
        self._apply_custom_laps()

    def _disable_custom_laps(self) -> None:
        self._custom_laps = None
        self._editing_laps = False
        self._resize_stages(lambda track: configuration_for_track(track).laps)
        self._set_status("Voltas padrão de cada pista restauradas.", SECONDARY_TEXT_COLOR)

    def _type_custom_laps(self, text: str) -> None:
        self._custom_laps = text
        if text:
            self._apply_custom_laps()
        else:
            self._set_status("Digite o número de voltas.", SECONDARY_TEXT_COLOR)

    def _apply_custom_laps(self) -> None:
        laps = self._custom_laps_value()
        if laps is None:
            self._set_status("Voltas inválidas para uma corrida.", ERROR_COLOR)
            return
        self._resize_stages(lambda track: laps)
        self._set_status(f"{laps} voltas em todas as etapas.", SUCCESS_COLOR)

    def _resize_stages(self, laps_for) -> None:
        """Ajusta as voltas de todas as etapas da sequencia, com o clima padrao em cada volta.

        ``laps_for`` recebe o dicionario da pista e devolve as voltas dela. O clima
        volta ao padrao porque o numero de voltas define o tamanho do clima por volta.
        """

        catalog = {track["circuit_id"]: track for track in self._tracks}
        for index, circuit_id in enumerate(self._selected_track_ids):
            track = catalog[circuit_id]
            current = self._track_configurations.get(circuit_id)
            preset = (
                current.preset
                if current is not None
                else configuration_for_track(track).preset
            )
            laps = laps_for(track)
            if self._default_weather() == WEATHER_MODE_RANDOM and current is not None:
                # Sorteio ja feito: mudar as voltas nao deve sortear de novo a cada digito.
                weather = current.weather_schedule.by_lap[0]
            else:
                weather = self._default_weather_for(circuit_id, index)
            self._track_configurations[circuit_id] = ConfigurationFormData(
                preset=preset,
                laps=laps,
                weather_schedule=WeatherSchedule.uniform(laps, weather),
            )
            session = self._session_configurations.get(circuit_id)
            if session is not None:
                self._session_configurations[circuit_id] = SessionConfiguration(
                    1, laps, session.start_mode
                )
        if self.selected_track is not None:
            circuit_id = self.selected_track["circuit_id"]
            stored = self._track_configurations.get(circuit_id)
            self.configuration = (
                stored
                if stored is not None
                else self._fresh_configuration(self.selected_track)
            )
            self.laps_input.text = str(self.configuration.laps)
            self._update_weather_summary()

    def _apply_default_weather(self) -> None:
        """Grava o clima padrão em todas as voltas de cada pista da sequência.

        As etapas seguem editáveis: a pintura de uma etapa altera só essa etapa.
        """

        for index, circuit_id in enumerate(self._selected_track_ids):
            current = self._track_configurations[circuit_id]
            weather = self._default_weather_for(circuit_id, index)
            self._track_configurations[circuit_id] = ConfigurationFormData(
                preset=current.preset,
                laps=current.laps,
                weather_schedule=WeatherSchedule.uniform(current.laps, weather),
            )
        if self.selected_track is not None:
            circuit_id = self.selected_track["circuit_id"]
            if circuit_id in self._selected_track_ids:
                self.configuration = self._track_configurations[circuit_id]
            else:
                weather = self._default_weather_for(
                    circuit_id, len(self._selected_track_ids)
                )
                self.configuration = ConfigurationFormData(
                    preset=self.configuration.preset,
                    laps=self.configuration.laps,
                    weather_schedule=WeatherSchedule.uniform(
                        self.configuration.laps, weather
                    ),
                )
        mode = self._default_weather()
        detail = (
            "um sorteio por etapa"
            if mode == WEATHER_MODE_RANDOM
            else "em todas as etapas"
        )
        self._update_weather_summary()
        self._set_status(f"Clima padrão: {mode}, {detail}.", SUCCESS_COLOR)

    def _draw_button(
        self,
        bounds: tuple[int, int, int, int],
        label: str,
        icon: str,
        *,
        primary: bool = False,
        size: int = 11,
    ) -> None:
        """Botao com sombra, icone e rotulo centralizados em conjunto."""

        left, bottom, width, height = bounds
        fill, border = (
            ((222, 8, 30), (250, 35, 55))
            if primary
            else ((27, 31, 41), PANEL_BORDER_COLOR)
        )
        self._draw_rounded_panel(left, bottom, width, height, 9, fill, border)
        scale = self._canvas_fit().scale
        text_width = min(
            self._name_px(label) / scale * size / _NAME_FONT_SIZE, width - 44
        )
        start = left + (width - text_width - 24) / 2
        draw_icon(icon, start + 7, bottom + height / 2, PRIMARY_TEXT_COLOR)
        self._native_text(
            label,
            start + 24 + text_width / 2,
            bottom + height / 2,
            PRIMARY_TEXT_COLOR,
            size,
            fit_width=width - 32,
            anchor_x="center",
            anchor_y="center",
        ).draw()

    def _draw_selection_button(self) -> None:
        """Show whether the highlighted circuit participates in the sequence."""

        self._draw_button(
            TOGGLE_TRACK_BOUNDS, "Adicionar à sequência", "plus", primary=True
        )

    def _draw_new_seed_button(self) -> None:
        self._draw_button(NEW_SEED_BOUNDS, "Nova semente", "shuffle", size=8)

    def _draw_automatic_button(self) -> None:
        self._draw_button(
            AUTOMATIC_BOUNDS, "Gerar sequência automática", "shuffle", size=10
        )

    def _draw_drivers_button(self) -> None:
        self._draw_button(DRIVERS_BOUNDS, "Pilotos e grid", "car")

    def _draw_saved_tournaments_button(self) -> None:
        self._draw_button(SAVED_TOURNAMENTS_BOUNDS, "Simulações Salvas", "disk")

    def open_saved_tournaments(self) -> None:
        """Abra a lista de torneios salvos; "Voltar" retorna a esta tela."""

        from frontend.arcade.saved_tournaments_view import SavedTournamentsView

        self.window.show_view(SavedTournamentsView(return_view=self))

    def open_grid_view(self) -> None:
        """Abra a tela de pilotos; ela volta para esta mesma configuração."""

        from frontend.arcade.grid_view import GridView

        self.window.show_view(GridView(return_view=self))

    def _draw_confirmation_button(self) -> None:
        """Offer a visible action to finalize the chosen order."""

        self._draw_button(
            CONFIRM_SERIES_BOUNDS, "Confirmar torneio", "check", primary=True, size=12
        )

    def _draw_track_navigation(self) -> None:
        """Draw previous/next controls for all backend catalog entries."""

        if not self._tracks:
            return
        for bounds, symbol in ((PREVIOUS_TRACK_BOUNDS, "‹"), (NEXT_TRACK_BOUNDS, "›")):
            left, bottom, width, height = bounds
            self._draw_rounded_panel(
                left, bottom, width, height, 6, PANEL_COLOR, PANEL_BORDER_COLOR
            )
            self._native_text(
                symbol,
                left + width / 2,
                bottom + height / 2,
                PRIMARY_TEXT_COLOR,
                24,
                anchor_x="center",
                anchor_y="center",
            ).draw()
        left, bottom, width, height = TRACK_GRID_BOUNDS
        self._draw_rounded_panel(
            left, bottom, width, height, 6, PANEL_COLOR, PANEL_BORDER_COLOR
        )
        draw_icon("grid", left + width / 2, bottom + height / 2, PRIMARY_TEXT_COLOR)
        self._native_text(
            f"{self._selected_track_index + 1} / {len(self._tracks)}",
            1156,
            443,
            SECONDARY_TEXT_COLOR,
            11,
            anchor_x="center",
            anchor_y="center",
        ).draw()

    def _draw_rule_controls(self) -> None:
        """Draw compact controls matching the tournament rules panel."""

        # Centro do espaco livre entre a borda da caixa (576) e o campo de nome (508).
        self._native_text(
            "Regras do torneio",
            90,
            516,
            PRIMARY_TEXT_COLOR,
            20,
            anchor_y="center",
        ).draw()
        left, bottom, width, height = NAME_INPUT_BOUNDS
        self._draw_rounded_panel(
            left,
            bottom,
            width,
            height,
            7,
            (21, 25, 34),
            (111, 127, 148) if self._editing_name else PANEL_BORDER_COLOR,
        )
        self._draw_name_field(left, bottom, width, height)
        seed_left, seed_bottom, seed_width, seed_height = SEED_INPUT_BOUNDS
        self._draw_rounded_panel(
            seed_left,
            seed_bottom,
            seed_width,
            seed_height,
            7,
            (21, 25, 34),
            (111, 127, 148) if self._editing_seed else PANEL_BORDER_COLOR,
        )
        self._draw_name_field(
            seed_left, seed_bottom, seed_width, seed_height, seed=True
        )
        self._draw_new_seed_button()
        labels = (
            ("Nome do torneio", 462),
            ("Sistema de pontuação", 420),
            ("Total de etapas", 378),
            ("Voltas padrão", 336),
            ("Clima padrão", 294),
            ("Permitir repetição de pista", 252),
            ("Critério de desempate", 210),
            ("Semente", 168),
        )
        icons = (
            "user", "trophy", "clock", "gauge", "sun", "repeat", "trophy", "dice"
        )
        for (_, y), icon in zip(labels, icons):
            draw_icon(icon, 73, y + 6, SECONDARY_TEXT_COLOR)
        for label, y in labels:
            self._native_text(
                label,
                86,
                y,
                SECONDARY_TEXT_COLOR,
                10 if label == "Permitir repetição de pista" else 11,
            ).draw()
        for bounds, value in (
            (SCORING_BOUNDS, self.rules.scoring),
            (LAPS_BOUNDS, self._laps_display()),
            (WEATHER_BOUNDS, self.rules.weather_mode),
            (TIEBREAK_BOUNDS, self.rules.tiebreak),
        ):
            left, bottom, width, height = bounds
            self._draw_rounded_panel(
                left, bottom, width, height, 7, (21, 25, 34), PANEL_BORDER_COLOR
            )
            self._native_text(
                value,
                left + 12,
                bottom + height / 2,
                PRIMARY_TEXT_COLOR,
                11,
                anchor_y="center",
            ).draw()
            draw_icon(
                "chevron", left + width - 18, bottom + height / 2, PRIMARY_TEXT_COLOR
            )
        for bounds, label in (
            (STAGES_DECREASE_BOUNDS, "−"),
            (STAGES_INCREASE_BOUNDS, "+"),
        ):
            left, bottom, width, height = bounds
            self._draw_rounded_panel(
                left, bottom, width, height, 7, (21, 25, 34), PANEL_BORDER_COLOR
            )
            self._native_text(
                label,
                left + width / 2,
                bottom + height / 2,
                PRIMARY_TEXT_COLOR,
                15,
                anchor_x="center",
                anchor_y="center",
            ).draw()
        self._native_text(
            str(self.rules.total_stages),
            334,
            384,
            PRIMARY_TEXT_COLOR,
            12,
            anchor_x="center",
            anchor_y="center",
        ).draw()
        left, bottom, width, height = REPEATS_BOUNDS
        self._draw_rounded_panel(
            left,
            bottom,
            width,
            height,
            14,
            (222, 8, 30) if self.rules.allow_repeats else (57, 67, 81),
            PANEL_BORDER_COLOR,
        )
        arcade.draw_circle_filled(
            left + (width - 14 if self.rules.allow_repeats else 14),
            bottom + height / 2,
            9,
            PRIMARY_TEXT_COLOR,
            # O padrao do Arcade usa poucos lados para raios pequenos e, com a
            # janela ampliada, o botao parecia um octogono.
            num_segments=64,
        )
        self._native_text(
            "Ativado" if self.rules.allow_repeats else "Desativado",
            334,
            REPEATS_BOUNDS[1] + REPEATS_BOUNDS[3] / 2,
            SECONDARY_TEXT_COLOR,
            11,
            anchor_y="center",
        ).draw()

    def _draw_preview(self) -> None:
        """Render a schematic of the selected track from backend geometry."""

        left, bottom, width, height = TRACK_PREVIEW_BOUNDS
        self._draw_rounded_panel(
            left, bottom, width, height, 7, PREVIEW_BACKGROUND_COLOR, PANEL_BORDER_COLOR
        )
        draw_preview_background(left, bottom, width, height, 9)
        if self._preview is None:
            message = self._preview_error or "Carregando geometria..."
            self._native_text(
                message,
                left + width / 2,
                bottom + height / 2,
                ERROR_COLOR if self._preview_error else SECONDARY_TEXT_COLOR,
                10,
                anchor_x="center",
                anchor_y="center",
                width=width - 30,
                align="center",
                multiline=True,
            ).draw()
            return
        self._preview.draw()

    def _draw_track_texts(self) -> None:
        """Draw the catalog, selected order and top-level tournament headings."""

        track = self.selected_track
        name = (
            track["name"]
            if track
            else (
                "Carregando pistas..."
                if self._catalog_loading
                else "Pistas indisponíveis"
            )
        )
        length = (
            f"{track['lap_length_m'] / 1000:.3f} km".replace(".", ",") if track else ""
        )
        # Mesmo nivel do titulo de regras: centro do espaco entre a borda e o catalogo.
        self._native_text(
            "Seleção de pistas",
            632,
            516,
            PRIMARY_TEXT_COLOR,
            20,
            anchor_y="center",
        ).draw()
        for label, x, y, color, size in (
            ("SIMULADOR DE CORRIDA", 134, 679, SECONDARY_TEXT_COLOR, 11),
            ("Configuração do torneio", 48, 578, PRIMARY_TEXT_COLOR, 31),
            ("CATÁLOGO DE PISTAS", 611, 460, ACCENT_COLOR, 10),
            (name, 611, 430, PRIMARY_TEXT_COLOR, 18),
            ("Clique na prévia para configurar", 611, 112, SECONDARY_TEXT_COLOR, 9),
            (
                f"SEQUÊNCIA • {len(self._selected_track_ids)} pista(s)",
                994,
                386,
                ACCENT_COLOR,
                10,
            ),
        ):
            self._native_text(
                label, x, y, color, size, fit_width=408 if x == 611 else None
            ).draw()
        # Extensao e voltas logo abaixo do nome da pista.
        info = (
            f"Extensão: {length} · {self.configuration.laps} voltas"
            if track
            else f"{self.configuration.laps} voltas"
        )
        preview_left, _preview_bottom, preview_width, _preview_height = TRACK_PREVIEW_BOUNDS
        self._native_text(
            info,
            preview_left,
            408,
            SECONDARY_TEXT_COLOR,
            10,
            width=preview_width,
        ).draw()
        names = {item["circuit_id"]: item["name"] for item in self._tracks}
        for slot, bounds in enumerate(SEQUENCE_ROW_BOUNDS):
            index = self._sequence_scroll_index + slot
            left, bottom, width, height = bounds
            selected = (
                index < len(self._selected_track_ids)
                and self.selected_track is not None
                and self._selected_track_ids[index] == self.selected_track["circuit_id"]
            )
            self._draw_rounded_panel(
                left,
                bottom + 1,
                width,
                height - 2,
                8,
                (62, 20, 28) if selected else (20, 24, 32),
                PANEL_BORDER_COLOR,
            )
            if index >= len(self._selected_track_ids):
                continue
            if selected:
                # Faixa recortada do proprio contorno do bloco, para acompanhar
                # os cantos arredondados.
                outline = rounded_points(left + 1, bottom + 2, width - 2, height - 4, 8)
                fill_convex(
                    list(dict.fromkeys((min(x, left + 6), y) for x, y in outline)),
                    ACCENT_COLOR,
                )
            circuit_id = self._selected_track_ids[index]
            self._native_text(
                f"{index + 1}.  {names[circuit_id]}",
                left + 14,
                bottom + height / 2,
                PRIMARY_TEXT_COLOR,
                10,
                fit_width=width - 36,
                anchor_y="center",
            ).draw()
            if not self._contains(bounds, *self._pointer):
                self._native_text(
                    "||",
                    left + width - 20,
                    bottom + height / 2,
                    SECONDARY_TEXT_COLOR,
                    10,
                    anchor_y="center",
                ).draw()
                continue
            # Com o ponteiro na linha, a marca de arrasto vira o botao de remover.
            center_x, center_y = left + width - 17, bottom + height / 2
            over = self._on_remove_mark(index, *self._pointer)
            color = PRIMARY_TEXT_COLOR if over else SECONDARY_TEXT_COLOR
            for slope in (1, -1):
                arcade.draw_line(
                    center_x - 4,
                    center_y - 4 * slope,
                    center_x + 4,
                    center_y + 4 * slope,
                    color,
                    1.5,
                )
        if len(self._selected_track_ids) > len(SEQUENCE_ROW_BOUNDS):
            visible_start = self._sequence_scroll_index + 1
            visible_end = min(
                len(self._selected_track_ids),
                self._sequence_scroll_index + len(SEQUENCE_ROW_BOUNDS),
            )
            self._native_text(
                f"Role para ver etapas {visible_start}–{visible_end} de {len(self._selected_track_ids)}",
                994,
                112,
                SECONDARY_TEXT_COLOR,
                9,
            ).draw()
            self._draw_sequence_scrollbar()

    def _draw_sequence_scrollbar(self) -> None:
        """Show the visible fraction of the sequence beside its fixed row slots."""

        left, bottom, width, height = SEQUENCE_SCROLL_BOUNDS
        total = len(self._selected_track_ids)
        visible = len(SEQUENCE_ROW_BOUNDS)
        thumb_height = max(18, height * visible / total)
        available_travel = height - thumb_height
        thumb_bottom = bottom + available_travel * (
            1 - self._sequence_scroll_index / self._max_sequence_scroll()
        )
        arcade.draw_lbwh_rectangle_filled(
            left, bottom, width, height, PANEL_BORDER_COLOR
        )
        arcade.draw_lbwh_rectangle_filled(
            left, thumb_bottom, width, thumb_height, ACCENT_COLOR
        )

    @staticmethod
    def _contains(bounds: tuple[int, int, int, int], x: int, y: int) -> bool:
        """Return whether a pointer lies inside one custom control."""

        left, bottom, width, height = bounds
        return left <= x <= left + width and bottom <= y <= bottom + height

    @staticmethod
    def _draw_rounded_rectangle(
        left: float,
        bottom: float,
        width: float,
        height: float,
        radius: float,
        color: tuple[int, ...],
    ) -> None:
        """Fill a rounded rectangle with Arcade's basic primitives."""

        radius = min(radius, width / 2, height / 2)
        arcade.draw_lbwh_rectangle_filled(
            left + radius, bottom, width - 2 * radius, height, color
        )
        arcade.draw_lbwh_rectangle_filled(
            left, bottom + radius, width, height - 2 * radius, color
        )
        for center_x in (left + radius, left + width - radius):
            for center_y in (bottom + radius, bottom + height - radius):
                arcade.draw_circle_filled(center_x, center_y, radius, color, num_segments=48)

    @classmethod
    def _draw_rounded_panel(
        cls,
        left: float,
        bottom: float,
        width: float,
        height: float,
        radius: float,
        fill_color: tuple[int, ...],
        border_color: tuple[int, ...],
    ) -> None:
        """Draw a shadowed, one-pixel bordered rounded panel."""

        radius = max(radius, min(9, height / 3))
        draw_shadow(left, bottom, width, height, radius)
        fill_convex(
            rounded_points(left, bottom, width, height, radius), border_color
        )
        fill_convex(
            rounded_points(
                left + 1, bottom + 1, width - 2, height - 2, max(radius - 1, 0)
            ),
            fill_color,
        )

    def _draw_panels(self) -> None:
        """Draw the three content cards declared by the shared layout."""

        for panel in self.layout.panels:
            bounds = panel.bounds
            arcade.draw_lbwh_rectangle_filled(
                bounds.x, bounds.y, bounds.width, bounds.height, PANEL_COLOR
            )
            arcade.draw_lbwh_rectangle_outline(
                bounds.x,
                bounds.y,
                bounds.width,
                bounds.height,
                PANEL_BORDER_COLOR,
                2,
            )

    def _create_static_texts(self) -> tuple[arcade.Text, ...]:
        """Create cached text objects for the static screen contents."""

        texts = [
            arcade.Text(
                self.layout.title,
                48,
                676,
                PRIMARY_TEXT_COLOR,
                26,
                bold=True,
            ),
            arcade.Text(
                self.layout.subtitle,
                48,
                652,
                SECONDARY_TEXT_COLOR,
                13,
            ),
        ]
        texts.extend(
            arcade.Text(
                panel.title,
                panel.bounds.x + 24,
                panel.bounds.top - 38,
                PRIMARY_TEXT_COLOR,
                16,
                bold=True,
            )
            for panel in self.layout.panels
        )
        for control in self.layout.controls:
            if control.kind == "button":
                continue
            if control.kind == "dynamic_read_only":
                texts.append(self._read_only_label(control))
                continue
            if control.kind == "read_only":
                texts.extend(self._read_only_texts(control))
            else:
                texts.append(
                    arcade.Text(
                        control.label,
                        control.bounds.x,
                        control.bounds.y + 36,
                        SECONDARY_TEXT_COLOR,
                        11,
                    )
                )
        return tuple(texts)

    @staticmethod
    def _read_only_label(control: Control) -> arcade.Text:
        """Create the label used by a dynamic immutable presentation value."""

        return arcade.Text(
            control.label,
            control.bounds.x,
            control.bounds.y + 27,
            SECONDARY_TEXT_COLOR,
            11,
        )

    @staticmethod
    def _read_only_texts(control: Control) -> tuple[arcade.Text, arcade.Text]:
        """Create cached label and value text for one immutable ETL field."""

        return (
            arcade.Text(
                control.label,
                control.bounds.x,
                control.bounds.y + 27,
                SECONDARY_TEXT_COLOR,
                11,
            ),
            arcade.Text(
                control.value,
                control.bounds.x,
                control.bounds.y + 4,
                PRIMARY_TEXT_COLOR,
                12,
                width=control.bounds.width,
            ),
        )


def create_parameters_window() -> arcade.Window:
    """Create the single desktop window and show its initial ParametersView.

    The window is resizable and starts at the preferred size only when the
    screen can hold it; on smaller or HiDPI-scaled screens it starts reduced,
    keeping the aspect ratio. Fixed-layout screens scale with it.
    """

    layout = build_initial_configuration_layout()
    width, height = initial_window_size(
        TOURNAMENT_WINDOW_SIZE, screen_size_in_window_units()
    )
    window = arcade.Window(width, height, layout.title, resizable=True)
    # pyglet 2.1 on X11 applies size hints in physical pixels, so under a 2×
    # desktop scale this minimum is effectively halved. It is only a guard
    # against unusable sizes; set_size has the same quirk, which is why the
    # views never resize the window themselves. Nunca maior que a janela
    # inicial, para o minimo nao forcar a janela para fora da tela.
    window.set_minimum_size(
        min(MINIMUM_WINDOW_SIZE[0], width), min(MINIMUM_WINDOW_SIZE[1], height)
    )
    window.show_view(ParametersView(simulation_runner=backend_simulation_runner))
    return window


def backend_simulation_runner(
    plan: SimulationPlan,
    progress: Callable[[LaunchProgress], None],
    cancelled: Callable[[], bool] = lambda: False,
    on_trajectory: Callable[[dict], None] = lambda series: None,
    on_meta: Callable[[dict], None] = lambda meta: None,
    on_stage_done: Callable[[int, LaunchedRace], None] = lambda number, launched: None,
) -> LaunchOutcome:
    """Runner de producao: roda o plano no backend HTTP configurado."""

    return launch_plan(
        plan,
        HttpRaceClient(),
        progress,
        cancelled,
        on_trajectory,
        on_meta,
        on_stage_done=on_stage_done,
    )
