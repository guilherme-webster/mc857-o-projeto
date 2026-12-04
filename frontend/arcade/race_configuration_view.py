"""Configure one tournament stage, including in-place weather editing."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from queue import Empty, SimpleQueue
from threading import Thread
from typing import TYPE_CHECKING

import arcade

from frontend.arcade.button_text import fit_button_text
from frontend.arcade.canvas_fit import CanvasFit
from frontend.arcade.configuration_state import (
    CRASH_RESPONSE_KEYS,
    INCIDENT_STEPS,
    MAX_LAPS,
    MECHANICAL_RESPONSE_KEYS,
    WEATHER_MODE_RANDOM,
    WEATHER_OPTIONS,
    ConfigurationFormError,
    CrashResponseChances,
    IncidentChances,
    MechanicalResponseChances,
    SessionConfiguration,
    WeatherSchedule,
)
from frontend.arcade.drawing import (
    caret_visible,
    draw_rounded_panel,
    draw_rounded_rectangle,
)
from frontend.arcade.menu_decor import (
    draw_icon,
    draw_preview_background,
    draw_shadow,
    draw_slash,
)
from frontend.arcade.screen_chrome import draw_header
from frontend.arcade.theme import (
    ACCENT_COLOR,
    ERROR_COLOR,
    MENU_BACKGROUND_COLOR,
    PANEL_BORDER_COLOR,
    PREVIEW_BACKGROUND_COLOR,
    PRIMARY_TEXT_COLOR,
    SECONDARY_TEXT_COLOR,
    WEATHER_ICON_PATHS,
    WEATHER_TIMELINE_COLORS,
)
from frontend.arcade.track_client import fetch_track
from frontend.arcade.track_map import TrackMap

if TYPE_CHECKING:
    from frontend.arcade.parameters_view import ParametersView


# Design canvas of this screen: 1280x720, o padrao das telas de configuracao.
# Every *_BOUNDS constant and draw call uses absolute x and these units. O canvas
# visivel vai de x=CANVAS_ORIGIN_X ate CANVAS_ORIGIN_X + DESIGN_SIZE[0]. O
# conteudo (x de 450 a 1640) fica centrado nele, com 45 unidades de margem em
# cada lado. Os y cabem em 0..720: cabecalho 672..720, faixa da etapa 542..612,
# colunas 16..590.
CANVAS_ORIGIN_X = 405
#: Base visivel do canvas: o conteudo (y 40..668) cabe abaixo do cabecalho.
CANVAS_ORIGIN_Y = 20
DESIGN_SIZE = (1280, 720)
TRACK_MAP_BOUNDS = (474, 214, 492, 226)
# Sliders de incidentes, abaixo do mapa: (esquerda, base, largura, altura) da
# area clicavel de cada trilho.
INCIDENT_LABELS = {
    "contact": "Batida entre carros",
    "spin": "Rodada na chuva",
    "mechanical": "Quebra mecânica",
}
INCIDENT_SLIDER_BOUNDS = {
    "contact": (668, 130, 216, 28),
    "spin": (668, 94, 216, 28),
    "mechanical": (668, 58, 216, 28),
}
# A mesma area alterna entre os dois grupos de sliders.
SLIDER_TAB_BOUNDS = {
    "incidents": (474, 170, 156, 32),
    "response": (642, 170, 156, 32),
    "mechanical": (810, 170, 156, 32),
}
SLIDER_TAB_LABELS = {
    "incidents": "Chances",
    "response": "Pós-acidente",
    "mechanical": "Pós-quebra",
}
SLIDER_TAB_ICONS = {"incidents": "dice", "response": "warning", "mechanical": "wrench"}
CRASH_RESPONSE_LABELS = {
    "red": "Bandeira vermelha",
    "sc": "Safety car",
    "vsc": "Safety car virtual",
    "yellow": "Bandeira amarela",
}
CRASH_SLIDER_BOUNDS = {
    key: (668, 136 - 29 * index, 216, 26)
    for index, key in enumerate(CRASH_RESPONSE_KEYS)
}
# Cinco linhas, um pouco mais juntas que nas outras abas.
MECHANICAL_SLIDER_BOUNDS = {
    key: (668, 141 - 24 * index, 216, 23)
    for index, key in enumerate(MECHANICAL_RESPONSE_KEYS)
}
MECHANICAL_RESPONSE_LABELS = {**CRASH_RESPONSE_LABELS, "none": "Sem bandeira"}
CRASH_STEP = 5
SESSION_FIELD_BOUNDS = {
    "first_lap": (1030, 444, 278, 38),
    "last_lap": (1338, 444, 278, 38),
}
# Os botoes "-" e "+" sao segmentos do proprio campo, sem folga entre eles.
_STEPPER_WIDTH = 38
SESSION_STEPPER_BOUNDS = {
    field: (
        (left + width - 2 * _STEPPER_WIDTH, bottom, _STEPPER_WIDTH, height),
        (left + width - _STEPPER_WIDTH, bottom, _STEPPER_WIDTH, height),
    )
    for field, (left, bottom, width, height) in SESSION_FIELD_BOUNDS.items()
}
# Botoes de acao ficam no canto inferior direito da caixa de clima.
# Raio dos cantos dos botoes (+/-, paleta de clima e acoes). Limitado pela metade
# da altura, como em ``draw_rounded_rectangle``.
BUTTON_RADIUS = 9
FIELD_RADIUS = 7
CARD_RADIUS = 14
# Os dois cartoes da tela, no formato dos da tela inicial.
TRACK_CARD_BOUNDS = (450, 40, 540, 550)
SESSION_CARD_BOUNDS = (1010, 40, 630, 550)
RESET_BOUNDS = (1146, 56, 150, 40)
CANCEL_BOUNDS = (1306, 56, 150, 40)
SAVE_BOUNDS = (1466, 56, 150, 40)
# Caixa de clima: x 1010..1640 (centro 1325). Paleta (130+10+160+10+180 = 490 px)
# e campos de volta (120+10+120 = 250 px) sao centralizados nesse eixo.
WEATHER_PALETTE_BOUNDS = {
    "Seco": (1080, 314, 130, 40),
    "Chuva leve": (1220, 314, 160, 40),
    "Chuva intensa": (1390, 314, 180, 40),
}
WEATHER_START_BOUNDS = (1200, 244, 120, 40)
WEATHER_END_BOUNDS = (1330, 244, 120, 40)
WEATHER_TIMELINE_BOUNDS = (1030, 172, 580, 24)


def weather_breakdown(schedule: WeatherSchedule) -> list[str]:
    """Uma linha por condicao climatica, listando as voltas em que ela ocorre.

    Exemplo: ``"Seco: voltas 1-3, 6"``. As voltas de cada condicao sao agrupadas
    em faixas consecutivas (``a-b``), na ordem de ``WEATHER_OPTIONS``. Condicoes
    sem nenhuma volta nao aparecem.
    """

    laps_by_weather: dict[str, list[int]] = {weather: [] for weather in WEATHER_OPTIONS}
    for lap, weather in enumerate(schedule.by_lap, start=1):
        laps_by_weather[weather].append(lap)

    lines: list[str] = []
    for weather in WEATHER_OPTIONS:
        laps = laps_by_weather[weather]
        if not laps:
            continue
        runs: list[str] = []
        start = previous = laps[0]
        for lap in laps[1:] + [None]:
            if lap is not None and lap == previous + 1:
                previous = lap
                continue
            runs.append(f"{start}-{previous}" if previous != start else f"{start}")
            if lap is not None:
                start = previous = lap
        lines.append(f"{weather}: voltas {', '.join(runs)}")
    return lines


class RaceConfigurationView(arcade.View):
    """Edit one stage and summarize its track and existing weather schedule."""

    def __init__(
        self,
        parent: ParametersView,
        schedule: WeatherSchedule,
        *,
        circuit_id: str,
        track_name: str,
        stage_index: int = 1,
        session: SessionConfiguration | None = None,
        track_loader: Callable[[str], dict] = fetch_track,
        incidents: IncidentChances | None = None,
        crash_response: CrashResponseChances | None = None,
        mechanical_response: MechanicalResponseChances | None = None,
    ) -> None:
        super().__init__()
        # Tamanho e largura de design de cada rotulo desenhado neste quadro. Criados
        # antes de qualquer chamada que os use, e reiniciados em on_draw.
        self._label_sizes: dict[arcade.Text, float] = {}
        self._label_widths: dict[arcade.Text, float] = {}
        self._text_cache: dict[tuple, tuple[arcade.Text, float]] = {}
        self.parent = parent
        self.schedule = schedule
        self.circuit_id = circuit_id
        self.track_name = track_name
        self.stage_index = stage_index
        self.session = session or SessionConfiguration(1, schedule.total_laps)
        self._track_loader = track_loader
        self.incidents = incidents or IncidentChances()
        self._incident_drag: str | None = None
        self.crash_response = crash_response or CrashResponseChances()
        self._slider_tab = "incidents"
        # Ponto de partida do arrasto: a reparticao parte dele, senao passar
        # por 100% apagaria as proporcoes dos outros.
        self.mechanical_response = mechanical_response or MechanicalResponseChances()
        self._drag_base = self.crash_response
        self._results: SimpleQueue[tuple[str, object]] = SimpleQueue()
        self._loading = False
        self._preview: TrackMap | None = None
        self._track_error: str | None = None
        self._status = "Ajuste os parâmetros desta etapa."
        self.selected_weather = "Seco"
        self._weather_start_text = "1"
        self._weather_end_text = str(schedule.total_laps)
        self._weather_focused_field: str | None = None
        self._weather_replace_on_type = False
        # Campos "Volta inicial"/"Volta final" digitaveis: o texto so existe
        # enquanto o campo tem foco; fora dele o campo mostra a sessao.
        self._session_focused_field: str | None = None
        # Setas de etapa anterior/proxima, recalculadas a cada quadro.
        self._stage_arrows: dict[str, tuple[float, float, float, float]] = {}
        self._session_replace_on_type = False
        self._session_text: dict[str, str] = {"first_lap": "", "last_lap": ""}
        self._weather_drag_start: int | None = None
        self._weather_drag_end: int | None = None
        self._weather_icons = {
            weather: arcade.load_texture(path)
            for weather, path in WEATHER_ICON_PATHS.items()
        }

    def on_show_view(self) -> None:
        """Apply the background and start loading the track preview.

        The window keeps whatever size the user chose; drawing and pointer
        input go through :meth:`_canvas_fit` instead of resizing the window.
        """

        arcade.set_background_color(MENU_BACKGROUND_COLOR)
        self._load_track()

    def _canvas_fit(self) -> CanvasFit:
        """Current uniform mapping between the design canvas and the window."""

        return CanvasFit.fit(DESIGN_SIZE, self.window.get_size())

    def _canvas_camera(self) -> arcade.Camera2D:
        """Camera que mostra o canvas a partir de x=CANVAS_ORIGIN_X."""

        fit = self._canvas_fit()
        width, height = fit.logical_width, fit.logical_height
        return arcade.Camera2D(
            projection=arcade.LBWH(-width / 2, -height / 2, width, height),
            viewport=arcade.LBWH(*fit.viewport),
            position=(width / 2 + CANVAS_ORIGIN_X, height / 2 + CANVAS_ORIGIN_Y),
            window=self.window,
        )

    def _logical_pointer(self, x: float, y: float) -> tuple[float, float]:
        """Convert window pointer coordinates to design-canvas units."""

        design_x, design_y = self._canvas_fit().to_logical(x, y)
        return design_x + CANVAS_ORIGIN_X, design_y + CANVAS_ORIGIN_Y

    def _load_track(self) -> None:
        if self._loading or self._preview is not None:
            return
        self._loading = True

        def load() -> None:
            try:
                payload = self._track_loader(self.circuit_id)
            except Exception as error:  # noqa: BLE001 - external HTTP boundary
                self._results.put(("error", type(error).__name__))
            else:
                self._results.put(("success", payload))

        Thread(target=load, name="race-configuration-preview", daemon=True).start()

    def on_update(self, delta_time: float) -> None:
        del delta_time
        try:
            outcome, payload = self._results.get_nowait()
        except Empty:
            return
        self._loading = False
        if outcome == "error":
            self._track_error = str(payload)
            return
        try:
            left, bottom, width, height = TRACK_MAP_BOUNDS
            self._preview = TrackMap(
                payload, TRACK_MAP_BOUNDS, padding=18
            )
        except ValueError as error:
            self._track_error = str(error)

    def on_draw(self) -> None:
        """Draw the design canvas scaled to the window.

        Shapes go through the canvas camera. Labels go through :meth:`_draw_label`,
        which rasterizes them at window resolution so they stay sharp at any scale.
        The label registries hold only this frame's labels, so they are rebuilt
        here and never grow.
        """

        self.clear(color=MENU_BACKGROUND_COLOR)
        self._label_sizes = {}
        self._label_widths = {}
        # Built per frame: it is cheap and always matches the current size,
        # including resizes that happened while another view was shown.
        with self._canvas_camera().activate():
            self._draw_canvas()

    def _draw_canvas(self) -> None:
        self._draw_header()
        self._draw_stage_header()
        self._draw_session()
        self._draw_track_summary()
        self._draw_incidents()
        self._draw_weather_editor()
        self._draw_weather_actions()

    def _draw_header(self) -> None:
        draw_header(self.window)
        self._text("Configuração da corrida", 450, 630, 31, anchor_y="center")

    def _draw_stage_header(self) -> None:
        """Navegacao entre etapas, na linha do titulo e alinhada a direita."""

        total = len(self.parent.selected_track_ids)
        stage_text = (
            "ETAPA ÚNICA" if total <= 1 else f"ETAPA {self.stage_index} DE {total}"
        )
        center_y = 630
        arrow_size = 34
        self._stage_arrows = {}
        # Carrossel ciclico: com mais de uma etapa, as setas sempre aparecem.
        if total <= 1:
            self._text(
                stage_text, 1640, center_y, 10, ACCENT_COLOR,
                anchor_x="right", anchor_y="center",
            )
            return
        bottom = center_y - arrow_size / 2
        self._stage_arrows["previous"] = (1436, bottom, arrow_size, arrow_size)
        self._stage_arrows["next"] = (1606, bottom, arrow_size, arrow_size)
        self._text(
            stage_text, 1538, center_y, 10, ACCENT_COLOR,
            anchor_x="center", anchor_y="center",
        )
        for key, bounds in self._stage_arrows.items():
            self._button(bounds, "‹" if key == "previous" else "›")

    def _draw_card(self, bounds: tuple[int, int, int, int], title: str) -> None:
        """Cartao com titulo, barra vermelha e divisoria, como na tela inicial."""

        self._panel(bounds, (19, 27, 37), radius=CARD_RADIUS)
        left, bottom, width, height = bounds
        top = bottom + height
        draw_slash(left + 24, top - 30)
        self._text(title, left + 48, top - 30, 20, anchor_y="center")
        self._divider(left + 24, top - 55, width - 48)

    @staticmethod
    def _divider(left: float, y: float, width: float) -> None:
        arcade.draw_line(left, y, left + width, y, PANEL_BORDER_COLOR, 1)

    def _draw_session(self) -> None:
        self._draw_card(SESSION_CARD_BOUNDS, "Sessão e clima")
        self._text("VOLTAS DA CORRIDA", 1030, 514, 10, ACCENT_COLOR)
        labels = (
            ("Volta inicial", 1030),
            ("Volta final", 1338),
        )
        for label, x in labels:
            self._text(label, x, 490, 11, SECONDARY_TEXT_COLOR)
        for key, value in (
            ("first_lap", str(self.session.first_lap)),
            ("last_lap", str(self.session.last_lap)),
        ):
            bounds = SESSION_FIELD_BOUNDS[key]
            focused = self._session_focused_field == key
            if focused:
                value = self._session_text[key]
            self._panel(bounds)
            if focused:
                arcade.draw_lbwh_rectangle_outline(*bounds, ACCENT_COLOR, 2)
            value_x = bounds[0] + (bounds[2] - 2 * _STEPPER_WIDTH) / 2
            value_y = bounds[1] + 19
            label = self._text(
                value,
                value_x,
                value_y,
                12,
                anchor_x="center",
                anchor_y="center",
            )
            # Cursor como linha logo apos o numero: o texto nao muda de largura, entao
            # ele nao treme quando o cursor aparece e some.
            if focused and caret_visible():
                self._draw_caret_after(label, value_x, value_y)
            for button_bounds, symbol in zip(
                SESSION_STEPPER_BOUNDS[key], ("−", "+"), strict=True
            ):
                arcade.draw_line(
                    button_bounds[0],
                    button_bounds[1] + 1,
                    button_bounds[0],
                    button_bounds[1] + button_bounds[3] - 1,
                    PANEL_BORDER_COLOR,
                    1,
                )
                self._text(
                    symbol,
                    button_bounds[0] + button_bounds[2] / 2,
                    button_bounds[1] + button_bounds[3] / 2,
                    15,
                    anchor_x="center",
                    anchor_y="center",
                )

    def _draw_caret_after(self, label: arcade.Text, x: float, y: float) -> None:
        """Linha de cursor logo depois do texto ``label``, centralizado em (x, y) de design.

        Desenhada dentro da camera do canvas, em unidades de design: forma nunca
        passa pela camera padrao, so o texto passa.
        """

        caret_x = x + self._label_width(label) / 2 + 2
        half = self._label_height(label) * 0.4
        arcade.draw_line(caret_x, y - half, caret_x, y + half, PRIMARY_TEXT_COLOR, 2)

    def _draw_track_summary(self) -> None:
        self._draw_card(TRACK_CARD_BOUNDS, "Pista e incidentes")
        self._text("CIRCUITO", 720, 514, 10, ACCENT_COLOR, anchor_x="center")
        # Centro horizontal da caixa da pista (x de 450 a 990).
        # Sem o titulo "Resumo da pista", o nome ocupa o topo da caixa. O nome
        # encolhe ate caber em 500 unidades de design (a caixa tem 540).
        self._text(
            self.track_name, 720, 484, 18, anchor_x="center", fit_width=500
        )
        laps_text = f"{self.schedule.total_laps} voltas"
        if self._preview is not None:
            length = f"{self._preview.lap_length_m / 1000:.3f}".replace(".", ",")
            laps_text += f"   ·   {length} km"
        self._text(laps_text, 720, 458, 10, SECONDARY_TEXT_COLOR, anchor_x="center")
        self._panel(TRACK_MAP_BOUNDS, PREVIEW_BACKGROUND_COLOR)
        draw_preview_background(*TRACK_MAP_BOUNDS, 8)
        if self._preview is None:
            message = self._track_error or "Carregando geometria..."
            self._text(
                message,
                720,
                320,
                10,
                ERROR_COLOR if self._track_error else SECONDARY_TEXT_COLOR,
                anchor_x="center",
            )
            return
        self._preview.draw()

    def _draw_incidents(self) -> None:
        """Abas com a chance de cada incidente e a resposta a um acidente."""

        for key, bounds in SLIDER_TAB_BOUNDS.items():
            selected = key == self._slider_tab
            self._panel(
                bounds,
                (65, 38, 46) if selected else (26, 36, 48),
                ACCENT_COLOR if selected else PANEL_BORDER_COLOR,
                radius=BUTTON_RADIUS,
            )
            self._icon_label(
                bounds, SLIDER_TAB_LABELS[key], SLIDER_TAB_ICONS[key]
            )
        if self._slider_tab == "incidents":
            for key, bounds in INCIDENT_SLIDER_BOUNDS.items():
                value = getattr(self.incidents, key)
                shown = "desligado" if value == 0 else f"{value:g}×".replace(".", ",")
                fraction = INCIDENT_STEPS.index(value) / (len(INCIDENT_STEPS) - 1)
                self._draw_slider(bounds, INCIDENT_LABELS[key], fraction, shown)
            return
        chances = self._tab_chances()
        labels = MECHANICAL_RESPONSE_LABELS
        for key, bounds in self._slider_bounds().items():
            value = getattr(chances, key)
            self._draw_slider(bounds, labels[key], value / 100, f"{value}%")

    def _draw_slider(
        self,
        bounds: tuple[int, int, int, int],
        label: str,
        fraction: float,
        shown: str,
    ) -> None:
        left, bottom, width, height = bounds
        middle = bottom + height / 2
        self._text(label, 474, middle, 11, SECONDARY_TEXT_COLOR, anchor_y="center")
        knob = left + fraction * width
        draw_rounded_rectangle(left, middle - 3, width, 6, 3, PANEL_BORDER_COLOR)
        if knob - left >= 6:
            draw_rounded_rectangle(left, middle - 3, knob - left, 6, 3, ACCENT_COLOR)
        # Sem ``num_segments`` o Arcade usa poucos lados e o botao vira octogono.
        arcade.draw_circle_filled(
            knob, middle, 9, PRIMARY_TEXT_COLOR, num_segments=48
        )
        self._text(shown, 966, middle, 11, anchor_x="right", anchor_y="center")

    def _slider_bounds(self) -> dict[str, tuple[int, int, int, int]]:
        if self._slider_tab == "incidents":
            return INCIDENT_SLIDER_BOUNDS
        if self._slider_tab == "mechanical":
            return MECHANICAL_SLIDER_BOUNDS
        return CRASH_SLIDER_BOUNDS

    def _tab_chances(self) -> CrashResponseChances | MechanicalResponseChances:
        if self._slider_tab == "mechanical":
            return self.mechanical_response
        return self.crash_response

    def _set_incident(self, key: str, x: float) -> None:
        """Leve o slider ``key`` da aba atual a posicao discreta junto de ``x``."""

        left, _, width, _ = self._slider_bounds()[key]
        fraction = min(1.0, max(0.0, (x - left) / width))
        if self._slider_tab != "incidents":
            value = round(fraction * 100 / CRASH_STEP) * CRASH_STEP
            chances = self._drag_base.with_value(key, value)
            if self._slider_tab == "mechanical":
                self.mechanical_response = chances
            else:
                self.crash_response = chances
            return
        value = INCIDENT_STEPS[round(fraction * (len(INCIDENT_STEPS) - 1))]
        self.incidents = replace(self.incidents, **{key: value})

    def _draw_weather_editor(self) -> None:
        """Clima por volta no painel de baixo, na mesma tela da sessao.

        Paleta, intervalo, aplicar e a linha do tempo ocupam o lugar do resumo
        antigo; a linha do tempo mostra os intervalos ja definidos.
        """

        self._divider(1034, 422, 582)
        self._text("CLIMA POR VOLTA", 1030, 392, 10, ACCENT_COLOR)
        self._text(
            "Escolha uma condição e arraste sobre a barra para pintar as voltas.",
            1030,
            364,
            10,
            SECONDARY_TEXT_COLOR,
        )
        for weather, bounds in WEATHER_PALETTE_BOUNDS.items():
            left, bottom, width, height = bounds
            selected = weather == self.selected_weather
            self._panel(
                bounds,
                (65, 38, 46) if selected else (26, 36, 48),
                ACCENT_COLOR if selected else PANEL_BORDER_COLOR,
                radius=BUTTON_RADIUS,
            )
            arcade.draw_texture_rect(
                self._weather_icons[weather],
                arcade.LBWH(left + 13, bottom + 7, 25, 25),
            )
            self._text(
                weather, left + 47, bottom + height / 2, 11,
                anchor_y="center", fit_width=width - 55,
            )
        for label, bounds, value, field in (
            ("Volta inicial", WEATHER_START_BOUNDS, self._weather_start_text, "start"),
            ("Volta final", WEATHER_END_BOUNDS, self._weather_end_text, "end"),
        ):
            left, bottom, width, height = bounds
            self._text(
                label,
                left + width / 2,
                bottom + height + 6,
                11,
                SECONDARY_TEXT_COLOR,
                anchor_x="center",
            )
            self._panel(
                bounds,
                (26, 36, 48),
                ACCENT_COLOR if self._weather_focused_field == field else PANEL_BORDER_COLOR,
            )
            self._text(
                value,
                left + width / 2,
                bottom + height / 2,
                12,
                anchor_x="center",
                anchor_y="center",
            )
        self._text(self._status, 1030, 220, 9, SECONDARY_TEXT_COLOR, width=580)
        # Resumo por condicao, abaixo da barra de pintura e a esquerda dos botoes
        # Cancelar/Salvar (que comecam em x=1320). As linhas descem de 16 em 16,
        # para a ultima ficar acima da linha de botoes (que sobe para y=56).
        for index, line in enumerate(weather_breakdown(self.schedule)):
            self._text(line, 1030, 136 - 16 * index, 10, SECONDARY_TEXT_COLOR, width=280)
        left, bottom, width, height = WEATHER_TIMELINE_BOUNDS
        self._text("1", left, bottom - 20, 10, SECONDARY_TEXT_COLOR)
        self._text(
            str(self.schedule.total_laps),
            left + width,
            bottom - 20,
            10,
            SECONDARY_TEXT_COLOR,
            anchor_x="right",
        )
        # Trilho sem borda externa: o fundo tem a mesma geometria dos blocos
        # coloridos (mesma folga e mesma tampa), entao nao ha duas caixas para
        # alinhar. Os blocos cobrem o trilho inteiro, pois cada volta tem clima.
        inset = 3
        draw_rounded_rectangle(
            left + inset,
            bottom + inset,
            width - 2 * inset,
            height - 2 * inset,
            (height - 2 * inset) / 2,
            (26, 36, 48),
        )
        for weather_range in self.schedule.ranges():
            segment_left = (
                left
                + 3
                + (weather_range.start_lap - 1) / self.schedule.total_laps * (width - 6)
            )
            segment_width = (
                (weather_range.end_lap - weather_range.start_lap + 1)
                / self.schedule.total_laps
                * (width - 6)
            )
            self._draw_timeline_block(
                segment_left,
                segment_width,
                WEATHER_TIMELINE_COLORS[weather_range.weather],
                WEATHER_TIMELINE_BOUNDS,
            )
        if self._weather_drag_start is not None and self._weather_drag_end is not None:
            first, last = sorted((self._weather_drag_start, self._weather_drag_end))
            preview_left = (
                left + 3 + (first - 1) / self.schedule.total_laps * (width - 6)
            )
            preview_width = (last - first + 1) / self.schedule.total_laps * (width - 6)
            self._draw_timeline_block(
                preview_left,
                preview_width,
                (*WEATHER_TIMELINE_COLORS[self.selected_weather], 190),
                WEATHER_TIMELINE_BOUNDS,
            )

    @staticmethod
    def _draw_timeline_block(
        x0: float,
        span: float,
        color: tuple[int, ...],
        bounds: tuple[int, int, int, int],
    ) -> None:
        """Desenha um bloco da linha do tempo sem passar dos cantos arredondados.

        O trilho tem cantos arredondados. Um retangulo de cantos retos, nas
        pontas, sairia dessa curva. Por isso, nas pontas do trilho, o bloco
        termina em uma tampa semicircular de raio igual a metade da altura
        interna. O corpo retangular cobre o resto.
        """

        left, bottom, width, height = bounds
        inset = 3  # folga entre o contorno e o bloco, a mesma usada pelo layout
        inner_left = left + inset
        inner_right = left + width - inset
        inner_bottom = bottom + inset
        inner_h = height - 2 * inset
        radius = inner_h / 2
        at_start = x0 <= inner_left + 0.5
        at_end = x0 + span >= inner_right - 0.5
        body_left = x0 + (radius if at_start else 0)
        body_right = x0 + span - (radius if at_end else 0)
        if body_right > body_left:
            arcade.draw_lbwh_rectangle_filled(
                body_left, inner_bottom, body_right - body_left, inner_h, color
            )
        if at_start:
            arcade.draw_circle_filled(inner_left + radius, inner_bottom + radius, radius, color, num_segments=48)
        if at_end:
            arcade.draw_circle_filled(
                inner_right - radius, inner_bottom + radius, radius, color,
                num_segments=48,
            )

    def _draw_weather_actions(self) -> None:
        """Cancelar e Salvar corrida, no canto inferior da caixa de clima."""

        self._button(RESET_BOUNDS, "Redefinir", icon="repeat")
        self._button(CANCEL_BOUNDS, "Cancelar")
        self._button(SAVE_BOUNDS, "Salvar", primary=True, icon="check")

    def on_mouse_release(self, x: int, y: int, button: int, modifiers: int) -> None:
        if button != arcade.MOUSE_BUTTON_LEFT:
            return
        x, y = self._logical_pointer(x, y)
        if self._incident_drag is not None:
            self._set_incident(self._incident_drag, x)
            self._incident_drag = None
            return
        # O arrasto pendente vem antes das setas: soltar o botao sobre uma seta
        # nao pode descartar a pintura do clima antes de salvar a etapa.
        if self._weather_drag_start is not None:
            self._weather_drag_end = self._weather_lap_at(x)
            first, last = sorted((self._weather_drag_start, self._weather_drag_end))
            self.schedule = self.schedule.apply(first, last, self.selected_weather)
            self._weather_start_text = str(first)
            self._weather_end_text = str(last)
            self._weather_drag_start = self._weather_drag_end = None
            self._status = f"{self.selected_weather} aplicado às voltas {first}–{last}."
            return
        if self._contains(self._stage_arrows.get("previous", (0, 0, 0, 0)), x, y):
            self._go_to_stage(self._neighbor_stage(-1))
            return
        if self._contains(self._stage_arrows.get("next", (0, 0, 0, 0)), x, y):
            self._go_to_stage(self._neighbor_stage(1))
            return
        if self._contains(SAVE_BOUNDS, x, y):
            self.save_and_return()
            return
        if self._contains(RESET_BOUNDS, x, y):
            self.reset_tournament_defaults()
            return
        if self._contains(CANCEL_BOUNDS, x, y):
            self.cancel()
            return
        self._handle_weather_click(x, y)
        for field, buttons in SESSION_STEPPER_BOUNDS.items():
            for delta, bounds in zip((-1, 1), buttons, strict=True):
                if not self._contains(bounds, x, y):
                    continue
                if field == "first_lap":
                    first_lap = min(
                        self.session.last_lap,
                        max(1, self.session.first_lap + delta),
                    )
                    last_lap = self.session.last_lap
                else:
                    first_lap = self.session.first_lap
                    # A ultima volta e o tamanho da corrida: ao muda-la, o clima
                    # por volta acompanha, e ao salvar a etapa a quantidade de
                    # voltas enviada ao motor e esta.
                    last_lap = min(
                        MAX_LAPS, max(first_lap, self.session.last_lap + delta)
                    )
                    self._resize_race(last_lap)
                self.session = SessionConfiguration(
                    first_lap, last_lap, self.session.start_mode
                )
                return

    def on_mouse_press(self, x: int, y: int, button: int, modifiers: int) -> None:
        """Start an inclusive weather interval without leaving this view."""

        x, y = self._logical_pointer(x, y)
        if button == arcade.MOUSE_BUTTON_LEFT:
            self._handle_session_press(x, y)
            for tab, bounds in SLIDER_TAB_BOUNDS.items():
                if self._contains(bounds, x, y):
                    self._slider_tab = tab
            self._drag_base = self._tab_chances()
            for key, (left, bottom, width, height) in self._slider_bounds().items():
                # Folga lateral para o botao das pontas ser agarravel.
                if self._contains((left - 10, bottom, width + 20, height), x, y):
                    self._incident_drag = key
                    self._set_incident(key, x)
        if button == arcade.MOUSE_BUTTON_LEFT and self._contains(
            WEATHER_TIMELINE_BOUNDS, x, y
        ):
            self._weather_drag_start = self._weather_lap_at(x)
            self._weather_drag_end = self._weather_drag_start

    def on_mouse_drag(
        self, x: int, y: int, dx: int, dy: int, buttons: int, modifiers: int
    ) -> None:
        """Preview the range while dragging over the timeline."""

        x, _ = self._logical_pointer(x, y)
        if self._weather_drag_start is not None:
            self._weather_drag_end = self._weather_lap_at(x)
        if self._incident_drag is not None:
            self._set_incident(self._incident_drag, x)

    def _weather_lap_at(self, x: float) -> int:
        """Convert a clamped timeline position to a one-based lap number."""

        left, _, width, _ = WEATHER_TIMELINE_BOUNDS
        fraction = min(1, max(0, (x - left) / width))
        return min(
            self.schedule.total_laps, int(fraction * self.schedule.total_laps) + 1
        )

    def _handle_weather_click(self, x: int, y: int) -> None:
        for weather, bounds in WEATHER_PALETTE_BOUNDS.items():
            if self._contains(bounds, x, y):
                self.selected_weather = weather
                self._weather_focused_field = None
                self._status = f"{weather} selecionado; arraste sobre a timeline."
                return
        for field, bounds in (
            ("start", WEATHER_START_BOUNDS),
            ("end", WEATHER_END_BOUNDS),
        ):
            if self._contains(bounds, x, y):
                self._weather_focused_field = field
                self._weather_replace_on_type = True
                return
        self._weather_focused_field = None

    def apply_weather_range(self) -> None:
        """Apply the selected condition to the inclusive numeric interval."""

        try:
            self.schedule = self.schedule.apply_text(
                start_lap=self._weather_start_text,
                end_lap=self._weather_end_text,
                weather=self.selected_weather,
            )
        except ConfigurationFormError as error:
            self._status = str(error)
            return
        self._status = "Intervalo climático atualizado."

    def _handle_session_press(self, x: int, y: int) -> None:
        """Foca um campo de voltas da sessao ou aplica o que estava digitado.

        Os botoes − e + ficam dentro do campo, mas nao o focam: o clique neles
        segue para o passo de soltar, como antes.
        """

        for key in ("first_lap", "last_lap"):
            bounds = SESSION_FIELD_BOUNDS[key]
            on_stepper = any(
                self._contains(button, x, y) for button in SESSION_STEPPER_BOUNDS[key]
            )
            if self._contains(bounds, x, y) and not on_stepper:
                if self._session_focused_field == key:
                    return
                self._commit_session_text()
                self._session_focused_field = key
                self._session_text[key] = str(getattr(self.session, key))
                self._session_replace_on_type = True
                return
        self._commit_session_text()

    def _commit_session_text(self) -> None:
        """Valide o texto digitado e aplique-o; texto invalido e descartado."""

        field = self._session_focused_field
        if field is None:
            return
        self._session_focused_field = None
        self._session_replace_on_type = False
        text = self._session_text[field].strip()
        if not text.isdigit():
            self._status = "Digite um número inteiro de voltas."
            return
        value = int(text)
        first, last = self.session.first_lap, self.session.last_lap
        if field == "first_lap":
            first = value
        else:
            last = value
        if not 1 <= first <= last <= MAX_LAPS:
            self._status = (
                f"Volta inicial deve ser no mínimo 1 e não passar da volta final, "
                f"que vai de 1 a {MAX_LAPS}."
            )
            return
        self._resize_race(last)
        self.session = SessionConfiguration(first, last, self.session.start_mode)
        self._status = "Voltas da etapa atualizadas."

    def on_text(self, text: str) -> None:
        """Edit the focused lap field, keeping invalid text visible for validation."""

        if self._session_focused_field is not None:
            if text.isdigit():
                field = self._session_focused_field
                current = (
                    "" if self._session_replace_on_type else self._session_text[field]
                )
                self._session_text[field] = (current + text)[:3]
                self._session_replace_on_type = False
            return
        if self._weather_focused_field is None:
            return
        if text.isdigit():
            attribute = f"_weather_{self._weather_focused_field}_text"
            current = "" if self._weather_replace_on_type else getattr(self, attribute)
            setattr(self, attribute, current + text)
            self._weather_replace_on_type = False
            self.apply_weather_range()

    def on_key_press(self, symbol: int, modifiers: int) -> None:
        if self._session_focused_field is not None:
            field = self._session_focused_field
            if symbol == arcade.key.BACKSPACE:
                current = (
                    "" if self._session_replace_on_type else self._session_text[field]
                )
                self._session_text[field] = current[:-1]
                self._session_replace_on_type = False
            elif symbol in (arcade.key.ENTER, arcade.key.TAB):
                self._commit_session_text()
            elif symbol == arcade.key.ESCAPE:
                self._session_focused_field = None
                self._session_replace_on_type = False
            return
        if self._weather_focused_field is None:
            return
        attribute = f"_weather_{self._weather_focused_field}_text"
        if symbol == arcade.key.BACKSPACE:
            current = "" if self._weather_replace_on_type else getattr(self, attribute)
            setattr(self, attribute, current[:-1])
            self._weather_replace_on_type = False
            self.apply_weather_range()
        elif symbol in (arcade.key.ENTER, arcade.key.TAB):
            self._weather_focused_field = None
            self.apply_weather_range()

    def _resize_race(self, laps: int) -> None:
        """Mantem o numero de voltas da corrida e o clima por volta sincronizados."""

        if laps != self.schedule.total_laps:
            self.schedule = self.schedule.resize(laps, self._default_lap_weather())
            self._weather_end_text = str(laps)

    def _default_lap_weather(self) -> str:
        """Clima das voltas acrescentadas a esta etapa.

        Com sorteio, a etapa já tem um clima sorteado: as voltas novas seguem o das
        voltas existentes. Caso contrário, valem o clima padrão atribuído pela tela
        inicial. ``stage_index`` começa em 1, e ``_default_weather_for`` recebe a
        posição 0-based da sequência.
        """

        if self.parent._default_weather() == WEATHER_MODE_RANDOM:
            return self.schedule.by_lap[-1]
        return self.parent._default_weather_for(self.circuit_id, self.stage_index - 1)

    def accept_weather_schedule(self, schedule: WeatherSchedule) -> None:
        """Accept a replacement schedule while keeping lap fields in sync."""

        self.schedule = schedule
        self._weather_start_text = "1"
        self._weather_end_text = str(schedule.total_laps)
        self.session = SessionConfiguration(
            min(self.session.first_lap, schedule.total_laps),
            min(self.session.last_lap, schedule.total_laps),
            self.session.start_mode,
        )

    def save_and_return(self) -> None:
        self._commit_session_text()
        self.parent.accept_weather_schedule(self.schedule)
        self.parent.accept_session_configuration(self.circuit_id, self.session)
        self.parent.accept_incident_chances(self.circuit_id, self.incidents)
        self.parent.accept_crash_response(self.circuit_id, self.crash_response)
        self.parent.accept_mechanical_response(
            self.circuit_id, self.mechanical_response
        )
        self.window.show_view(self.parent)

    def reset_tournament_defaults(self) -> None:
        """Restaura clima e voltas padrão de todas as pistas do torneio.

        Edições não salvas desta etapa também são descartadas: a tela é reaberta
        a partir do estado restaurado no torneio.
        """

        self.parent.restore_tournament_defaults()
        self.parent.open_tournament_stage(self.stage_index)

    def cancel(self) -> None:
        """Leave the stage without copying unsaved settings to the tournament."""

        self.window.show_view(self.parent)

    def _save_stage(self) -> None:
        """Copia as configuracoes desta etapa para o torneio."""

        self._commit_session_text()
        self.parent.accept_weather_schedule(self.schedule)
        self.parent.accept_session_configuration(self.circuit_id, self.session)
        self.parent.accept_incident_chances(self.circuit_id, self.incidents)
        self.parent.accept_crash_response(self.circuit_id, self.crash_response)
        self.parent.accept_mechanical_response(
            self.circuit_id, self.mechanical_response
        )

    def _neighbor_stage(self, step: int) -> int:
        """Etapa anterior (step -1) ou seguinte (step +1) no ciclo de 1 ate o total."""

        total = len(self.parent.selected_track_ids)
        return (self.stage_index - 1 + step) % total + 1

    def _go_to_stage(self, stage_index: int) -> None:
        """Salva esta etapa e abre outra do torneio (setas de navegacao)."""

        self._save_stage()
        self.parent.open_tournament_stage(stage_index)

    @staticmethod
    def _contains(bounds: tuple[int, int, int, int], x: int, y: int) -> bool:
        left, bottom, width, height = bounds
        return left <= x <= left + width and bottom <= y <= bottom + height

    # Formas usam a camera de design. Textos sao rasterizados pela camera padrao
    # da janela (escalar glifos pela camera de design os deixaria borrados). Por
    # isso a posicao e o tamanho dos textos ficam em unidades de design, e
    # _draw_label os converte na hora de desenhar. Mesmo padrao de grid_view.py.

    def _text(
        self,
        value: str,
        x: float,
        y: float,
        size: float,
        color: tuple[int, ...] = PRIMARY_TEXT_COLOR,
        *,
        width: float | None = None,
        fit_width: float | None = None,
        **style: object,
    ) -> arcade.Text:
        """Cria e desenha um rotulo em (x, y) de design; devolve o objeto.

        ``size`` e o tamanho de design. ``width`` e a largura de quebra de linha em
        unidades de design; sem ela o texto nao quebra. ``fit_width`` reduz a fonte
        ate o texto caber nessa largura de design.
        """

        key = (value, x, y, size, tuple(color), width, fit_width)
        key += (self._canvas_fit(), tuple(sorted(style.items())))
        cached = self._text_cache.get(key)
        if cached is not None:
            # Reaproveita o layout dos glifos, caro de refazer a cada quadro.
            label, fitted = cached
            self._label_sizes[label] = fitted
            if width is not None:
                self._label_widths[label] = width
            self._draw_label(label, x, y)
            return label
        if len(self._text_cache) > 600:
            self._text_cache.clear()
        if width is not None:
            # pyglet exige largura nao nula para texto multilinha, mesmo na criacao.
            # Usa-se a largura de design; _apply_label_size a converte em cada quadro.
            style["width"] = int(width)
        label = arcade.Text(value, 0, 0, color, size, **style)
        self._label_sizes[label] = size
        if width is not None:
            self._label_widths[label] = width
        if fit_width is not None:
            self._fit_label(label, fit_width, size)
        self._text_cache[key] = (label, self._label_sizes[label])
        self._draw_label(label, x, y)
        return label

    def _apply_label_size(self, text: arcade.Text, size: float | None = None) -> None:
        """Aplica ao texto o tamanho de design na escala atual da janela.

        ``size`` redefine o tamanho de design (ajustes de fonte). Sem ele, vale o
        registrado. A largura de quebra, guardada em design, tambem e convertida,
        pois pyglet a mede em pixels. Fonte e largura so sao trocadas quando mudam,
        porque cada troca refaz o layout.
        """

        fit = self._canvas_fit()
        if size is not None:
            self._label_sizes[text] = size
        design = self._label_sizes.setdefault(text, text.font_size)
        target = design * fit.scale
        if abs(text.font_size - target) > 1e-6:
            text.font_size = target
        wrap = self._label_widths.get(text)
        if wrap is not None:
            target_width = int(wrap * fit.scale)
            if text.width is None or abs(text.width - target_width) > 1e-6:
                text.width = target_width

    def _label_width(self, text: arcade.Text) -> float:
        """Largura do texto em unidades de design, medida na escala da janela."""

        self._apply_label_size(text)
        return text.content_width / self._canvas_fit().scale

    def _label_height(self, text: arcade.Text) -> float:
        """Altura do texto em unidades de design, medida na escala da janela."""

        self._apply_label_size(text)
        return text.content_height / self._canvas_fit().scale

    def _fit_label(self, text: arcade.Text, max_width: float, base_size: float) -> None:
        """Reduz a fonte de ``text`` para caber em ``max_width`` (design).

        A medida e feita com a fonte em tamanho de design, entao o resultado ja esta
        em unidades de design. O tamanho final vira o tamanho registrado do texto.
        """

        fit_button_text(text, max_width, base_size)
        self._apply_label_size(text, text.font_size)

    def _draw_label(self, text: arcade.Text, x: float, y: float) -> None:
        """Desenha ``text`` em (x, y) de design, rasterizado na escala da janela.

        Um texto desenhado pela camera escalada sairia borrado, entao a posicao
        e o tamanho viram unidades da janela e o desenho usa a camera padrao. As
        ancoragens do texto (anchor_x/anchor_y) continuam valendo.
        """

        self._apply_label_size(text)
        text.x, text.y = self._canvas_fit().to_window(x - CANVAS_ORIGIN_X, y - CANVAS_ORIGIN_Y)
        # Ativar uma camera zera a tesoura (scissor) do Arcade. O recorte de quem
        # chama e salvo antes e reaplicado dentro da camera; depois do bloco, a
        # tesoura volta ao valor original, para o proximo texto recortado nao
        # perder o seu recorte.
        clip = self.window.ctx.scissor
        with self.window.default_camera.activate():
            self.window.ctx.scissor = clip
            text.draw()
        self.window.ctx.scissor = clip

    @staticmethod
    def _panel(
        bounds: tuple[int, int, int, int],
        fill: tuple[int, ...] = (21, 31, 42),
        border: tuple[int, ...] = PANEL_BORDER_COLOR,
        radius: float = FIELD_RADIUS,
    ) -> None:
        draw_shadow(*bounds, radius)
        draw_rounded_panel(*bounds, radius, fill, border)

    def _button(
        self,
        bounds: tuple[int, int, int, int],
        label: str,
        *,
        primary: bool = False,
        icon: str | None = None,
    ) -> None:
        self._panel(
            bounds,
            (203, 27, 43) if primary else (26, 36, 48),
            (236, 50, 65) if primary else PANEL_BORDER_COLOR,
            radius=BUTTON_RADIUS,
        )
        self._icon_label(bounds, label, icon)

    def _icon_label(
        self, bounds: tuple[int, int, int, int], label: str, icon: str | None
    ) -> None:
        """Icone e rotulo centralizados em conjunto, como na tela inicial."""

        left, bottom, width, height = bounds
        center_x = left + width / 2 + (0 if icon is None else 12)
        middle = bottom + height / 2
        drawn = self._text(
            label, center_x, middle, 11, anchor_x="center", anchor_y="center"
        )
        if icon is not None:
            icon_x = center_x - self._label_width(drawn) / 2 - 15
            draw_icon(icon, icon_x, middle, PRIMARY_TEXT_COLOR)
