"""Miniatura do mapa da corrida para as telas de escolha e carregamento.

Reaproveita a geometria da ``TrackView`` (centerline suavizada, asfalto,
pit lane paralela e linha de chegada), para a previa mostrar a mesma pista da
reproducao. O desenho e montado num quadro maior e reduzido por inteiro, entao
as proporcoes entre pista e boxes sao as da corrida.
"""

from __future__ import annotations

from bisect import bisect_right

import arcade
from PIL import Image, ImageDraw

from frontend.arcade.menu_decor import pixel_scale
from frontend.arcade.theme import TRACK_EDGE_COLOR
from frontend.arcade.track_preview import Bounds, ScreenPoint, fit_track_preview
from frontend.arcade.track_view import (
    _TRACK_EDGE_LINE_PX,
    _TRACK_LANE_MAX_PX,
    _TRACK_LANE_MIN_PX,
    TrackView,
    _lane_floor_px,
    _normalize,
    _pit_lane_stroke_px,
    _smooth_closed,
    _subdivide_closed,
    _unit_normals,
)

#: Reducao aplicada ao quadro em que a geometria e montada.
_SCALE = 0.5
#: Fator em que o mapa e desenhado antes de ser reduzido para a tela.
_SUPERSAMPLE = 4
#: Largura (m) se o backend nao informar a da pista.
_WIDTH_M = 12.0
_CAR_WIDTH_M = 2.0


def draw_assumed_marker(
    canvas: ImageDraw.ImageDraw, x: float, y: float, factor: float
) -> None:
    """Circulo ambar com "!": largura assumida, sem origem em database."""

    def box(half_w: float, top: float, bottom: float) -> tuple:
        return (
            x - half_w * factor,
            y + top * factor,
            x + half_w * factor,
            y + bottom * factor,
        )

    canvas.ellipse(box(6, -6, 6), fill=(245, 197, 66))
    canvas.rectangle(box(1, -3.5, 1), fill=(26, 28, 32))
    canvas.rectangle(box(1, 2.2, 4), fill=(26, 28, 32))


class _RaceGeometry:
    """Estado minimo que os metodos de geometria da ``TrackView`` consultam."""

    _lane_floor = _TRACK_LANE_MIN_PX
    _lane_scale_px = TrackView._lane_scale_px
    _lateral_scale = TrackView._lateral_scale
    _width_ratio = TrackView._width_ratio
    _space_pos_at = TrackView._space_pos_at
    _pit_side = TrackView._pit_side
    _build_pit_screen = TrackView._build_pit_screen
    _fit_pit_screen = TrackView._fit_pit_screen


class TrackMap:
    """Mapa pronto para desenhar dentro de ``bounds``."""

    def __init__(
        self,
        payload: object,
        bounds: Bounds,
        *,
        padding: float = 20,
        scale: float = _SCALE,
        service_radius: float = 3,
    ) -> None:
        self._service_radius = service_radius
        # Valida o contrato (levanta ``ValueError``) antes de montar o desenho.
        fitted = fit_track_preview(payload, bounds, padding=padding)
        self.lap_length_m = fitted.lap_length_m

        track = sorted(payload["track_points"], key=lambda p: p["sequence"])
        pit = sorted(payload["pit_lane_points"], key=lambda p: p["sequence"])
        left, bottom, width, height = bounds
        usable_w = (width - 2 * padding) / scale
        usable_h = (height - 2 * padding) / scale
        unit, aspect = _normalize([(p["x"], p["y"]) for p in (*track, *pit)])
        if usable_w / usable_h > aspect:
            draw_w, draw_h = usable_h * aspect, usable_h
        else:
            draw_w, draw_h = usable_w, usable_w / aspect

        def place(points):
            return [(x * draw_w, y * draw_h) for x, y in points]

        screen = place(_smooth_closed(unit[: len(track)]))

        track_width_m = float(payload.get("width_m") or _WIDTH_M)
        geometry = _RaceGeometry()
        geometry._cum = self._cumulative(track)
        geometry._lap_length = self.lap_length_m
        geometry._space_2d = {
            "width_m": track_width_m,
            "car_width_m": _CAR_WIDTH_M,
            "lap_length_m": self.lap_length_m,
            "width_profile_m": payload.get("width_profile_m") or [],
        }
        geometry._normals = _unit_normals(screen)
        geometry._pit_unit = unit[len(track) :]
        geometry._pit_approach_fraction = 1.0
        # Entrada e saida: ponto da pista mais proximo de cada ponta dos boxes.
        geometry._pit_entry_m, geometry._pit_exit_m = (
            geometry._cum[
                min(
                    range(len(track)),
                    key=lambda i: (
                        (track[i]["x"] - end["x"]) ** 2
                        + (track[i]["y"] - end["y"]) ** 2
                    ),
                )
            ]
            for end in (pit[0], pit[-1])
        )
        geometry._pit_length_m = 0.0
        geometry._lane_floor = _lane_floor_px(
            screen, self.lap_length_m, geometry._cum, track_width_m
        )
        pit_screen = geometry._fit_pit_screen(screen, 0.0, 0.0, draw_w, draw_h)

        lane_px = geometry._lane_scale_px(screen)
        half = (
            max(geometry._lane_floor, min(_TRACK_LANE_MAX_PX, track_width_m * lane_px)) / 2
        )

        # Centraliza o conjunto (pista + boxes) e reduz para a caixa.
        xs = [p[0] for p in (*screen, *pit_screen)]
        ys = [p[1] for p in (*screen, *pit_screen)]
        mid_x, mid_y = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2

        def fit(point) -> ScreenPoint:
            return (
                left + width / 2 + (point[0] - mid_x) * scale,
                bottom + height / 2 + (point[1] - mid_y) * scale,
            )

        self.track_points = tuple(fit(p) for p in screen)
        self.pit_lane_points = tuple(fit(p) for p in pit_screen)
        self._bounds = bounds
        # Ausente no payload (backend antigo): sem marcador.
        self.assumed_width = payload.get("width_from_database") is False
        self._half_px = half * scale
        self._edge_px = max(0.8, _TRACK_EDGE_LINE_PX * scale)
        self._pit_stroke_px = max(4.0, _pit_lane_stroke_px(lane_px) * scale)
        self._normals = geometry._normals
        # Largura local sobre a representativa, ponto a ponto (1 sem perfil).
        self._ratios = [geometry._width_ratio(d) for d in geometry._cum]
        service = next(p for p in pit if p.get("is_service_point") is True)
        self.service_point = self._along(
            self.pit_lane_points, float(service.get("path_fraction", 0.5))
        )
        self._texture: tuple[float, arcade.Texture] | None = None

    def _cumulative(self, track: list) -> list[float]:
        """Distancia de cada ponto, do contrato ou pelo comprimento do tracado."""

        if all("cumulative_distance_m" in p for p in track):
            return [p["cumulative_distance_m"] for p in track]
        arc = [0.0]
        for a, b in zip(track, track[1:]):
            arc.append(
                arc[-1] + ((b["x"] - a["x"]) ** 2 + (b["y"] - a["y"]) ** 2) ** 0.5
            )
        return [d / (arc[-1] or 1.0) * self.lap_length_m for d in arc]

    @staticmethod
    def _along(points: tuple[ScreenPoint, ...], fraction: float) -> ScreenPoint:
        arc = [0.0]
        for a, b in zip(points, points[1:]):
            arc.append(arc[-1] + ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5)
        target = fraction * arc[-1]
        i = max(0, min(bisect_right(arc, target) - 1, len(points) - 2))
        span = arc[i + 1] - arc[i]
        f = (target - arc[i]) / span if span else 0.0
        (x0, y0), (x1, y1) = points[i], points[i + 1]
        return x0 + (x1 - x0) * f, y0 + (y1 - y0) * f

    def prepare(self) -> arcade.Texture:
        """Monte a textura da escala atual, se ainda nao existir."""

        scale = pixel_scale()
        if self._texture is None or self._texture[0] != scale:
            self._texture = (scale, arcade.Texture(self._render(scale)))
        return self._texture[1]

    def draw(self, alpha: float = 1.0) -> None:
        arcade.draw_texture_rect(
            self.prepare(), arcade.LBWH(*self._bounds), alpha=round(alpha * 255)
        )

    def _render(self, scale: float) -> Image.Image:
        """Mapa nos pixels exatos da tela, suavizado por superamostragem."""

        left, bottom, width, height = self._bounds
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        factor = scale * _SUPERSAMPLE
        image = Image.new(
            "RGBA", (size[0] * _SUPERSAMPLE, size[1] * _SUPERSAMPLE), (0, 0, 0, 0)
        )

        canvas = ImageDraw.Draw(image)

        def at(point) -> tuple[float, float]:
            return ((point[0] - left) * factor, (bottom + height - point[1]) * factor)

        def stroke(points, color, thickness) -> None:
            canvas.line(
                [at(p) for p in points],
                fill=color,
                width=max(1, round(thickness * factor)),
                joint="curve",
            )

        def dot(point, radius, color) -> None:
            x, y = at(point)
            r = radius * factor
            canvas.ellipse((x - r, y - r, x + r, y + r), fill=color)

        # Mesma ordem da corrida: o asfalto cobre as pontas da pit lane.
        stroke(self.pit_lane_points, (190, 146, 52), self._pit_stroke_px)
        stroke(self.pit_lane_points, (64, 68, 74), self._pit_stroke_px / 2)
        dot(self.service_point, self._service_radius, (245, 197, 66))
        # Duas passadas: a borda e o que sobra da faixa clara sob o asfalto, o
        # que vale para larguras variaveis e curvas fechadas.
        count = len(self.track_points) - 1  # o ultimo repete o primeiro
        centers, ratios = _subdivide_closed(
            self.track_points[:count], self._ratios[:count]
        )
        for grow, color in (
            (self._edge_px / 2, TRACK_EDGE_COLOR),
            (-self._edge_px / 2, (26, 28, 32)),
        ):
            for i, (center, ratio) in enumerate(zip(centers, ratios)):
                half = self._half_px * ratio + grow
                stroke((center, centers[(i + 1) % len(centers)]), color, 2 * half)
                dot(center, half, color)
        (x0, y0), (nx, ny) = self.track_points[0], self._normals[0]
        reach = self._half_px * self._ratios[0] + 1.0
        stroke(
            (
                (x0 - nx * reach, y0 - ny * reach),
                (x0 + nx * reach, y0 + ny * reach),
            ),
            TRACK_EDGE_COLOR,
            2,
        )
        if self.assumed_width:
            draw_assumed_marker(canvas, (width - 11) * factor, 11 * factor, factor)
        return image.resize(size, Image.Resampling.LANCZOS)
