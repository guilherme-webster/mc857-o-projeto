"""Grade com o mapa de todas as pistas do catalogo.

Aberta pela tela inicial; um clique num cartao destaca a pista la e volta. Os
mapas vem do ``TrackThumbnails``, que a tela inicial preenche com antecedencia.
"""

from __future__ import annotations

import arcade

from frontend.arcade.canvas_fit import CanvasFit, make_canvas_camera
from frontend.arcade.drawing import draw_rounded_rectangle
from frontend.arcade.menu_decor import (
    draw_backdrop,
    draw_preview_background,
    draw_shadow,
    draw_sharp_image,
    draw_slash,
    fill_convex,
    rounded_points,
)
from frontend.arcade.parameters_view import LOGO_PATH
from frontend.arcade.theme import (
    ACCENT_COLOR,
    MENU_BACKGROUND_COLOR,
    PANEL_BORDER_COLOR,
    PREVIEW_BACKGROUND_COLOR,
    PRIMARY_TEXT_COLOR,
    SECONDARY_TEXT_COLOR,
)
from frontend.arcade.track_thumbnails import TrackThumbnails

_DESIGN = (1280, 720)
BACK_BOUNDS = (1136, 598, 120, 36)
_HEADER_BOTTOM = 650


class TrackGridView(arcade.View):
    """Cartoes de todas as pistas; ``return_view`` e a ``ParametersView``.

    Um mapa que ainda nao ficou pronto entra no cartao assim que chega, sem
    mensagem de carregamento.
    """

    def __init__(
        self, return_view, thumbnails: TrackThumbnails, selected_index: int
    ) -> None:
        super().__init__()
        self._return_view = return_view
        self._thumbnails = thumbnails
        self._tracks = thumbnails.tracks
        self.card_bounds = thumbnails.card_bounds
        self._selected = selected_index
        self._pressed = False
        self._texts: dict[tuple, arcade.Text] = {}
        # Rotulos do quadro atual, desenhados fora da camera escalada.
        self._pending: list[arcade.Text] = []
        thumbnails.retry()

    def on_update(self, delta_time: float) -> None:
        self._thumbnails.step()

    def _fit(self) -> CanvasFit:
        return CanvasFit.fit(_DESIGN, self.window.get_size())

    def _text(
        self, text, x, y, size, color, *, fit_width: float | None = None, **kwargs
    ) -> None:
        """Agende um texto em coordenadas de design, rasterizado na janela.

        Desenhado dentro da camera, o glifo seria ampliado como imagem e
        ficaria borrado. ``fit_width`` corta o texto com "…" para caber.
        """

        fit = self._fit()
        key = (text, x, y, size, color, fit.scale)
        label = self._texts.get(key)
        if label is None:
            label = arcade.Text(
                text, *fit.to_window(x, y), color, size * fit.scale, **kwargs
            )
            if fit_width is not None:
                limit = fit_width * fit.scale
                while label.content_width > limit and len(label.text) > 4:
                    label.text = label.text[:-2].rstrip("…") + "…"
            self._texts[key] = label
        self._pending.append(label)

    def on_draw(self) -> None:
        self.clear(color=MENU_BACKGROUND_COLOR)
        self._pending.clear()
        with make_canvas_camera(self._fit(), self.window).activate():
            self._draw_header()
            draw_rounded_rectangle(*BACK_BOUNDS, 8, (45, 52, 66))
            self._text(
                "‹  Voltar",
                1196,
                616,
                12,
                PRIMARY_TEXT_COLOR,
                anchor_x="center",
                anchor_y="center",
            )
            draw_slash(26, 616)
            self._text(
                "Todas as pistas", 50, 616, 24, PRIMARY_TEXT_COLOR, anchor_y="center"
            )
            # Legenda do marcador desenhado pelo proprio mapa (``TrackMap``).
            if any(m and m.assumed_width for m in self._thumbnails.maps.values()):
                arcade.draw_circle_filled(836, 616, 6, (245, 197, 66), num_segments=32)
                self._text(
                    "!",
                    836,
                    616,
                    8,
                    (26, 28, 32),
                    bold=True,
                    anchor_x="center",
                    anchor_y="center",
                )
                self._text(
                    "Largura assumida, fora de database",
                    850,
                    616,
                    11,
                    SECONDARY_TEXT_COLOR,
                    anchor_y="center",
                )
            for index, (track, bounds) in enumerate(
                zip(self._tracks, self.card_bounds)
            ):
                self._draw_card(index, track["name"], bounds)
        with self.window.default_camera.activate():
            for label in self._pending:
                label.draw()

    def _draw_header(self) -> None:
        """Mesma faixa da tela inicial: ondas, quadriculado e logo."""

        arcade.draw_lbwh_rectangle_filled(
            0, _HEADER_BOTTOM, _DESIGN[0], _DESIGN[1] - _HEADER_BOTTOM, (7, 8, 12)
        )
        draw_backdrop(_HEADER_BOTTOM)
        arcade.draw_line(
            0, _HEADER_BOTTOM, _DESIGN[0], _HEADER_BOTTOM, (*ACCENT_COLOR, 150), 1
        )
        draw_sharp_image(LOGO_PATH, 34, 671, 60, 28)
        arcade.draw_line(116, 668, 116, 702, (*ACCENT_COLOR, 190), 1.5)
        self._text("SIMULADOR DE CORRIDA", 134, 679, 11, SECONDARY_TEXT_COLOR)

    def _draw_card(self, index: int, name: str, bounds) -> None:
        left, bottom, width, height = bounds
        border = ACCENT_COLOR if index == self._selected else PANEL_BORDER_COLOR
        draw_shadow(left, bottom, width, height, 8)
        fill_convex(rounded_points(left, bottom, width, height, 8), border)
        fill_convex(
            rounded_points(left + 2, bottom + 2, width - 4, height - 4, 7),
            PREVIEW_BACKGROUND_COLOR,
        )
        draw_preview_background(left + 1, bottom + 1, width - 2, height - 2, 8)
        track_map = self._thumbnails.maps.get(index)
        if track_map is not None:
            track_map.draw()
        elif index in self._thumbnails.maps:
            self._text(
                "Sem geometria",
                left + width / 2,
                bottom + height / 2,
                9,
                SECONDARY_TEXT_COLOR,
                anchor_x="center",
                anchor_y="center",
            )
        self._text(
            name,
            left + width / 2,
            bottom + 12,
            9,
            PRIMARY_TEXT_COLOR,
            fit_width=width - 10,
            anchor_x="center",
            anchor_y="center",
        )

    def _close(self) -> None:
        self.window.show_view(self._return_view)

    def on_mouse_press(self, x: int, y: int, button: int, modifiers: int) -> None:
        self._pressed = button == arcade.MOUSE_BUTTON_LEFT

    def on_mouse_release(self, x: int, y: int, button: int, modifiers: int) -> None:
        """Age ao soltar o botao, nunca ao apertar.

        A tela inicial reage ao soltar: se a grade fechasse no aperto, o soltar
        cairia nela e acionaria o botao sob o cursor (ex.: confirmar torneio).
        """

        if button != arcade.MOUSE_BUTTON_LEFT or not self._pressed:
            return
        self._pressed = False
        x, y = self._fit().to_logical(x, y)
        for index, (left, bottom, width, height) in enumerate(
            (BACK_BOUNDS, *self.card_bounds), start=-1
        ):
            if left <= x <= left + width and bottom <= y <= bottom + height:
                self._close()
                if index >= 0:
                    self._return_view.select_track(index)
                return

    def on_key_press(self, symbol: int, modifiers: int) -> None:
        if symbol == arcade.key.ESCAPE:
            self._close()
