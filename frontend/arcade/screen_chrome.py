"""Identidade visual da tela inicial, reaproveitada pelas demais telas de menu.

Todas as telas usam o mesmo quadro 16:9 (1280x720) com o cabecalho da tela
inicial em ``y`` 650..720. O conteudo das telas, desenhado em 1280x720, e
reduzido por ``content_fit`` para caber abaixo dele sem mudar coordenadas. A
tela da corrida nao usa isto.
"""

from __future__ import annotations

from pathlib import Path

import arcade

from frontend.arcade.canvas_fit import CanvasFit, make_canvas_camera
from frontend.arcade.menu_decor import (
    draw_backdrop,
    draw_shadow,
    draw_sharp_image,
    draw_slash,
    fill_convex,
    rounded_points,
)
from frontend.arcade.theme import ACCENT_COLOR, SECONDARY_TEXT_COLOR

HEADER_BOTTOM = 650
LOGO_PATH = Path(__file__).with_name("assets") / "f1-logo.png"
_DESIGN = (1280, 720)
_BAND_COLOR = (12, 17, 24)

_brand: dict[tuple, arcade.Text] = {}


def content_fit(window_size: tuple[float, float]) -> CanvasFit:
    """Quadro 1280x720 do conteudo, reduzido e centrado abaixo do cabecalho."""

    screen = CanvasFit.fit(_DESIGN, window_size)
    shrink = HEADER_BOTTOM / _DESIGN[1]
    return CanvasFit(
        *_DESIGN,
        screen.scale * shrink,
        screen.offset_x + _DESIGN[0] * (1 - shrink) / 2 * screen.scale,
        screen.offset_y,
    )


def draw_header(
    window: arcade.Window, title_x: float | None = None, title_y: float = 670
) -> None:
    """Ondas e cabecalho identicos aos da tela inicial.

    Chamado dentro da camera do conteudo. ``title_x``/``title_y``, em
    coordenadas do conteudo, posicionam a barra vermelha antes do titulo.
    """

    screen = CanvasFit.fit(_DESIGN, window.get_size())
    with make_canvas_camera(screen, window).activate():
        arcade.draw_lbwh_rectangle_filled(
            0, HEADER_BOTTOM, _DESIGN[0], _DESIGN[1] - HEADER_BOTTOM, _BAND_COLOR
        )
        draw_backdrop(HEADER_BOTTOM)
        arcade.draw_line(
            0, HEADER_BOTTOM, _DESIGN[0], HEADER_BOTTOM, (*ACCENT_COLOR, 150), 1
        )
        draw_sharp_image(LOGO_PATH, 34, 671, 60, 28)
        arcade.draw_line(116, 668, 116, 702, (*ACCENT_COLOR, 190), 1.5)
    key = (id(window), screen.scale, screen.offset_x, screen.offset_y)
    label = _brand.get(key)
    if label is None:
        _brand.clear()
        label = _brand[key] = arcade.Text(
            "SIMULADOR DE CORRIDA",
            *screen.to_window(134, 679),
            SECONDARY_TEXT_COLOR,
            11 * screen.scale,
        )
    with window.default_camera.activate():
        label.draw()
    if title_x is not None:
        draw_slash(title_x, title_y)


def _radius(width: float, height: float) -> float:
    return min(8.0, width / 3, height / 3)


def draw_card(
    left: float,
    bottom: float,
    width: float,
    height: float,
    color: tuple[int, ...],
) -> None:
    """Retangulo no estilo da tela inicial: cantos redondos e sombra.

    Trilhos finos e veus translucidos continuam retangulos simples.
    """

    translucent = len(color) == 4 and color[3] < 255
    if translucent or min(width, height) < 12:
        arcade.draw_lbwh_rectangle_filled(left, bottom, width, height, color)
        return
    radius = _radius(width, height)
    draw_shadow(left, bottom, width, height, radius)
    fill_convex(
        rounded_points(left, bottom, width, height, radius), color
    )


def draw_card_outline(
    left: float,
    bottom: float,
    width: float,
    height: float,
    color: tuple[int, ...],
    border: float = 1,
) -> None:
    """Contorno que acompanha os cantos de ``draw_card``."""

    points = rounded_points(left, bottom, width, height, _radius(width, height))
    arcade.draw_line_strip([*points, points[0]], color, border)
