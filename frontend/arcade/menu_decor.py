"""Enfeites da tela inicial: fundo, sombras, barras de titulo e icones.

Tudo e desenhado por codigo, em unidades do quadro de design 1280x720, e e so
apresentacao: nenhuma funcao aqui guarda estado ou responde a cliques.
"""

from __future__ import annotations

from functools import lru_cache
from math import cos, pi, sin
from pathlib import Path
from random import Random

import arcade
from arcade.draw.helpers import _generic_draw_line_strip
from PIL import Image, ImageChops, ImageDraw

from frontend.arcade.theme import ACCENT_COLOR

_CORNER_STEPS = 6


def rounded_points(
    left: float, bottom: float, width: float, height: float, radius: float
) -> list[tuple[float, float]]:
    """Contorno convexo de um retangulo arredondado."""

    radius = max(0.0, min(radius, width / 2, height / 2))
    corners = (
        (left + width - radius, bottom + height - radius, 0.0),
        (left + radius, bottom + height - radius, pi / 2),
        (left + radius, bottom + radius, pi),
        (left + width - radius, bottom + radius, 3 * pi / 2),
    )
    return [
        (
            x + radius * cos(start + step * pi / 2 / _CORNER_STEPS),
            y + radius * sin(start + step * pi / 2 / _CORNER_STEPS),
        )
        for x, y, start in corners
        for step in range(_CORNER_STEPS + 1)
    ]


def fill_convex(points, color: tuple[int, ...]) -> None:
    """Preencha um poligono convexo sem a triangulacao em Python do Arcade.

    ``draw_polygon_filled`` roda um "ear clipping" a cada quadro e custava a
    maior parte do tempo das telas. Num contorno convexo basta intercalar os
    dois lados numa tira de triangulos.
    """

    order = [points[0]]
    low, high = 1, len(points) - 1
    while low <= high:
        order.append(points[low])
        if low != high:
            order.append(points[high])
        low, high = low + 1, high - 1
    _generic_draw_line_strip(order, color, arcade.gl.TRIANGLE_STRIP)


def draw_shadow(
    left: float,
    bottom: float,
    width: float,
    height: float,
    radius: float,
) -> None:
    """Sombra suave abaixo de um painel: camadas translucidas cada vez maiores."""

    for spread, alpha in ((4, 7), (2, 10), (1, 12)):
        fill_convex(
            rounded_points(
                left - spread,
                bottom - spread - 2,
                width + 2 * spread,
                height + 2 * spread,
                radius + spread,
            ),
            (0, 0, 0, alpha),
        )


def pixel_scale() -> float:
    """Pixels de tela por unidade do quadro de design 1280x720."""

    window = arcade.get_window()
    return min(window.width / 1280, window.height / 720) * window.get_pixel_ratio()


@lru_cache(maxsize=8)
def _resized_texture(path: str, width: int, height: int) -> arcade.Texture:
    with Image.open(path) as image:
        resized = image.convert("RGBA").resize(
            (width, height), Image.Resampling.LANCZOS
        )
    return arcade.Texture(resized)


def draw_sharp_image(
    path: Path, left: float, bottom: float, width: float, height: float
) -> None:
    """Imagem reamostrada para o tamanho em pixels, sem serrilhado na reducao."""

    scale = pixel_scale()
    texture = _resized_texture(
        str(path), max(1, round(width * scale)), max(1, round(height * scale))
    )
    arcade.draw_texture_rect(texture, arcade.LBWH(left, bottom, width, height))


def draw_backdrop(header_bottom: float, origin_x: float = 0.0) -> None:
    """Ondas ao fundo e bandeira quadriculada no canto superior direito."""

    for base, amplitude, alpha in ((560, 46, 5), (520, 62, 4), (80, 34, 4)):
        crest = [
            (origin_x + x, base + amplitude * sin(x / 230 + base) + (x / 1280) ** 2 * 90)
            for x in range(0, 1281, 40)
        ]
        for (x0, y0), (x1, y1) in zip(crest, crest[1:]):
            fill_convex(
                [(x0, y0), (x1, y1), (x1, y1 - 40), (x0, y0 - 40)],
                (150, 170, 200, alpha),
            )

    # Quadriculado inclinado e ondulado, que some em direcao a esquerda.
    columns, rows, size = 13, 4, 30

    def corner(column: int, row: int) -> tuple[float, float]:
        x = origin_x + 900 + column * size + row * 12
        y = (
            header_bottom
            - 8
            + row * size * 0.72
            + 10 * sin(column * 0.65)
            + column * 1.5
        )
        return x, y

    for column in range(columns):
        alpha = int(8 + 26 * column / columns)
        for row in range(rows):
            if (column + row) % 2:
                continue
            fill_convex(
                [
                    corner(column, row),
                    corner(column + 1, row),
                    corner(column + 1, row + 1),
                    corner(column, row + 1),
                ],
                (190, 200, 215, alpha),
            )


def draw_slash(x: float, center_y: float) -> None:
    """Barra vermelha inclinada antes dos titulos dos paineis."""

    fill_convex(
        [
            (x, center_y - 14),
            (x + 6, center_y - 14),
            (x + 15, center_y + 14),
            (x + 9, center_y + 14),
        ],
        ACCENT_COLOR,
    )


#: Quadro, em unidades de design, dos icones preenchidos (centrado na origem).
_SHAPE_BOX = (28, 18)
_SHAPE_SUPERSAMPLE = 8


@lru_cache(maxsize=16)
def _shape_texture(name: str, color: tuple[int, ...], scale: float) -> arcade.Texture:
    """Icone preenchido, desenhado grande e reduzido aos pixels da tela.

    As formas do Arcade nao tem suavizacao e ficavam serrilhadas nesse tamanho.
    Coordenadas em unidades de design, com y para cima.
    """

    box_w, box_h = _SHAPE_BOX
    unit = scale * _SHAPE_SUPERSAMPLE
    size = (max(1, round(box_w * scale)), max(1, round(box_h * scale)))
    image = Image.new(
        "RGBA",
        (size[0] * _SHAPE_SUPERSAMPLE, size[1] * _SHAPE_SUPERSAMPLE),
        (*color[:3], 0),
    )
    canvas = ImageDraw.Draw(image)
    ink = (*color[:3], 255)
    clear = (*color[:3], 0)

    def at(x: float, y: float) -> tuple[float, float]:
        return ((x + box_w / 2) * unit, (box_h / 2 - y) * unit)

    def poly(*points: tuple[float, float]) -> None:
        canvas.polygon([at(*p) for p in points], fill=ink)

    def disc(x: float, y: float, radius: float, fill=ink) -> None:
        canvas.ellipse(
            (*at(x - radius, y + radius), *at(x + radius, y - radius)), fill=fill
        )

    def box(x0: float, y0: float, x1: float, y1: float, radius: float = 0.4) -> None:
        canvas.rounded_rectangle((*at(x0, y1), *at(x1, y0)), radius * unit, fill=ink)

    if name == "car":
        # F1 de perfil, nariz a direita: asa traseira, carenagem, bico e asa.
        box(-13.5, 3.2, -9, 5)
        box(-12.4, -1, -10.8, 3.6)
        poly(
            (-11, -2.4),
            (-10.4, 0.6),
            (-4.4, 1.6),
            (-2.2, 5),
            (0, 5),
            (0.4, 2),
            (4, 1.6),
            (13.4, -2.2),
            (13.4, -3.4),
            (-11, -3.4),
        )
        box(9.8, -5.4, 14, -4.2)
        for wheel_x in (-7.4, 6.2):
            disc(wheel_x, -2.4, 4.3, clear)  # folga entre pneu e carroceria
            disc(wheel_x, -2.4, 3.5)
            disc(wheel_x, -2.4, 1.2, clear)
    else:  # trophy
        for side in (-1, 1):
            canvas.ellipse(
                (*at(side * 4.6 - 3, 6.4), *at(side * 4.6 + 3, 0.6)),
                outline=ink,
                width=round(1.3 * unit),
            )
        poly(
            (-4.8, 7), (4.8, 7), (4.4, 2.6), (2.8, 0), (0, -1.2), (-2.8, 0), (-4.4, 2.6)
        )
        box(-5.2, 6.4, 5.2, 8)
        box(-1, -4.8, 1, -0.6)
        box(-3.2, -6, 3.2, -4.4)
        box(-4.8, -8, 4.8, -5.8, 0.7)

    return arcade.Texture(image.resize(size, Image.Resampling.LANCZOS))


#: Degrade do fundo das previas (topo -> base) e amplitude do granulado.
_PREVIEW_TOP = (19, 22, 30)
_PREVIEW_BOTTOM = (9, 11, 16)


#: Byte aleatorio -> cinza em torno de 128 (sem efeito) com +-4 de granulado.
_GRAIN = bytes(124 + value % 9 for value in range(256))


@lru_cache(maxsize=32)
def _preview_texture(width: int, height: int, radius: int) -> arcade.Texture:
    """Fundo escuro com degrade e granulado fino, nos pixels exatos da tela."""

    ramp = Image.linear_gradient("L").resize((width, height))
    image = Image.composite(
        Image.new("RGB", (width, height), _PREVIEW_BOTTOM),
        Image.new("RGB", (width, height), _PREVIEW_TOP),
        ramp,
    )
    # Granulado com semente fixa: a textura e igual a cada execucao.
    noise = Random(7)
    grain = Image.frombytes(
        "L", (width, height), noise.randbytes(width * height).translate(_GRAIN)
    )
    image = ImageChops.add(image, Image.merge("RGB", (grain,) * 3), offset=-128)
    image = image.convert("RGBA")
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 1, height - 1), radius, 255)
    image.putalpha(mask)
    return arcade.Texture(image)


def draw_preview_background(
    left: float,
    bottom: float,
    width: float,
    height: float,
    radius: float = 7,
) -> None:
    """Cubra o interior de um cartao de previa, preservando a borda de 1 px."""

    scale = pixel_scale()
    inner_w, inner_h = width - 2, height - 2
    arcade.draw_texture_rect(
        _preview_texture(
            max(1, round(inner_w * scale)),
            max(1, round(inner_h * scale)),
            round(max(radius - 1, 0) * scale),
        ),
        arcade.LBWH(left + 1, bottom + 1, inner_w, inner_h),
    )


def draw_icon(name: str, x: float, y: float, color: tuple[int, ...]) -> None:
    """Icone de linha de cerca de 14 px centrado em ``(x, y)``."""

    def line(x0: float, y0: float, x1: float, y1: float) -> None:
        arcade.draw_line(x + x0, y + y0, x + x1, y + y1, color, 1.8)

    if name in ("car", "trophy"):
        width, height = _SHAPE_BOX
        arcade.draw_texture_rect(
            _shape_texture(name, tuple(color), round(pixel_scale(), 3)),
            arcade.LBWH(x - width / 2, y - height / 2, width, height),
        )
    elif name == "warning":
        line(-7.5, -6, 7.5, -6)
        line(-7.5, -6, 0, 7)
        line(0, 7, 7.5, -6)
        line(0, 2.5, 0, -1.5)
        line(0, -4.5, 0, -2.8)
    elif name == "wrench":
        # Cabo na diagonal e boca aberta na ponta de cima.
        arcade.draw_line(x - 6, y - 6, x + 1, y + 1, color, 3.2)
        arcade.draw_arc_outline(x + 3, y + 3, 8.5, 8.5, color, 80, 370, 3.6)
    elif name == "drop":
        arcade.draw_arc_outline(x, y - 2, 9, 9, color, 160, 380, 3)
        line(-4.2, -0.5, 0, 7)
        line(0, 7, 4.2, -0.5)
    elif name == "humidity":
        # Três traços de névoa: umidade do ar.
        for dy, dx in ((4, 0), (0, 2), (-4, -1)):
            line(-6 + dx, dy, 5 + dx, dy)
    elif name == "thermometer":
        line(0, -2, 0, 6)
        arcade.draw_circle_filled(x, y - 4, 3.2, color)
        line(2, 4, 4.5, 4)
        line(2, 1, 4.5, 1)
    elif name == "tyre":
        arcade.draw_circle_outline(x, y, 6, color, 2.4)
        arcade.draw_circle_outline(x, y, 2, color, 1.2)
    elif name == "rain":
        arcade.draw_arc_filled(x - 2, y + 2, 8, 8, color, 0, 180)
        arcade.draw_arc_filled(x + 3, y + 2, 6, 6, color, 0, 180)
        line(-6, 2, 6, 2)
        for dx in (-4, 0, 4):
            line(dx, -1, dx - 2, -6)
    elif name == "flag":
        line(-6, -7, -6, 7)
        # Quadriculada: casas alternadas num pano de 3 x 2.
        for column in range(3):
            for row in range(2):
                if (column + row) % 2 == 0:
                    arcade.draw_lbwh_rectangle_filled(
                        x - 5 + column * 4, y - 1 + row * 4, 4, 4, color
                    )
        arcade.draw_lbwh_rectangle_outline(x - 5, y - 1, 12, 8, color, 1)
    elif name == "eye":
        arcade.draw_ellipse_outline(x, y, 16, 10, color, 1.6)
        arcade.draw_circle_filled(x, y, 2.6, color)
    elif name == "stop":
        arcade.draw_lbwh_rectangle_filled(x - 5, y - 5, 10, 10, color)
    elif name == "plus":
        line(-6, 0, 6, 0)
        line(0, -6, 0, 6)
    elif name == "check":
        line(-7, 0, -2, -5)
        line(-2, -5, 7, 5)
    elif name == "chevron":
        line(-5, 2.5, 0, -2.5)
        line(0, -2.5, 5, 2.5)
    elif name == "trash":
        line(-6, 4, 6, 4)
        line(-2, 7, 2, 7)
        line(-4, 4, -3, -7)
        line(4, 4, 3, -7)
        line(-3, -7, 3, -7)
    elif name == "gear":
        arcade.draw_circle_outline(x, y, 4.5, color, 1.8)
        for tooth in range(8):
            angle = tooth * pi / 4
            line(5 * cos(angle), 5 * sin(angle), 7.5 * cos(angle), 7.5 * sin(angle))
    elif name == "grid":
        for dx in (-7, 1):
            for dy in (-7, 1):
                arcade.draw_lbwh_rectangle_filled(x + dx, y + dy, 6, 6, color)
    elif name == "disk":
        arcade.draw_lbwh_rectangle_outline(x - 6, y - 6, 12, 12, color, 1.8)
        line(-3, 6, -3, 2)
        line(-3, 2, 3, 2)
        line(3, 2, 3, 6)
    elif name == "user":
        arcade.draw_circle_outline(x, y + 3, 3.2, color, 1.5)
        arcade.draw_arc_outline(x, y - 7, 12, 11, color, 0, 180, 3)
    elif name == "clock":
        arcade.draw_circle_outline(x, y, 7, color, 1.5)
        line(0, 0, 0, 4)
        line(0, 0, 3, -2)
    elif name == "gauge":
        arcade.draw_arc_outline(x, y - 1, 14, 14, color, -30, 210, 3)
        line(0, -1, 4, 3)
    elif name == "sun":
        arcade.draw_circle_outline(x, y, 3.2, color, 1.5)
        for ray in range(8):
            angle = ray * pi / 4
            line(5 * cos(angle), 5 * sin(angle), 7.5 * cos(angle), 7.5 * sin(angle))
    elif name == "repeat":
        arcade.draw_arc_outline(x, y, 13, 13, color, 20, 160, 3)
        arcade.draw_arc_outline(x, y, 13, 13, color, 200, 340, 3)
        line(6, 2.5, 7, 6.5)
        line(6, 2.5, 2.5, 3.5)
        line(-6, -2.5, -7, -6.5)
        line(-6, -2.5, -2.5, -3.5)
    elif name == "dice":
        arcade.draw_lbwh_rectangle_outline(x - 6, y - 6, 12, 12, color, 1.5)
        for dx, dy in ((-3, 3), (0, 0), (3, -3)):
            arcade.draw_circle_filled(x + dx, y + dy, 1.3, color)
    elif name == "shuffle":
        line(-7, -4, -3, -4)
        line(-3, -4, 3, 4)
        line(3, 4, 7, 4)
        line(-7, 4, -3, 4)
        line(-3, 4, 3, -4)
        line(3, -4, 7, -4)
