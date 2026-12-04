from __future__ import annotations

import urllib.error
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from typing import Protocol

import arcade
import pyglet

from frontend.arcade.button_text import fit_button_text
from frontend.arcade.canvas_fit import CanvasFit, make_canvas_camera
from frontend.arcade.configuration_state import PlannedRace
from frontend.arcade.drawing import draw_rounded_panel
from frontend.arcade.menu_decor import (
    draw_backdrop,
    draw_icon,
    draw_sharp_image,
    fill_convex,
    rounded_points,
)
from frontend.arcade.race_control_feed import (
    RaceControlFeed,
    safety_car_position,
)
from frontend.arcade.race_launcher import LaunchOutcome
from frontend.arcade.race_playback import RacePlayback, track_condition_label
from frontend.arcade.theme import (
    ACCENT_COLOR,
    MENU_BACKGROUND_COLOR,
    PANEL_BORDER_COLOR,
    PRIMARY_TEXT_COLOR,
    TRACK_EDGE_COLOR,
)
from frontend.arcade.tournament_session import TournamentSession, single_race_session
from frontend.arcade.track_client import (
    fetch_race,
    fetch_saved_race,
    fetch_track,
    save_race,
)

SCREEN_WIDTH = 1280
SCREEN_HEIGHT = 720
# Canvas de projeto da tela de corrida. Toda a geometria, os layouts e os
# pontos de clique estao nestas unidades; a janela recebe o canvas por
# CanvasFit (escala uniforme e centralizada), entao as proporcoes nao dependem
# do tamanho da janela nem da escala de exibicao do Windows.
DESIGN_WIDTH = 1280
DESIGN_HEIGHT = 720
MARGIN = 80
# Folga vertical extra entre a pista e a faixa de recorte. A faixa desenhada se
# estende alem da linha central (ate _TRACK_LANE_MAX_PX / 2 a 1x); sem essa folga
# as bordas das extremidades ficavam fora da area visivel e eram cortadas.
_TRACK_FIT_PAD = 40.0
CAR_RADIUS = 7
# Largura visivel da faixa 2D (px), quando a corrida traz trajetoria espacial.
# E so apresentacao: a largura fisica real vem de ``track_space_2d.width_m``.
_TRACK_LANE_MIN_PX = 14.0
_TRACK_LANE_MAX_PX = 34.0
# Largura (m) desenhada com ``_TRACK_LANE_MIN_PX``. O piso e proporcional a
# largura de cada pista: sem isso, em escala de tela todas ficariam iguais.
_REFERENCE_WIDTH_M = 12.0
# Circuitos com trechos quase colados (Jeddah, Baku) afinam o piso ate este
# valor, para o asfalto de um trecho nao cobrir o do vizinho.
_TRACK_LANE_TIGHT_PX = 7.0
# --- Pit lane (apresentacao; parametros assumidos, nao calibrados) -------------
# A pit lane e desenhada parametricamente no MESMO espaco da pista e dos carros:
# (distance_m ao longo da centerline, lateral_m a partir do centro) convertidos
# por ``_space_pos_at``. Nao usa a telemetria crua da fixture para o traçado
# (irregular e parte dentro do asfalto); a fixture so decide de que LADO a faixa
# fica. Isto mantem a faixa fora do asfalto, com rampas diagonais suaves e sem
# teletransporte do carro, em qualquer pista e qualquer zoom.
#
# Folga visual (px) entre a borda EXTERNA do asfalto desenhado e o corpo da pit
# lane. Em px porque o asfalto tem um piso de legibilidade em px (ver
# ``_track_half_px``); casar a folga com esse piso garante separacao visivel
# mesmo em pistas longas, onde poucos metros viram poucos pixels.
_PIT_LANE_CLEARANCE_PX = 10.0
# Comprimento longitudinal (m) de cada rampa de entrada/saida. A rampa AVANCA ao
# longo da pista enquanto se afasta lateralmente, produzindo a diagonal suave
# (sem "L" de 90 graus). Fica dentro do avanco que o motor ja reserva (ramp
# offset de 60 m por ponta em circuitos longos).
# Rampa longa: a faixa se separa da pista devagar, sem "comecar do nada".
_PIT_LANE_RAMP_M = 130.0
# Espessura (px) da linha de borda do asfalto, em ``_ensure_lane_geometry``.
_TRACK_EDGE_LINE_PX = 1.1


def _pit_lane_stroke_px(lane_px: float) -> float:
    """Espessura total (px) do traço da pit lane (contorno amarelo).

    Fonte única para o desenho e para a folga que mantém a faixa fora da pista.
    """

    return max(5.0, 4.0 * lane_px)


# Balao de velocidade sobre o carro de um painel aberto.
# Zoom da pista: faixa de 1x a 8x; cada giro da roda multiplica por _ZOOM_WHEEL,
# cada tecla + ou - por _ZOOM_STEP.
_ZOOM_MIN = 1.0
_ZOOM_MAX = 8.0
_ZOOM_WHEEL = 1.15
_ZOOM_STEP = 1.25
_BALLOON_BG = (14, 17, 23)
_BALLOON_H = 20
_BALLOON_RADIUS = 6


def _car_half_size_px(length_m: float, width_m: float, pixels_per_m: float) -> tuple[float, float]:
    """Preserve a proporção física do carro, garantindo apenas um pixel visível.

    Um mínimo fixo independente do zoom fazia os retângulos parecerem em
    contato mesmo quando o motor mantinha espaço entre eles. A ampliação
    uniforme só atua quando a largura seria menor que um pixel.
    """
    length_px = length_m * pixels_per_m
    width_px = width_m * pixels_per_m
    scale = max(1.0, 1.0 / max(width_px, 1e-9))
    return length_px * scale / 2.0, width_px * scale / 2.0
# Vaga de box desenhada: o motor poe todo carro em servico no mesmo ponto da
# faixa, entao so a tela os separa (faixa de passagem livre, uma vaga por equipe).
_PIT_BAY_REACH_M = 25.0
_PIT_BAY_PASSING_KMH = 60.0


def _pit_bay_weight(pit_distance_m: float, service_m: float, speed_kmh: float) -> float:
    """0 na faixa de passagem, 1 parado no ponto de servico (transicao continua)."""

    near = max(0.0, 1.0 - abs(pit_distance_m - service_m) / _PIT_BAY_REACH_M)
    slow = max(0.0, 1.0 - speed_kmh / _PIT_BAY_PASSING_KMH)
    return min(1.0, 2.0 * near) * slow


# Linha de chegada/largada: onde a contagem de voltas recomeca (distancia zero).
_START_LINE_COLOR = (240, 240, 240)
_START_LINE_WIDTH = 3.0
_SAVE_OK_COLOR = (70, 211, 142)
_SAVE_ERROR_COLOR = (230, 120, 120)
BASE_PLAYBACK_SPEED = 1_000.0  # 1x = tempo real (1 s de simulacao por 1 s de tela)
MIN_SPEED = 1.0 / 256.0  # ~0,004x: permite camera lenta extrema
SPEED_FACTOR = 2.0  # cada toque em up/down dobra ou divide a velocidade

# Uma cor por carro para um grid de ate 20 carros; acima disso as cores voltam
# a se repetir. Todas com contraste suficiente sobre o fundo preto.
_PALETTE = [
    (225, 36, 54),
    (58, 134, 218),
    (70, 211, 142),
    (245, 197, 66),
    (168, 100, 233),
    (240, 132, 60),
    (90, 200, 250),
    (255, 105, 180),
    (160, 220, 80),
    (0, 175, 175),
    (200, 160, 255),
    (255, 160, 120),
    (210, 210, 210),
    (255, 225, 150),
    (110, 140, 255),
    (60, 180, 90),
    (230, 90, 140),
    (190, 150, 100),
    (150, 230, 220),
    (255, 240, 90),
]

_RAIN_LABEL = {
    "dry": ("Seco", (150, 200, 255)),
    "light_rain": ("Chuva leve", (120, 190, 255)),
    "heavy_rain": ("Chuva forte", (90, 150, 255)),
}

# Faixa de controle de prova: (fundo, texto) por status do motor. A pista
# inteira tambem e tingida, porque a bandeira do motor e global.
_STATUS_STYLE = {
    "GREEN": ((28, 110, 60), PRIMARY_TEXT_COLOR),
    "YELLOW": ((235, 190, 40), (20, 20, 20)),
    "VSC": ((235, 150, 40), (20, 20, 20)),
    "SC": ((235, 150, 40), (20, 20, 20)),
    "RED": ((200, 30, 40), PRIMARY_TEXT_COLOR),
}
_RESTART_STYLE = ((40, 170, 90), PRIMARY_TEXT_COLOR)
# Largura minima da faixa de bandeira (px de design); acima disso ela segue o texto.
_STATUS_BAND_MIN_W = 150
# Cabeçalho igual ao das telas de menu (logo à esquerda), em versão baixa para
# sobrar altura para a corrida. A bandeira fica dentro dele, à direita, e por
# isso nunca cobre o título nem as informações da pista.
_HEADER_BOTTOM = 664
_HEADER_BG = (7, 8, 12)
_LOGO_PATH = Path(__file__).with_name("assets") / "f1-logo.png"
# Quadro das condições da pista, logo abaixo do cabeçalho: (base, altura).
_INFO_BOTTOM = 628
_INFO_HEIGHT = 28
_INFO_RIGHT = 1260
_CARD_BG = (16, 19, 26)
# Ícone de cada item do quadro, pela primeira palavra do texto.
_INFO_ICONS = {
    "água": "drop",
    "pista": "thermometer",
    "umidade": "humidity",
    "borracha": "tyre",
}
# Topo dos avisos e do contador de cálculo, abaixo do quadro de informações.
_NOTICE_TOP = 616
_NOTICE_LINE = 15
# Classificação: linha dos títulos, primeira posição e altura da linha.
_STANDINGS_HEADER_Y = 645
_STANDINGS_TOP = 627
_STANDINGS_LINE = 16
_ROW_FONT_PT = 9.5
# Mensagens da corrida: base da primeira linha e altura de cada uma.
_FEED_BOTTOM = 60
_FEED_LINE = 15
_TRACK_TINT = {
    "YELLOW": (235, 190, 40),
    "VSC": (235, 150, 40),
    "SC": (235, 150, 40),
    "RED": (200, 30, 40),
}
_FEED_TINT = {**_TRACK_TINT, "GREEN": (70, 211, 142), "PIT": (255, 180, 50)}
_FEED_LINES = 6
# Classificacao: ate 20 posicoes de uma vez, e a lista para acima do feed de
# mensagens (texto de 52 px a 52 + 18*(N-1), com folga para a dica de rolagem).
_STANDINGS_MAX_VISIBLE = 20
_STANDINGS_BOTTOM = 165
# Trilho da rolagem da classificacao: x inicial e largura, em unidades de design.
_STANDINGS_RAIL_X = 6
_STANDINGS_RAIL_W = 6
_FEED_COLOR = (190, 198, 210)

# Composto -> (letra, cor). Composto desconhecido aparece como "?".
_COMPOUND_STYLE = {
    "SOFT": ("S", (225, 36, 54)),
    "MEDIUM": ("M", (245, 197, 66)),
    "HARD": ("H", (235, 235, 235)),
    "INTERMEDIATE": ("I", (70, 211, 142)),
    "WET": ("W", (58, 134, 218)),
}
_RETIREMENT_LABEL = {
    "CONTACT": "CONTATO",
    "CRASH": "BATIDA",
    "MECHANICAL": "QUEBRA",
    "FUEL": "SEM COMB.",
    "WEATHER": "RODOU",
}
_GAINED_COLOR = (70, 211, 142)
_LOST_COLOR = (255, 112, 112)
_PIT_COLOR = (240, 150, 40)
_HEADER_COLOR = (130, 140, 150)
_FUEL_COLOR = (170, 180, 195)
_LIFT_COAST_COLOR = (90, 200, 250)
# Colunas da classificacao: (cabecalho, x em px a partir da margem, ancora).
# Coluna KM/H, a partir da margem da tabela (x = 20). A faixa 2D avanca ate
# ~19 px antes do inicio da area da pista (meia faixa de _TRACK_LANE_MAX_PX),
# entao o numero termina ~11 px antes desse limite, sem encostar nos carros.
# Com combustivel, a coluna fica logo a direita de "L&C", sem se sobrepor.
_SPEED_X_FUEL = 423
_SPEED_X_PLAIN = 368
# Cada coluna e um texto proprio porque a fonte "monospace" nem sempre e
# monoespacada e alinhar com espacos deixava as colunas tortas.
_STANDING_COLUMNS = {
    "position": ("P", 17, "right"),
    "name": ("PILOTO", 25, "left"),
    "time": ("INTERVALO", 209, "right"),
    "tyre": ("PN", 223, "center"),
    "lap": ("VOL", 257, "right"),
    "stops": ("PAR", 286, "right"),
    "delta": ("+/-", 313, "right"),
    "fuel": ("COMB (kg)", 378, "right"),
    "saving": ("", 382, "left"),
    "speed": ("KM/H", _SPEED_X_FUEL, "right"),
}
# Colunas que so existem quando a corrida traz o modelo de massa.
_FUEL_COLUMNS = ("fuel", "saving")
# Medidor de combustivel a esquerda dos kg: (x a partir da margem, largura,
# altura) em px. A barra cheia e ``max_fuel_kg``, o teto regulamentar.
_FUEL_GAUGE = (320, 22, 5)
_TYRE_RADIUS = 6
# Folga minima entre o nome e o intervalo, e o tamanho minimo (pt) ao reduzir
# textos da classificacao para caber nessa folga.
_ROW_TEXT_GAP = 8
_ROW_MIN_FONT_PT = 7
# Largura reservada a esquerda para a classificacao; a pista e desenhada so no
# espaco restante, para que tabela e tracado nao se sobreponham. As colunas de
# combustivel alargam a tabela apenas nas corridas que as tem.
STANDINGS_WIDTH = 405
FUEL_STANDINGS_WIDTH = 465

_ROW_HOVER = (45, 52, 66)
# Linha realcada do carro selecionado para o grafico de decomposicao.
_SELECTED_ROW_COLOR = (54, 74, 96)
# Fatias do grafico de decomposicao de velocidade (fracao de v_max).
_BREAKDOWN_EFFECTIVE_COLOR = (90, 200, 120)
_BREAKDOWN_TRANSIENT_COLOR = (150, 150, 160)
_BREAKDOWN_CORNER_COLOR = (120, 150, 230)
_BREAKDOWN_FACTOR_COLORS = {
    "tyre": (230, 170, 70),
    "fuel": (170, 180, 195),
    "weather": (90, 200, 250),
    "race_control": (240, 150, 40),
}
_BREAKDOWN_LABELS = {
    "effective": "velocidade",
    "transient": "acel/freio",
    "corner": "curva",
    "tyre": "pneu",
    "fuel": "combustível",
    "weather": "clima",
    "race_control": "controle",
}
# Painel flutuante da decomposicao: um por piloto, arrastavel e fechavel.
_PANEL_W = 208.0
# Altura justa para o conteudo mais longo: titulo, duas barras, tres linhas
# de legenda (seis fatores em duas colunas), quatro atributos do piloto e seis
# linhas do estado do carro. Ao acrescentar ou remover linhas, ajuste aqui (10.5
# unidades por linha de legenda, 11 por linha de contexto), senao sobra ou
# falta espaco no rodape do painel.
_PANEL_H = 218.0
_PANEL_TITLE_H = 15.0  # faixa de titulo (arrastar aqui)
_PANEL_CLOSE = 11.0  # lado do botao de fechar
# Tamanho do titulo do painel (pt): padrao e minimo antes de encurtar o nome.
_BREAKDOWN_TITLE_PT = 8
_BREAKDOWN_TITLE_MIN_PT = 6
# Valores comparados entre pilotos no painel: (maior é melhor, casas mostradas).
# Só os fixos durante a corrida: desgaste, aderência e combustível mudam a cada
# instante e não são destacados. Ritmo é acréscimo ao tempo de volta e gestão de
# pneu multiplica o desgaste, então neles o menor é o melhor. Agressividade não
# é vantagem em si: o verde marca só o maior valor.
_COMPARED = {
    "ritmo": (False, 2),
    "compostura": (True, 2),
    "agressividade": (True, 2),
    "gestão de pneu": (False, 2),
    "velocidade base": (True, 0),
    "aceleração base": (True, 1),
}
_PANEL_BG = (17, 20, 27)
_PANEL_BORDER = (70, 84, 100)
_PANEL_CASCADE = 24.0  # deslocamento entre paineis novos
# Coluna dos paineis: o primeiro fica na borda direita do espaco da classificacao,
# do fundo da janela para cima. Cada painel novo sobe _PANEL_STEP px.
_PANEL_RIGHT_GAP = 10.0
_PANEL_BOTTOM = 20.0
_PANEL_STEP = 40.0


def _clamp_axis(
    pan: float,
    center: float,
    zoom: float,
    low: float,
    high: float,
    area_low: float,
    area_high: float,
    margin: float = 0.0,
) -> float:
    """Limita o deslocamento de um eixo: a pista cobre a area, ou fica centrada se couber.

    ``margin`` (px, ja com zoom) estende a pista para os dois lados: a faixa tem
    largura, e as bordas dela tambem precisam poder ser trazidas para a tela.
    """

    new_low = center + (low - center) * zoom - margin
    new_high = center + (high - center) * zoom + margin
    if new_high - new_low >= area_high - area_low:
        return min(max(pan, area_high - new_high), area_low - new_low)
    return (area_low + area_high) / 2 - (new_low + new_high) / 2


class _BreakdownPanel:
    """Painel flutuante da decomposicao de um piloto; posicao pelo canto inf-esq."""

    __slots__ = ("driver_id", "x", "y")

    def __init__(self, driver_id: str, x: float, y: float) -> None:
        self.driver_id = driver_id
        self.x = x
        self.y = y
_SWITCH_BG = (27, 31, 41)
# Botao desabilitado (modo ao vivo): fundo quase do fundo da tela e texto apagado.
_DISABLED_BG = (17, 20, 27)
_DISABLED_TEXT = (90, 98, 108)
_PRIMARY_BG = (222, 8, 30)
_PRIMARY_HOVER = (250, 35, 55)
# Barra inferior: ordem da esquerda para a direita e largura de cada posicao.
_BAR_ORDER = ("save", "prev", "next", "end", "results")
_BAR_WIDTHS = {"save": 130, "prev": 130, "next": 170, "end": 130, "results": 130}
# Setas das etapas: so o simbolo, entao ocupam pouco espaco. "Voltar a lista"
# usa a mesma posicao da proxima etapa, mas com o texto inteiro (largura cheia).
_ARROW_WIDTH = 36
_BAR_GAP = 10
_BAR_RIGHT_MARGIN = 20
_BAR_BOTTOM = 16
_BAR_HEIGHT = 32
_BAR_RADIUS = 8
_ABORT_WIDTH = 150


def _normalize(points):
    """Reduza a geometria a coordenadas [0,1], preservando a razao de aspecto."""

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
    span_x = max_x - min_x or 1
    span_y = max_y - min_y or 1
    return [((x - min_x) / span_x, (y - min_y) / span_y) for x, y in points], (
        span_x / span_y
    )


def _smoothstep(u: float) -> float:
    """Interpolacao suave em ``[0, 1]`` com derivada nula nas pontas (3u^2-2u^3).

    Usada nas rampas da pit lane: faz o deslocamento lateral comecar e terminar
    tangente, de modo que a conexao com a borda da pista e com o corpo fique sem
    quina ("L" de 90 graus).
    """

    u = max(0.0, min(1.0, u))
    return u * u * (3.0 - 2.0 * u)


def _smooth_closed(unit):
    """Media movel leve da centerline fechada, para a reta nao serrilhar.

    Os pontos ``x,y`` da geometria tem ruido de arredondamento: numa reta, isso
    faz o carro desenhado seguir uma polilinha levemente ziguezagueante
    (stutter visual). Uma media de cinco pontos no anel remove esse ruido de
    alta frequencia sem deslocar curvas reais, que variam devagar entre pontos.
    """

    n = len(unit)
    unique = n - 1  # o ultimo ponto repete o primeiro
    if unique < 5:
        return unit
    out = []
    for i in range(unique):
        sx = sy = 0.0
        for j in range(-2, 3):  # janela de 5 pontos no anel
            x, y = unit[(i + j) % unique]
            sx += x
            sy += y
        out.append((sx / 5.0, sy / 5.0))
    out.append(out[0])
    return out


def _smooth_open(unit: list[tuple[float, float]], passes: int = 3) -> list[tuple[float, float]]:
    """Media movel leve da polilinha aberta dos boxes.

    Suaviza ruidos de alta frequencia e os angulos vivos na transicao de
    entrada e saida da pit lane, mantendo os pontos extremos ancorados no
    tracado principal.
    """
    if len(unit) < 4:
        return unit
    pts = list(unit)
    n = len(pts)
    for _ in range(passes):
        smoothed = [pts[0]]
        for i in range(1, n - 1):
            x = 0.25 * pts[i - 1][0] + 0.5 * pts[i][0] + 0.25 * pts[i + 1][0]
            y = 0.25 * pts[i - 1][1] + 0.5 * pts[i][1] + 0.25 * pts[i + 1][1]
            smoothed.append((x, y))
        smoothed.append(pts[-1])
        pts = smoothed
    return pts


def _segment_hit(a, b, c, d):
    """Ponto de cruzamento dos segmentos ``ab`` e ``cd`` (interiores), ou None."""

    rx, ry = b[0] - a[0], b[1] - a[1]
    sx, sy = d[0] - c[0], d[1] - c[1]
    den = rx * sy - ry * sx
    if abs(den) < 1e-12:
        return None
    qx, qy = c[0] - a[0], c[1] - a[1]
    t = (qx * sy - qy * sx) / den
    u = (qx * ry - qy * rx) / den
    if 0.0 < t < 1.0 and 0.0 < u < 1.0:
        return (a[0] + t * rx, a[1] + t * ry)
    return None


def _remove_loops(samples):
    """Corte os lacos de uma curva paralela aberta.

    ``samples`` sao pares ``(ponto, distancia)``. Por dentro de uma curva com
    raio menor que o deslocamento, a paralela se cruza e forma um laco ("rabo
    de andorinha"). O trecho entre os dois segmentos que se cruzam e removido e
    trocado pelo ponto de cruzamento, que herda a distancia do primeiro ponto
    descartado. Quadratico no numero de pontos; roda so quando o layout muda.
    """

    pts = list(samples)
    i = 0
    while i < len(pts) - 3:
        cut = None
        for j in range(len(pts) - 2, i + 1, -1):
            hit = _segment_hit(pts[i][0], pts[i + 1][0], pts[j][0], pts[j + 1][0])
            if hit is not None:
                cut = (j, hit)
                break
        if cut is None:
            i += 1
            continue
        j, hit = cut
        pts = pts[: i + 1] + [(hit, pts[i + 1][1])] + pts[j + 1 :]
        i += 1
    return pts


def _track_segments_near(track, points, reach):
    """Segmentos da centerline dentro da caixa de ``points`` ampliada por ``reach``.

    So eles podem estar perto da pit lane; filtrar antes reduz o custo das
    medidas de distancia, que rodam uma vez por layout.
    """

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    lo_x, hi_x = min(xs) - reach, max(xs) + reach
    lo_y, hi_y = min(ys) - reach, max(ys) + reach
    return [
        (a, b)
        for a, b in zip(track, track[1:])
        if max(a[0], b[0]) >= lo_x
        and min(a[0], b[0]) <= hi_x
        and max(a[1], b[1]) >= lo_y
        and min(a[1], b[1]) <= hi_y
    ]


def _min_dist_to_segments(p, segs) -> float:
    """Menor distancia de ``p`` ate os segmentos (nao so ate os vertices).

    Com vertices espacados, a distancia ao vertice superestima a folga e
    deixaria pixels da faixa sobre o asfalto entre dois vertices.
    """

    best = float("inf")
    px, py = p
    for a, b in segs:
        dx, dy = b[0] - a[0], b[1] - a[1]
        seg2 = dx * dx + dy * dy
        f = 0.0 if seg2 == 0 else max(
            0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / seg2)
        )
        d2 = (px - a[0] - f * dx) ** 2 + (py - a[1] - f * dy) ** 2
        if d2 < best:
            best = d2
    return best**0.5


#: Subdivisoes por trecho da linha central ao desenhar as bordas.
_EDGE_SUBDIVISIONS = 4
def _subdivide_closed(points, values):
    """Catmull-Rom num anel sem ponto repetido; ``values`` interpola linear."""

    n = len(points)
    dense, extra = [], []
    for i in range(n):
        p0, p1, p2, p3 = (points[(i + k) % n] for k in (-1, 0, 1, 2))
        for step in range(_EDGE_SUBDIVISIONS):
            t = step / _EDGE_SUBDIVISIONS
            dense.append(
                tuple(
                    0.5
                    * (
                        2 * b
                        + (c - a) * t
                        + (2 * a - 5 * b + 4 * c - d) * t * t
                        + (3 * b - a - 3 * c + d) * t**3
                    )
                    for a, b, c, d in zip(p0, p1, p2, p3)
                )
            )
            extra.append(values[i] + (values[(i + 1) % n] - values[i]) * t)
    return dense, extra


#: Passadas da media [1, 2, 1] sobre cada borda ja sem lacos.
_EDGE_SMOOTHING_PASSES = 12
#: Passadas extras, e o alcance em pontos, onde havia laco: arredondam o bico.
_EDGE_CUSP_PASSES = 80
_EDGE_CUSP_REACH = 10
#: Vizinhos do anel denso consultados para detectar um laco da borda.
_EDGE_LOOP_WINDOW = 60


def _edge_polyline(centers, normals, halves, side: float) -> list:
    """Borda de um lado do anel, sem os bicos das curvas fechadas.

    Onde a curva e mais fechada que a meia largura, o deslocamento pela normal
    forma um laco: seus pontos ficam mais perto da linha central que a propria
    meia largura. Eles sao trocados por uma corda entre os vizinhos validos, e
    a borda e suavizada para tirar o serrilhado do tracado.
    """

    count = len(centers)
    edge = [
        (x + side * nx * half, y + side * ny * half)
        for (x, y), (nx, ny), half in zip(centers, normals, halves)
    ]
    window = min(_EDGE_LOOP_WINDOW, count // 2)
    valid = []
    for i, ((x, y), half) in enumerate(zip(edge, halves)):
        limit = (0.97 * half) ** 2
        valid.append(
            all(
                (x - centers[(i + k) % count][0]) ** 2
                + (y - centers[(i + k) % count][1]) ** 2
                >= limit
                for k in range(-window, window + 1)
            )
        )
    kept = [i for i, ok in enumerate(valid) if ok]
    for start, end in zip(kept, [*kept[1:], *(i + count for i in kept[:1])]):
        (x0, y0), (x1, y1) = edge[start], edge[end % count]
        for i in range(start + 1, end):
            f = (i - start) / (end - start)
            edge[i % count] = (x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)
    for _ in range(_EDGE_SMOOTHING_PASSES):
        edge = [
            (
                (edge[i - 1][0] + 2 * x + edge[(i + 1) % count][0]) / 4,
                (edge[i - 1][1] + 2 * y + edge[(i + 1) % count][1]) / 4,
            )
            for i, (x, y) in enumerate(edge)
        ]
    cusps = {
        (i + k) % count
        for i, ok in enumerate(valid)
        if not ok
        for k in range(-_EDGE_CUSP_REACH, _EDGE_CUSP_REACH + 1)
    }
    for _ in range(_EDGE_CUSP_PASSES):
        for i in cusps:
            (ax, ay), (x, y), (bx, by) = edge[i - 1], edge[i], edge[(i + 1) % count]
            edge[i] = ((ax + 2 * x + bx) / 4, (ay + 2 * y + by) / 4)
    return edge


def _closed_stroke(ring, width: float) -> list:
    """Triangulos de um traco de ``width`` px ao longo de um anel fechado."""

    half = width / 2
    normals = _unit_normals([*ring, ring[0]])
    sides = [
        ((x + nx * half, y + ny * half), (x - nx * half, y - ny * half))
        for (x, y), (nx, ny) in zip(ring, normals)
    ]
    points = []
    for (a, b), (c, d) in zip(sides, [*sides[1:], sides[0]]):
        points.extend((a, b, c, b, d, c))
    return points


def _driver_colors(race: Mapping, cars: Sequence) -> dict:
    """Cor de cada piloto, igual ao vivo, no resultado final e na reproducao.

    A ordem de ``cars`` muda entre a trajetoria ao vivo e o ``history``, entao a
    cor segue o grid de largada, presente nos dois; sem ele, o ``driver_id``.
    """

    grid = {
        str(entry["driver_id"]): entry.get("position", 0)
        for entry in race.get("starting_grid") or ()
    }
    ids = sorted(
        {*grid, *(car.driver_id for car in cars)},
        key=lambda i: (i not in grid, grid.get(i, 0), i),
    )
    return {i: _PALETTE[n % len(_PALETTE)] for n, i in enumerate(ids)}


def _lane_floor_px(
    screen, lap_length_m: float, cum, width_m: float = _REFERENCE_WIDTH_M
) -> float:
    """Piso da largura desenhada, limitado pelo vao entre trechos vizinhos.

    Para cada ponto mede a distancia (px) ao ponto mais proximo que esteja a
    mais de 250 m dele pela pista. Usa o percentil 5, e nao o minimo, para um
    cruzamento real (Suzuka) nao afinar o circuito inteiro.
    """

    base = _TRACK_LANE_MIN_PX * width_m / _REFERENCE_WIDTH_M
    gaps = []
    for (x, y), here in zip(screen, cum):
        nearest = base
        for (ox, oy), there in zip(screen, cum):
            along = abs(here - there)
            if abs(x - ox) < nearest and abs(y - oy) < nearest:
                if min(along, lap_length_m - along) > 250.0:
                    nearest = min(nearest, ((x - ox) ** 2 + (y - oy) ** 2) ** 0.5)
        gaps.append(nearest)
    if not gaps:
        return base
    return max(_TRACK_LANE_TIGHT_PX, sorted(gaps)[len(gaps) // 20])


def _unit_normals(unit):
    """Normal unitaria (para a esquerda do sentido) em cada ponto da centerline.

    Mesma construcao de ``build_track_space`` no motor: a tangente vem dos
    vizinhos no anel fechado e e girada 90 graus. ``unit`` sao os pontos ja
    normalizados; a normal fica no mesmo plano, para o offset lateral do carro
    casar com o desenho da pista.
    """

    n = len(unit)
    unique = n - 1  # o ultimo ponto repete o primeiro
    normals = []
    for i in range(n):
        prev_i = (i - 1) % unique
        next_i = (i + 1) % unique if i < unique else 1 % unique
        tx = unit[next_i][0] - unit[prev_i][0]
        ty = unit[next_i][1] - unit[prev_i][1]
        length = (tx * tx + ty * ty) ** 0.5 or 1.0
        normals.append((-ty / length, tx / length))
    return normals


def _build_time_to_distance(cum, physical=None):
    """Mapa fracao-de-tempo-da-volta -> distancia, pelo perfil fisico do motor.

    Usa o tempo acumulado de cada ponto, de modo que a posicao na tela e a
    velocidade exibida saem da mesma fonte. Sem perfil, o mapa e linear.
    """

    lap_length = cum[-1]
    if not physical or len(physical) < 2:
        return lambda t: max(0.0, min(1.0, t)) * lap_length

    total_time = physical[-1]["time_s"] or 1.0
    time_marks = [p["time_s"] / total_time for p in physical]
    dists = [p["distance_m"] for p in physical]
    marks = len(time_marks) - 1

    def mapper(t: float) -> float:
        t = max(0.0, min(1.0, t))
        i = max(0, min(bisect_right(time_marks, t) - 1, marks - 1))
        t0, t1 = time_marks[i], time_marks[i + 1]
        f = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
        return dists[i] + (dists[i + 1] - dists[i]) * f

    return mapper


def _build_speed_lookup(profile):
    if not profile:
        return None
    dists = [p["distance_m"] for p in profile]
    speeds_kmh = [p["speed_ms"] * 3.6 for p in profile]
    lap_length = dists[-1] or 1.0

    def lookup(distance_m: float) -> float:
        d = distance_m % lap_length
        i = max(1, min(bisect_right(dists, d), len(dists) - 1))
        d0, d1 = dists[i - 1], dists[i]
        f = (d - d0) / (d1 - d0) if d1 > d0 else 0.0
        return speeds_kmh[i - 1] + (speeds_kmh[i] - speeds_kmh[i - 1]) * f

    return lookup


def saved_race_inputs(saved_id: str | None) -> tuple[dict, dict]:
    """(pista, corrida) de uma corrida salva, ou da atual se ``saved_id`` for None.

    So faz as chamadas HTTP: pode rodar fora da thread do Arcade. A
    ``TrackView`` e criada depois, na thread da janela.
    """

    race = fetch_saved_race(saved_id) if saved_id else fetch_race()
    circuit_id = _race_circuit_id(race)
    if circuit_id is None:
        raise RuntimeError("a corrida não tem pista no setup")
    return fetch_track(circuit_id), race


def _load_race_view(saved_id: str | None) -> TrackView:
    """Monte a TrackView de uma corrida salva (ou da atual, se ``saved_id`` None)."""

    track, race = saved_race_inputs(saved_id)
    return TrackView(track, race)


class StageNavigator(Protocol):
    """Troca de etapa para uma TrackView sem torneio pronto (corrida em andamento).

    Quem implementa e a tela de carregamento, dona dos buffers das etapas.
    ``stage_status(n)`` responde ``"done"`` (a etapa terminou), ``"running"``
    (tem metadados ou fatias, mas ainda calcula) ou ``"missing"`` (nao comecou).
    ``go_to(n)`` troca a janela pela etapa ``n``. ``planned_of(n)`` traz o
    planejamento da etapa, para o rotulo e a volta inicial da sessao.
    """

    @property
    def total_stages(self) -> int: ...

    def stage_status(self, number: int) -> str: ...

    def planned_of(self, number: int) -> PlannedRace: ...

    def go_to(self, number: int) -> None: ...


def stage_arrows(navigator: StageNavigator, stage: int) -> tuple[bool, bool]:
    """Setas (anterior, proxima) visiveis na etapa ``stage``.

    A anterior aparece so quando a etapa anterior ja terminou. A proxima aparece
    quando a seguinte ja comecou, concluida ou ainda calculando, para o usuario
    acompanhar a etapa em curso. As etapas rodam em sequencia, entao com a etapa
    1 ainda calculando nenhuma seta aparece: a etapa 2 nao comeca antes dela.
    """

    previous = stage > 1 and navigator.stage_status(stage - 1) == "done"
    following = (
        stage < navigator.total_stages
        and navigator.stage_status(stage + 1) != "missing"
    )
    return previous, following


class TrackView(arcade.View):
    """Reproduz a corrida volta a volta sobre a geometria da pista.

    ``_elapsed`` e o relogio da corrida em ms. Posicoes, volta atual e
    classificacao vem de ``RacePlayback``, construido a partir do ``history``
    do motor; a view so converte voltas em metros e metros em pontos da tela.
    """

    #: Piso do asfalto deste circuito (px a 1x), ver ``_lane_floor_px``.
    _lane_floor = _TRACK_LANE_MIN_PX

    def __init__(
        self,
        track: dict,
        race: dict,
        notices: Sequence[str] = (),
        tournament: TournamentSession | None = None,
        stage_index: int = 1,
        list_view: arcade.View | None = None,
        saveable: bool = True,
        live: bool = False,
        live_poll: "Callable[[], None] | None" = None,
        on_abort_live: "Callable[[], None] | None" = None,
        navigator: "StageNavigator | None" = None,
    ) -> None:
        """``notices`` sao avisos de quem disparou a corrida (origem do grid,
        opcoes ignoradas pelo motor), mostrados no canto superior direito.

        Com ``tournament``, a view mostra a etapa ``stage_index`` e oferece o
        botao para a proxima etapa. O botao "Resultados" existe sempre: sem
        torneio, mostra a corrida avulsa como um torneio de uma etapa.

        Com ``live`` (Opcao A), a corrida ainda esta sendo calculada: o
        ``RacePlayback`` abre so com a trajetoria ja pronta, o relogio para na
        borda do calculado (``live_edge_ms``) e os paineis que dependem do
        resultado completo (classificacao, pneu, combustivel, bandeiras) ficam
        ocultos ate ``apply_live_chunk``/``finish_stage``/``finish_run`` receberem
        o restante.

        Com ``navigator`` (corrida em andamento, sem torneio pronto), as setas
        "<" e ">" trocam de etapa pelo navegador, e "Resultados" usa o torneio
        entregue por ``finish_run`` quando o plano inteiro termina.
        """

        super().__init__()
        self._live = live
        # Enquanto a corrida roda, a tela de carregamento ja nao recebe ``on_update``
        # (esta view a substituiu), entao e ESTA view que precisa drenar a fila
        # de eventos do backend a cada quadro. ``live_poll`` faz essa drenagem
        # (fatias de trajetoria -> ``apply_live_chunk``; fim de etapa ->
        # ``finish_stage``; fim do plano -> ``finish_run``).
        self._live_poll = live_poll
        # Abortar a corrida a partir da visualizacao (cancela o backend e volta a
        # configuracao). Vale enquanto o plano inteiro nao terminou.
        self._on_abort_live = on_abort_live
        self._abort_hover = False
        # Troca de etapa pelo navegador (ver ``StageNavigator``), e o torneio
        # completo, entregue por ``finish_run`` quando o plano termina.
        self._navigator = navigator
        self._run_tournament: TournamentSession | None = None
        self._tournament = tournament
        self._track_data = track
        # Lista de simulacoes salvas de onde a corrida foi aberta; sem ela, nao
        # ha botao de voltar. O botao ocupa o lugar do "Proxima etapa", que so
        # existe em torneio.
        self._list_view = list_view
        self._back_hover = False
        # Corridas abertas das simulacoes salvas ja estao salvas: sem "Salvar".
        self._saveable = saveable
        self._stage_index = stage_index
        self._track = track
        pts = sorted(track["track_points"], key=lambda p: p["sequence"])
        self._cum = [p["cumulative_distance_m"] for p in pts]
        self._pit_path = (race.get("pit_lane_2d") or {}).get("points", [])
        self._pit_service_m = (race.get("pit_lane_2d") or {}).get("service_distance_m")
        self._pit_entry_m = (race.get("pit_lane_2d") or {}).get("entry_distance_m", 0.0)
        self._pit_exit_m = (race.get("pit_lane_2d") or {}).get("exit_distance_m", 0.0)
        # Comprimento do caminho dos boxes no motor: ``pit_distance_m`` do carro
        # vai de 0 a este valor. ``_build_pit_screen`` reparametriza o traçado de
        # tela sobre este intervalo para ``_pit_pos_at`` casar com o desenho.
        self._pit_length_m = (race.get("pit_lane_2d") or {}).get("length_m", 0.0)
        # Fração de ``usable_m`` em que o motor deixa o carro na entrada dos
        # boxes. Corridas salvas antes de ``spatial-pit-lane-v3`` não a trazem;
        # nelas o motor usava 0.75.
        self._pit_approach_fraction = (race.get("pit_lane_2d") or {}).get(
            "approach_lateral_fraction", 0.75
        )
        self._pit_distances = [p[0] for p in self._pit_path]
        # Telemetria crua da fixture, projetada; usada so para detectar o lado.
        self._pit_screen_raw = []
        # O caminho aberto usa a mesma transformação da pista, inclusive nas
        # conexões de entrada/saída exportadas pelo motor.
        unit, self._aspect = _normalize(
            [(p["x"], p["y"]) for p in pts] + [(p[1], p[2]) for p in self._pit_path]
        )
        self._unit = _smooth_closed(unit[: len(pts)])
        self._pit_unit = unit[len(pts) :]
        self._pit_screen = []
        # Caminho que o carro segue nos boxes; difere da faixa desenhada so nas
        # rampas (ver ``_build_pit_screen``).
        self._pit_car_screen = []
        self._lap_length = track["lap_length_m"]
        track_physical = track.get("speed_profile_physical")

        self._track_physical = track_physical
        self._playback = RacePlayback(race, live=live)
        # ``_race`` e o dict corrente da corrida; ``_build_speed_lookups`` o le
        # para os perfis por piloto. Atribuido aqui (antes do uso) e reatribuido
        # ao resultado completo em ``_ensure_full_applied``.
        self._race = race
        # Perfil fisico por piloto (ADR da modelagem de pista): converte a
        # fracao de volta do RacePlayback em distancia na pista (reta rapida,
        # curva lenta) e em velocidade km/h. Sem perfil, cai no linear.
        self._build_speed_lookups()
        self._total_laps = self._playback.total_laps
        self._color_by_driver = _driver_colors(race, self._playback.cars)
        self._race_len_ms = self._playback.duration_ms
        # Motor 2D: a corrida traz a trajetoria espacial (distancia + lateral por
        # instante). Com ela os carros andam lado a lado e ganham hitbox; sem
        # ela (motor detalhado ou corrida antiga) o desenho cai no circulo sobre
        # a linha de centro, como antes.
        self._trajectories = race.get("trajectories_2d") or {}
        self._space_2d = race.get("track_space_2d") or {}
        self._is_2d = bool(self._trajectories and self._space_2d)
        self._normals = []
        # Cache da faixa 2D: a geometria (bordas + asfalto), em unidades de design,
        # vai para a GPU uma vez por zoom, arrasto e cor, num ShapeElementList em batch.
        # Recalcular e re-triangular a faixa (centenas de vertices) a cada frame
        # travava a animacao; o batch resolve isso.
        self._lane_cache_key: tuple | None = None
        self._lane_shapes: arcade.shape_list.ShapeElementList | None = None
        self._lane_px = 1.0
        # Corridas sem o modelo de massa (salvas antes dele ou rodadas sem
        # ``fuel-v1.json``) mantem a tabela de antes, sem colunas vazias.
        # No modo ao vivo o combustivel por volta ainda nao existe, mas o
        # ``starting_grid`` (meta) ja indica se a corrida usa massa: reservar a
        # largura final desde o inicio evita que a tabela e a pista se desloquem
        # quando a corrida completa chega (transicao sem salto).
        live_has_fuel = live and any(
            isinstance(entry, dict) and entry.get("fuel_kg") is not None
            for entry in (race.get("starting_grid") or [])
        )
        self._show_fuel = self._playback.has_fuel or live_has_fuel
        self._standings_width = (
            FUEL_STANDINGS_WIDTH if self._show_fuel else STANDINGS_WIDTH
        )
        self._fuel_scale_kg = _fuel_scale_kg(self._playback)
        # No modo ao vivo nao ha ``fuel_states`` (history) para o medidor se
        # escalar; usa a maior carga de largada do ``starting_grid`` do meta.
        if self._fuel_scale_kg is None and live_has_fuel:
            loads = [
                entry["fuel_kg"]
                for entry in (race.get("starting_grid") or [])
                if isinstance(entry, dict) and entry.get("fuel_kg") is not None
            ]
            self._fuel_scale_kg = max(loads) if loads else None
        self._feed = RaceControlFeed(
            race, {car.driver_id: car.name for car in self._playback.cars}
        )
        # Estado da pista por volta (agua, temperatura), quando o backend o envia.
        self._weather = _weather_segments(race)

        # Volta inicial da exibicao (sessao da etapa). A corrida ja foi simulada
        # desde a largada; so o relogio da reproducao comeca mais adiante.
        session = None
        if tournament is not None:
            session = tournament.stage(stage_index).planned.session
        elif navigator is not None and not live:
            # Reproducao de etapa concluida: comeca na volta da sessao, como no
            # torneio. Ao vivo fica na volta 1, pois a trajetoria ainda e parcial.
            session = navigator.planned_of(stage_index).session
        self._start_lap = 1 if session is None else session.first_lap
        self._elapsed = self._playback.lap_start_ms(self._start_lap)
        self._speed = 1.0
        self._speed_kmh: dict[str, float] = {}
        # Posicao na tela de cada carro neste quadro, para o balao acompanhar.
        self._car_anchors: dict[str, tuple[float, float]] = {}
        self._balloon_texts: dict[str, arcade.Text] = {}
        # Tamanho de design de cada texto (fonte em unidades do canvas). A fonte
        # real do texto e esse valor vezes a escala da janela, aplicada em _draw_label.
        self._label_sizes: dict[arcade.Text, float] = {}
        # Zoom e deslocamento da pista (so ela; classificacao e botoes ficam fixos).
        # A caixa da pista sem zoom limita o arrasto; (0, 0, 0, 0) ate o primeiro quadro.
        self._zoom = _ZOOM_MIN
        self._pan = (0.0, 0.0)
        self._base_bbox = (0.0, 0.0, 0.0, 0.0)
        self._track_drag: tuple[float, float] | None = None
        self._direction = 1  # +1 para frente, -1 para tras
        self._paused = False
        # Decomposicao de velocidade: paineis flutuantes, um por piloto. A
        # ordem da lista e o z-order (ultimo no topo). Clique numa linha da
        # tabela abre/fecha; o painel e arrastavel pela faixa de titulo.
        self._show_breakdown = self._playback.has_speed_breakdown
        self._breakdown_panels: list[_BreakdownPanel] = []
        self._standing_row_rects: list[tuple[str, tuple[float, float, float, float]]] = []
        # Primeira posicao visivel da classificacao.
        self._standing_scroll = 0
        # Arrasto do cursor da classificacao: (y do ponteiro, posicao) no inicio.
        self._standing_drag: tuple[float, float] | None = None
        # Painel em arraste e offset do cursor ate o canto, e contador de
        # cascata para paineis novos nao nascerem exatamente sobrepostos.
        self._dragging_panel: _BreakdownPanel | None = None
        self._drag_offset = (0.0, 0.0)
        self._panel_opened_count = 0
        if tournament is not None:
            self._circuit = tournament.stage_title(stage_index)
        elif navigator is not None:
            # Mesmo rotulo de ``TournamentSession.stage_title``, sem o torneio pronto.
            self._circuit = (
                f"Etapa {stage_index}/{navigator.total_stages} · "
                f"{navigator.planned_of(stage_index).name}"
            )
        else:
            self._circuit = _race_title(race, track)
        self._switch_hover = False
        self._end_hover = False
        self._next_hover = False
        self._prev_hover = False
        self._results_hover = False
        self._prev_text = arcade.Text(
            "‹",
            0,
            0,
            PRIMARY_TEXT_COLOR,
            11,
            anchor_x="center",
            anchor_y="center",
        )

        self._title = arcade.Text(
            "", 0, 0, PRIMARY_TEXT_COLOR, 15, bold=True, anchor_y="center"
        )
        self._info_texts = [
            arcade.Text("", 0, 0, PRIMARY_TEXT_COLOR, 10, anchor_y="center")
            for _ in range(len(_INFO_ICONS) + 1)
        ]
        self._hud = arcade.Text(
            "", 20, 34, PRIMARY_TEXT_COLOR, 11, font_name="monospace"
        )
        # Contador de progresso do calculo, no canto, enquanto a corrida ainda
        # e computada (playback incremental, Opcao A): "voltas calculadas N/Y".
        self._live_hint = arcade.Text(
            "", 0, 0, _HEADER_COLOR, 10, anchor_x="right"
        )
        # Rotulo do botao "Abortar" do modo ao vivo.
        self._abort_text = arcade.Text(
            "Abortar simulação",
            0,
            0,
            PRIMARY_TEXT_COLOR,
            11,
            bold=True,
            anchor_x="center",
            anchor_y="center",
        )
        # Voltas ja calculadas pelo backend (vem dos eventos ``progress`` do
        # stream, encaminhados pela tela de carregamento). (0, 0) ate o primeiro.
        self._live_progress: tuple[int, int] = (0, 0)
        # Resultado completo (``done``) guardado ao vivo, mas a montagem do
        # ``history`` -- que congela o laco por um instante -- so acontece quando
        # o usuario clica "Resultados"/"Pular pro fim" (``_ensure_full_applied``).
        # Ate la a corrida de fundo toca com a classificacao parcial.
        self._pending_full_race: dict | None = None
        # Resultado disponivel: habilita os botoes do fim (ainda sem montar). Corrida
        # salva ou torneio ja tem resultado; ao vivo, ou com navegador (etapa de
        # corrida em andamento), so depois de ``finish_run``.
        self._results_available = not live and navigator is None
        self._notice_texts = [
            arcade.Text(notice, 0, 0, _HEADER_COLOR, 9, anchor_x="right")
            for notice in notices
        ]
        self._help = arcade.Text(
            "espaço pausa · ← → sentido · ↑ ↓ velocidade · − + zoom · R reinicia",
            20,
            17,
            (130, 140, 150),
            8.5,
            font_name="monospace",
        )
        # Salvar a corrida exibida: o pedido roda numa thread e o resultado volta
        # pela fila, lido em ``on_update`` na thread do Arcade.
        self._saving = False
        self._save_results: SimpleQueue[tuple[str, str]] = SimpleQueue()
        self._save_message = arcade.Text(
            "", 0, 0, _SAVE_OK_COLOR, 10, anchor_x="right", anchor_y="bottom"
        )
        self._switch_text = arcade.Text(
            "Salvar corrida",
            0,
            0,
            PRIMARY_TEXT_COLOR,
            11,
            anchor_x="center",
            anchor_y="center",
        )
        self._back_text = arcade.Text(
            "‹  Voltar à lista",
            0,
            0,
            PRIMARY_TEXT_COLOR,
            11,
            anchor_x="center",
            anchor_y="center",
        )
        self._end_text = arcade.Text(
            "Fim da Etapa",
            0,
            0,
            PRIMARY_TEXT_COLOR,
            11,
            anchor_x="center",
            anchor_y="center",
        )
        self._results_text = arcade.Text(
            "Resultados",
            0,
            0,
            PRIMARY_TEXT_COLOR,
            11,
            bold=True,
            anchor_x="center",
            anchor_y="center",
        )
        # So existe com uma etapa seguinte; na ultima a posicao fica vazia.
        # Com navegador o texto existe sempre; ``_next_visible`` decide se aparece.
        next_label = None
        if (tournament is not None and tournament.has_next(stage_index)) or (
            navigator is not None
        ):
            next_label = "›"
        self._next_text = (
            arcade.Text(
                next_label,
                0,
                0,
                PRIMARY_TEXT_COLOR,
                11,
                bold=True,
                anchor_x="center",
                anchor_y="center",
            )
            if next_label
            else None
        )
        self._row_texts: list[dict[str, arcade.Text]] = []
        # As celulas da classificacao (~160 textos) vao num unico lote: uma
        # chamada de desenho por texto derrubava a taxa de quadros.
        self._standings_batch = pyglet.graphics.Batch()
        self._header_texts = {
            key: arcade.Text(label, 0, 0, _HEADER_COLOR, 7.5, bold=True, anchor_x=anchor)
            for key, (label, _, anchor) in _STANDING_COLUMNS.items()
        }
        # Textos reutilizaveis do grafico de decomposicao de velocidade. Os
        # mesmos objetos sao reposicionados por painel a cada frame.
        self._breakdown_title = arcade.Text(
            "", 0, 0, PRIMARY_TEXT_COLOR, 9, bold=True, anchor_y="center"
        )
        self._breakdown_close_x = arcade.Text(
            "×", 0, 0, PRIMARY_TEXT_COLOR, 9, bold=True,
            anchor_x="center", anchor_y="center",
        )
        # Secao de contexto do painel: atributos do piloto e estado do carro.
        # Cabecalhos das secoes de contexto (PILOTO e CARRO).
        self._breakdown_section_headers = [
            arcade.Text(
                "", 0, 0, PRIMARY_TEXT_COLOR, 6.5, bold=True, anchor_y="center"
            )
            for _ in range(2)
        ]
        # Cada linha e um par (rotulo a esquerda, valor a direita) para alinhar.
        self._breakdown_context = [
            (
                arcade.Text("", 0, 0, _HEADER_COLOR, 7, anchor_y="center"),
                arcade.Text(
                    "", 0, 0, PRIMARY_TEXT_COLOR, 7,
                    anchor_x="right", anchor_y="center",
                ),
            )
            for _ in range(16)
        ]
        # Legenda das fatias: rotulo a esquerda, valor % alinhado a direita.
        self._breakdown_legend = {
            key: (
                arcade.Text("", 0, 0, PRIMARY_TEXT_COLOR, 7, anchor_y="center"),
                arcade.Text(
                    "", 0, 0, PRIMARY_TEXT_COLOR, 7,
                    anchor_x="right", anchor_y="center",
                ),
            )
            for key in (
                "effective",
                "transient",
                "corner",
                "tyre",
                "fuel",
                "weather",
                "race_control",
            )
        }
        self._status_text = arcade.Text(
            "",
            0,
            0,
            PRIMARY_TEXT_COLOR,
            12,
            bold=True,
            anchor_x="center",
            anchor_y="center",
        )
        self._feed_texts = [
            arcade.Text("", 20, 0, _FEED_COLOR, 9.5, font_name="monospace")
            for _ in range(_FEED_LINES)
        ]

    def on_show_view(self) -> None:
        super().on_show_view()
        arcade.set_background_color(MENU_BACKGROUND_COLOR)

    def _canvas_fit(self) -> CanvasFit:
        """Mapeamento atual entre o canvas de design e a janela.

        Recalculado a cada chamada, e so aritmetica: assim um redimensionamento
        nunca deixa uma escala antiga para o proximo evento de mouse.
        """

        return CanvasFit.fit((DESIGN_WIDTH, DESIGN_HEIGHT), self.window.get_size())

    def _canvas_camera(self) -> arcade.Camera2D:
        """Camera que desenha formas em unidades de design, escaladas e centralizadas."""

        return make_canvas_camera(self._canvas_fit(), self.window)

    def _logical_pointer(self, x: float, y: float) -> tuple[float, float]:
        """Converte o ponteiro (unidades da janela) para unidades de design."""

        return self._canvas_fit().to_logical(x, y)

    def _apply_label_size(self, text: arcade.Text, size: float | None = None) -> None:
        """Aplica ao texto o tamanho de design, convertido para a escala da janela.

        ``size`` redefine o tamanho de design (ajustes de largura e botoes). Sem
        ele, vale o ultimo tamanho registrado. Um texto novo usa o tamanho da sua
        criacao, que ainda esta em unidades de design porque nunca foi desenhado.
        A fonte so e trocada quando muda, pois cada troca refaz o layout do texto.
        """

        if size is not None:
            self._label_sizes[text] = size
        design = self._label_sizes.setdefault(text, text.font_size)
        target = design * self._canvas_fit().scale
        if abs(text.font_size - target) > 1e-6:
            text.font_size = target

    def _label_width(self, text: arcade.Text) -> float:
        """Largura do texto em unidades de design, medida na escala da janela.

        Medir na escala em que o texto e desenhado evita divergir do que aparece
        na tela. Dividir pela escala devolve o valor ao espaco de design do layout.
        """

        self._apply_label_size(text)
        return text.content_width / self._canvas_fit().scale

    def _draw_label(
        self,
        text: arcade.Text,
        x: float,
        y: float,
        *,
        base_size: float | None = None,
    ) -> None:
        """Desenha ``text`` em (x, y) de design, rasterizado na escala da janela.

        Um texto desenhado pela camera escalada sairia borrado, entao a posicao
        e o tamanho viram unidades da janela e o desenho usa a camera padrao. Ao
        sair dela, a camera de design e restaurada. As ancoragens do texto
        (anchor_x/anchor_y) continuam valendo.
        """

        self._apply_label_size(text, base_size)
        text.x, text.y = self._canvas_fit().to_window(x, y)
        with self.window.default_camera.activate():
            text.draw()

    def _bar_rect(self, key: str) -> tuple[int, int, int, int]:
        """(left, bottom, width, height) do botao ``key`` na barra inferior.

        Da esquerda para a direita: salvar, etapa anterior, proxima etapa (ou
        voltar a lista), fim da etapa e resultados. Em torneio ou navegador, um
        botao oculto deixa a posicao vazia, para os demais nao mudarem de lugar
        ao trocar de etapa. Numa corrida avulsa as setas nunca aparecem, entao
        as posicoes delas sao fechadas e a barra fica sem buraco.
        """

        left = DESIGN_WIDTH - _BAR_RIGHT_MARGIN
        stages = (
            getattr(self, "_tournament", None) is not None
            or getattr(self, "_navigator", None) is not None
        )
        for name in reversed(_BAR_ORDER):
            if name != key and not stages:
                if name == "prev" or (
                    name == "next" and getattr(self, "_list_view", None) is None
                ):
                    continue
            width = self._bar_width(name)
            left -= width
            if name == key:
                return left, _BAR_BOTTOM, width, _BAR_HEIGHT
            left -= _BAR_GAP
        raise KeyError(key)

    def _bar_width(self, name: str) -> int:
        """Largura da posicao ``name`` da barra; as setas sao estreitas."""

        if name == "prev":
            return _ARROW_WIDTH
        if name == "next":
            # Com "Voltar a lista" na posicao, o texto precisa da largura cheia.
            if self._next_text is None and self._list_view is not None:
                return _BAR_WIDTHS["next"]
            return _ARROW_WIDTH
        return _BAR_WIDTHS[name]

    def _abort_rect(self):
        """(left, bottom, width, height) do botao 'Abortar', na barra inferior.

        Fica logo a esquerda de "Salvar corrida", na mesma linha da barra. Assim
        nao invade o feed de mensagens da corrida, que ocupa o canto inferior
        esquerdo a partir de ``_FEED_BOTTOM`` (ver ``_draw_race_control``).
        """

        save_left, bottom, _, _ = self._bar_rect("save")
        width = _ABORT_WIDTH
        return (save_left - _BAR_GAP - width, bottom, width, _BAR_HEIGHT)

    def _abort_available(self) -> bool:
        """Mostra 'Abortar' enquanto a corrida inteira ainda nao terminou.

        Vale em todas as etapas de uma corrida ao vivo, inclusive nas ja
        concluidas (replay), e some so com ``finish_run``. Nas views sem
        callback de abortar (salvas, torneio) o botao nao aparece.
        """

        return self._on_abort_live is not None and self._run_tournament is None

    def _switch_rect(self):
        """(left, bottom, width, height) do botao 'Salvar corrida'."""

        return self._bar_rect("save")

    def _prev_rect(self):
        """(left, bottom, width, height) do botao de etapa anterior."""

        return self._bar_rect("prev")

    def _next_rect(self):
        """(left, bottom, width, height) do botao de proxima etapa ou voltar a lista."""

        return self._bar_rect("next")

    def _end_rect(self):
        """(left, bottom, width, height) do botao 'Fim da Etapa'."""

        return self._bar_rect("end")

    def _results_rect(self):
        """(left, bottom, width, height) do botao 'Resultados', na borda direita."""

        return self._bar_rect("results")

    def _has_previous(self) -> bool:
        """Seta "<" visivel: etapa anterior do torneio, ou etapa concluida (navegador)."""

        if self._tournament is not None:
            return self._stage_index > 1
        if self._navigator is not None:
            return stage_arrows(self._navigator, self._stage_index)[0]
        return False

    def _next_visible(self) -> bool:
        """Seta ">" visivel: proxima etapa do torneio, ou etapa ja iniciada (navegador)."""

        if self._tournament is not None:
            return self._next_text is not None
        if self._navigator is not None:
            return stage_arrows(self._navigator, self._stage_index)[1]
        return False

    def _open_previous(self) -> None:
        """Volte para a etapa anterior: do torneio, numa TrackView nova; ou pelo navegador."""

        if self._tournament is None:
            assert self._navigator is not None
            self._navigator.go_to(self._stage_index - 1)
            return
        tournament = self._tournament
        index = self._stage_index - 1
        stage = tournament.stage(index)
        self.window.show_view(
            TrackView(
                stage.track,
                stage.race,
                notices=tournament.notices,
                tournament=tournament,
                stage_index=index,
                saveable=self._saveable,
            )
        )

    def _open_next(self) -> None:
        """Avance para a proxima etapa ou abra o resultado do torneio."""

        if self._tournament is None:
            assert self._navigator is not None
            self._navigator.go_to(self._stage_index + 1)
            return
        tournament = self._tournament
        if tournament.has_next(self._stage_index):
            index = self._stage_index + 1
            stage = tournament.stage(index)
            self.window.show_view(
                TrackView(
                    stage.track,
                    stage.race,
                    notices=tournament.notices,
                    tournament=tournament,
                    stage_index=index,
                    saveable=self._saveable,
                )
            )
            return
        self._open_results()

    def _open_results(self) -> None:
        """Abra o resultado da corrida inteira, com volta para esta tela.

        Sem torneio (corrida salva ou aberta da lista), a corrida vira um
        torneio de uma etapa, para a tela de resultados ser a mesma.
        """

        from frontend.arcade.tournament_view import TournamentResultView

        tournament = self._tournament
        if tournament is None:
            tournament = self._run_tournament
        if tournament is None:
            tournament = single_race_session(
                self._track_data,
                self._race,
                _race_title(self._race, self._track_data),
                self._total_laps,
            )
        self.window.show_view(
            TournamentResultView(tournament, return_view=self, saveable=self._saveable)
        )

    def _track_half_px(self, screen: list[tuple[float, float]]) -> float:
        """Meia-largura da pista em pixels projetados."""
        lane_px = self._lane_scale_px(screen)
        # Largura fisica da pista na escala da tela: a mesma escala dos boxes e dos
        # carros, para que a pit lane (desenhada em metros) nunca caia dentro do
        # asfalto. So um piso de 1 px impede a faixa de sumir.
        total_px = self._space_2d.get("width_m", 12.0) * lane_px
        lane_min, _ = self._lane_px_limits()
        return max(lane_min, total_px) / 2.0

    def _width_ratio(self, distance_m: float) -> float:
        """Largura local sobre a representativa; 1 onde nao ha perfil."""

        space = getattr(self, "_space_2d", {})
        profile = space.get("width_profile_m")
        lap_m = space.get("lap_length_m")
        if not profile or not lap_m:
            return 1.0
        position = (distance_m % lap_m) / lap_m * len(profile)
        index = int(position)
        a = profile[index % len(profile)]
        b = profile[(index + 1) % len(profile)]
        return (a + (b - a) * (position - index)) / space.get("width_m", 12.0)

    def _pit_side(
        self, screen: list[tuple[float, float]], lane_px: float
    ) -> float:
        """Lado (+1/-1) da pista onde a fixture dos boxes fica, no espaço de tela.

        A telemetria crua da fixture e irregular, mas basta para decidir o LADO:
        projeta o ponto medio dela sobre a normal de tela no ponto da centerline
        mais proximo e usa o sinal. O traçado em si NAO usa a telemetria crua
        (ver docstring de ``_build_pit_screen``).
        """

        if not self._pit_screen_raw:
            return 1.0
        px, py = self._pit_screen_raw[len(self._pit_screen_raw) // 2]
        # Ponto da centerline no meio do intervalo entrada->saida, com sua normal.
        mid = self._pit_entry_m + (
            (self._pit_exit_m - self._pit_entry_m) % self._lap_length
        ) / 2.0
        cx, cy, nx, ny = self._space_pos_at(screen, lane_px, mid, 0.0)
        side = (px - cx) * nx + (py - cy) * ny
        return 1.0 if side >= 0 else -1.0

    def _fit_pit_screen(
        self, screen, off_x: float, off_y: float, draw_w: float, draw_h: float
    ) -> list[tuple[float, float]]:
        """Afine o asfalto enquanto a faixa dos boxes nao couber ao lado dele.

        Sem espaco entre os trechos (Monaco), a faixa passaria por baixo da
        pista. O piso desce 1 px por vez ate ela caber ou ate o minimo.
        """

        while True:
            pit = self._build_pit_screen(screen, off_x, off_y, draw_w, draw_h)
            if not self._pit_hidden or self._lane_floor <= _TRACK_LANE_TIGHT_PX:
                return pit
            self._lane_floor = max(_TRACK_LANE_TIGHT_PX, self._lane_floor - 1.0)

    def _build_pit_screen(
        self,
        screen: list[tuple[float, float]],
        off_x: float,
        off_y: float,
        draw_w: float,
        draw_h: float,
    ) -> list[tuple[float, float]]:
        """Traçado dos boxes na tela, parametrico, no espaço da pista e dos carros.

        Construido inteiramente em ``(distance_m, lateral_m)`` e convertido por
        ``_space_pos_at`` (a mesma funcao que posiciona o asfalto e os carros),
        de modo que a faixa acompanhe exatamente a pista em qualquer pista e
        qualquer zoom. A telemetria crua da fixture so define o LADO
        (``_pit_side``); o traçado e sintetico:

        - DUAS polilinhas com a mesma amostragem: a faixa desenhada (devolvida)
          tem as pontas na borda do asfalto; o caminho do carro
          (``self._pit_car_screen``) tem as pontas no lateral real em que o
          motor deixa o carro (``usable * 0.75``). Elas so diferem nas rampas;
          assim a faixa fica fora da pista e o carro entra sem salto;
        - corpo RETO (linha de tela entre as pontas das rampas), deslocado
          ``body_off = half_px + _PIT_LANE_CLEARANCE_PX`` px do eixo, SEMPRE
          fora do asfalto;
        - rampas curtas (``_PIT_LANE_RAMP_M`` m) que AVANCAM ao longo da pista
          enquanto se afastam lateralmente (``smoothstep``), dando a diagonal
          suave em vez de um "L" de 90 graus ou um gancho.

        Reparametriza ``self._pit_distances`` pelo comprimento de arco sintetico,
        reescalado para ``[0, length_m]`` do motor, para ``_pit_pos_at`` (carro
        nos boxes) interpolar este mesmo traçado a partir de ``pit_distance_m``.
        """

        # Telemetria crua projetada, guardada so para detectar o lado.
        self._pit_screen_raw = [
            (off_x + ux * draw_w, off_y + uy * draw_h) for ux, uy in self._pit_unit
        ]
        lane_px = self._lane_scale_px(screen)
        side = self._pit_side(screen, lane_px)

        # Deslocamentos em PIXELS (pre-zoom), nao em metros. A medicao PITDUMP
        # mostrou que converter a meia-largura DESENHADA de volta a metros
        # (edge_m) produzia valores sem sentido (15 m numa pista de 12 m) porque
        # o asfalto e desenhado com piso de legibilidade, nao com a largura
        # fisica. Trabalhar direto em px, ao longo da normal projetada, casa a
        # faixa com a borda do asfalto por construcao.
        #
        # ``_apply_zoom`` e uma escala UNIFORME: um offset de K px pre-zoom vira
        # K*zoom px pos-zoom, e ``track_half_px`` tambem escala por zoom (o piso
        # ``_TRACK_LANE_MIN_PX*zoom`` e ``width_m*lane_px*zoom`` crescem juntos).
        # Logo a faixa fica sempre ``_PIT_LANE_CLEARANCE_PX*zoom`` px FORA da
        # borda, em qualquer zoom.
        # Meia-largura desenhada do asfalto, PRE-zoom. NAO usamos
        # ``_track_half_px``, que embute ``self._zoom`` no piso (via
        # ``_lane_px_limits``): como este traçado e montado pre-zoom e so depois
        # passa por ``_apply_zoom`` (escala uniforme por zoom), aplicar o piso
        # ja zoomado aqui multiplicaria o zoom duas vezes — foi o que a medicao
        # PITDUMP mostrou (``track_half_px`` ia de 7 a 56 px com o zoom). Com o
        # piso SEM zoom, ``_apply_zoom`` escala a faixa pelo mesmo fator do
        # asfalto, e a folga em px fica constante em relacao a borda.
        width_m = self._space_2d.get("width_m", 12.0)
        car_w = self._space_2d.get("car_width_m", 2.0)
        # Os boxes se afastam da parte mais larga DO TRECHO DELES (um alargamento
        # do outro lado da volta os jogaria longe e deixaria as rampas bruscas);
        # o carro entra pela largura local da entrada, a mesma que o motor usa.
        span_m = (self._pit_exit_m - self._pit_entry_m) % self._lap_length
        half_px = max(self._lane_floor, width_m * lane_px) / 2.0
        half_px *= max(
            1.0,
            max(
                TrackView._width_ratio(self, self._pit_entry_m + span_m * k / 20)
                for k in range(21)
            ),
        )
        # As PONTAS do caminho comecam EXATAMENTE onde o motor deixa o carro ao
        # chegar: ele desloca a lateral para ``entry_side * usable * 0.75`` (m)
        # nos 60 m antes da entrada, com avanco real, e a trajetoria carrega
        # esse ``lateral_m``. Ancorar a ponta nesse mesmo lateral faz o caminho
        # continuar o movimento real do carro, sem salto nem deslize lateral
        # inventado. ``usable = meia-largura - meia-largura-do-carro`` (igual ao
        # motor), convertido a px pela escala atual.
        entry_ratio = (
            TrackView._width_ratio(self, self._pit_entry_m)
        )
        usable_m = max(0.5, width_m * entry_ratio / 2.0 - car_w / 2.0)
        # Duas pontas diferentes, uma por requisito:
        # - ``edge_off``: ponta da faixa DESENHADA, na borda do asfalto;
        # - ``car_off``: ponta do caminho que o CARRO segue, no lateral real em
        #   que o motor o deixa (``usable * 0.75``), que cai DENTRO do asfalto
        #   desenhado (o piso de legibilidade desenha a pista ~2,6x mais larga).
        # Usar uma ponta so para os dois obrigava a escolher entre faixa no meio
        # da pista ou carro teletransportando.
        # Nenhum pixel da faixa sobre a pista, e nenhum vão: o EIXO da faixa
        # fica a meia espessura do traço mais a meia espessura da linha de borda
        # do asfalto, além da borda. Essas espessuras são px de TELA (não escalam
        # com ``_apply_zoom``), mas este traçado é pré-zoom e depois é
        # multiplicado por ``self._zoom``. Por isso a folga é calculada com a
        # espessura pós-zoom e dividida pelo zoom: na tela ela fica constante e
        # o contorno da faixa encosta na borda do asfalto em qualquer zoom.
        # O traçado fica em cache por layout (``_projected``), sem depender do
        # zoom; usa a folga de zoom 1, a maior (a folga relativa so diminui com
        # zoom). Como as pontas ficam em ``car_off`` e nao em ``edge_off``, isso
        # nao abre vao na ligacao com a pista.
        stroke_margin = (
            _pit_lane_stroke_px(lane_px) / 2.0 + _TRACK_EDGE_LINE_PX / 2.0 + 0.5
        )
        edge_off = half_px + stroke_margin
        # Mesma escala lateral de exibição usada nos carros (``_lateral_scale``),
        # para a ponta coincidir com o carro desenhado.
        car_off = (
            usable_m
            * self._pit_approach_fraction
            * lane_px
            * self._lateral_scale(lane_px, self._lane_floor)
        )
        # O CORPO fica inteiro fora do asfalto (``edge_off`` ja desconta a
        # espessura do traco), a uma folga da borda desenhada.
        body_off = max(edge_off, half_px + _PIT_LANE_CLEARANCE_PX)

        length_m = (self._pit_exit_m - self._pit_entry_m) % self._lap_length
        if length_m <= 0:
            length_m = self._lap_length
        ramp = min(_PIT_LANE_RAMP_M, length_m / 2.0)
        step = max(2.0, length_m / 200.0)

        # Converte um offset em px para o ``lateral_m`` que ``_space_pos_at``
        # espera (ele faz ``lateral_m * lane_px``), para reaproveitar a mesma
        # normal projetada do asfalto e dos carros.
        def at(dist: float, off_px: float) -> tuple[float, float]:
            lat_m = side * off_px / lane_px if lane_px else 0.0
            return self._space_pos_at(screen, lane_px, dist, lat_m)[:2]

        n_ramp = max(2, int(ramp / step))

        # Perfil de afastamento ao longo da distancia: rampa de entrada
        # (car_off -> body_off), corpo a ``body_off`` e rampa de saida
        # (body_off -> car_off). A faixa acompanha a pista como curva PARALELA
        # (uma reta entre as pontas virava corda e cortava a pista no grampo de
        # Spa).
        n_total = max(2 * n_ramp + 1, int(length_m / step))
        dists = [self._pit_entry_m + length_m * k / n_total for k in range(n_total + 1)]

        def base_off(d: float) -> float:
            s = d - self._pit_entry_m
            if s < ramp:
                return car_off + (body_off - car_off) * _smoothstep(s / ramp)
            if s > length_m - ramp:
                return car_off + (body_off - car_off) * _smoothstep((length_m - s) / ramp)
            return body_off

        base = [base_off(d) for d in dists]
        # Afastamento VIAVEL em cada ponto: o maior entre ``edge_off`` e o
        # afastamento base que deixa o traco fora de QUALQUER trecho da pista.
        # Onde nem ``edge_off`` cabe (dois trechos proximos, como a cunha do
        # grampo de Spa), a faixa volta para a lateral da propria pista
        # (``car_off``). Abaixo de ``edge_off`` (pontas das rampas) a faixa
        # encosta no proprio trecho de proposito, entao nao ha verificacao.
        segs = _track_segments_near(
            screen, [at(d, body_off) for d in dists] + [at(d, car_off) for d in dists],
            body_off + 2.0,
        )

        # A tolerancia cobre o proprio trecho: numa curva suave, o ponto deslocado
        # de ``edge_off`` pela normal do vertice fica uma fracao de px mais perto
        # da polilinha, e sem ela a faixa mergulhava no asfalto (Jeddah).
        def fits(d: float, off: float) -> bool:
            return _min_dist_to_segments(at(d, off), segs) >= edge_off - 0.5

        feasible = []
        for d, b in zip(dists, base):
            if b <= edge_off or fits(d, b):
                feasible.append(b)
            elif not fits(d, edge_off):
                feasible.append(car_off)
            else:
                lo, hi = edge_off, b  # lo cabe, hi nao: busca binaria
                for _ in range(10):
                    mid = (lo + hi) / 2.0
                    if fits(d, mid):
                        lo = mid
                    else:
                        hi = mid
                feasible.append(lo)
        # O deficit (quanto foi preciso recolher) e dilatado e suavizado ao
        # longo de uma rampa, para a faixa recolher aos poucos em vez de dobrar.
        # Sem deficit, o perfil base fica exatamente como era.
        deficit = [b - f for b, f in zip(base, feasible)]
        k = n_ramp
        dilated = [
            max(deficit[max(0, i - k) : i + k + 1]) for i in range(len(deficit))
        ]
        smoothed = [
            sum(dilated[max(0, i - k) : i + k + 1])
            / len(dilated[max(0, i - k) : i + k + 1])
            for i in range(len(dilated))
        ]
        # O recolhimento suavizado nunca leva a faixa para baixo do asfalto onde
        # a borda ainda cabe: so mergulha nos pontos em que nao ha espaco.
        offs = [
            max(car_off, b - s, min(edge_off, f))
            for b, s, f in zip(base, smoothed, feasible)
        ]
        offs[0], offs[-1] = car_off, car_off
        self._pit_hidden = sum(
            f < edge_off <= b for f, b in zip(feasible, base)
        ) / len(base)
        # Por dentro de curvas fechadas a paralela forma lacos; corte-os.
        pit_screen = [
            p for p, _ in _remove_loops([(at(d, o), d) for d, o in zip(dists, offs)])
        ]
        # O carro segue exatamente a faixa desenhada: ela nasce no lateral em que
        # o carro chega (ver ``pit_screen`` acima), entao nao ha vao a pular.
        car_screen = pit_screen
        self._pit_car_screen = car_screen

        # Reparametriza as distancias do carro pelo comprimento de arco do
        # caminho do CARRO, reescalado para o ``length_m`` do motor
        # (``pit_distance_m`` vai de 0 a length_m), para ``_pit_pos_at``.
        arc = [0.0]
        for a, b in zip(car_screen, car_screen[1:]):
            arc.append(arc[-1] + ((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5)
        total = arc[-1] or 1.0
        engine_len = self._pit_length_m or total
        self._pit_distances = [s / total * engine_len for s in arc]

        return pit_screen

    def _projected(self) -> list[tuple[float, float]]:
        """Projete a geometria normalizada no tamanho atual da janela."""

        # Caixa horizontal da pista: comeca a uma folga da classificacao (sem ela, as
        # bordas da faixa na extremidade esquerda sao cortadas pelo recorte) e termina
        # na margem direita.
        box_left = self._standings_width + _TRACK_FIT_PAD
        box_right = DESIGN_WIDTH - MARGIN
        usable_w = max(1.0, box_right - box_left)
        # A pista cabe na faixa de recorte (_track_band), que encolhe quando ha
        # avisos no topo. Assim nada que for desenhado fica fora da area visivel.
        band_bottom, band_top = self._track_band()
        usable_h = max(1.0, band_top - band_bottom - 2 * _TRACK_FIT_PAD)
        if usable_w / usable_h > self._aspect:
            draw_h = usable_h
            draw_w = draw_h * self._aspect
        else:
            draw_w = usable_w
            draw_h = draw_w / self._aspect
        off_x = box_left + (usable_w - draw_w) / 2
        off_y = band_bottom + _TRACK_FIT_PAD + (usable_h - draw_h) / 2
        screen = [(off_x + ux * draw_w, off_y + uy * draw_h) for ux, uy in self._unit]
        if self._is_2d:
            # A geometria normalizada tem eixos escalados de modo independente.
            # A normal só é perpendicular no espaço projetado da janela.
            self._normals = _unit_normals(screen)
            if getattr(self, "_floor_key", None) != (off_x, off_y, draw_w, draw_h):
                self._floor_key = (off_x, off_y, draw_w, draw_h)
                self._lane_floor = _lane_floor_px(
                    screen,
                    self._lap_length,
                    self._cum,
                    getattr(self, "_space_2d", {}).get("width_m", _REFERENCE_WIDTH_M),
                )
        if self._pit_unit and self._is_2d:
            # O traçado dos boxes so depende do layout pre-zoom; e caro (curva
            # paralela, lacos, afastamento), entao fica em cache por layout.
            key = (off_x, off_y, draw_w, draw_h)
            if getattr(self, "_pit_cache_key", None) != key:
                self._pit_cache_key = key
                self._pit_pre = self._fit_pit_screen(
                    screen, off_x, off_y, draw_w, draw_h
                )
            self._pit_screen = self._pit_pre
            self._pit_car_screen = self._pit_pre
        else:
            self._pit_screen = [
                (off_x + ux * draw_w, off_y + uy * draw_h) for ux, uy in self._pit_unit
            ]
            self._pit_car_screen = self._pit_screen
        # Caixa sem zoom (limita o arrasto), depois o zoom e o deslocamento na pista
        # e no pit lane. Carros e faixa usam esta mesma geometria, entao acompanham.
        xs = [point[0] for point in screen]
        ys = [point[1] for point in screen]
        self._base_bbox = (min(xs), max(xs), min(ys), max(ys))
        screen = self._apply_zoom(screen)
        self._pit_screen = self._apply_zoom(self._pit_screen)
        self._pit_car_screen = self._apply_zoom(self._pit_car_screen)
        return screen

    # -- zoom e arrasto da pista ----------------------------------------------------

    def _track_band(self) -> tuple[float, float]:
        """(y minimo, y maximo) em px onde a pista pode aparecer.

        A faixa comeca acima da barra de botoes e termina abaixo do quadro de
        informacoes. Cada aviso do topo ocupa ``_NOTICE_LINE`` px abaixo dele,
        entao com avisos a faixa encolhe para nao cobri-los.
        """

        top = _NOTICE_TOP - len(self._notice_texts) * _NOTICE_LINE
        return 60.0, float(top)

    def _zoom_center(self) -> tuple[float, float]:
        """Centro da area da pista: o zoom por teclado cresce a partir dele."""

        bottom, top = self._track_band()
        return (self._standings_width + DESIGN_WIDTH) / 2, (bottom + top) / 2

    def _apply_zoom(self, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        if self._zoom == _ZOOM_MIN and self._pan == (0.0, 0.0):
            return points
        cx, cy = self._zoom_center()
        px, py = self._pan
        zoom = self._zoom
        return [
            (cx + (x - cx) * zoom + px, cy + (y - cy) * zoom + py) for x, y in points
        ]

    def _clamp_pan(self, pan: tuple[float, float], zoom: float) -> tuple[float, float]:
        cx, cy = self._zoom_center()
        min_x, max_x, min_y, max_y = self._base_bbox
        # Meia largura maxima da faixa, ja com zoom, mais uma folga para o carro.
        margin = self._lane_px_limits()[1] / 2 + 8
        band_bottom, band_top = self._track_band()
        return (
            _clamp_axis(
                pan[0], cx, zoom, min_x, max_x,
                self._standings_width, DESIGN_WIDTH, margin,
            ),
            _clamp_axis(
                pan[1], cy, zoom, min_y, max_y, band_bottom, band_top, margin
            ),
        )

    def _zoom_at(self, factor: float, anchor_x: float, anchor_y: float) -> None:
        """Multiplica o zoom por ``factor`` mantendo sob o ponteiro o ponto da pista."""

        new_zoom = min(_ZOOM_MAX, max(_ZOOM_MIN, self._zoom * factor))
        if new_zoom == self._zoom:
            return
        cx, cy = self._zoom_center()
        old = self._zoom
        px, py = self._pan
        # Ponto da pista (antes do zoom) que esta sob o ponteiro.
        qx = cx + (anchor_x - cx - px) / old
        qy = cy + (anchor_y - cy - py) / old
        pan = (
            anchor_x - cx - (qx - cx) * new_zoom,
            anchor_y - cy - (qy - cy) * new_zoom,
        )
        self._zoom = new_zoom
        self._pan = (0.0, 0.0) if new_zoom == _ZOOM_MIN else self._clamp_pan(pan, new_zoom)

    def _lane_px_limits(self) -> tuple[float, float]:
        """Largura minima e maxima da faixa em pixels, acompanhando o zoom."""

        return self._lane_floor * self._zoom, _TRACK_LANE_MAX_PX * self._zoom

    def _clip_to_track_area(self, active: bool) -> None:
        """Recorta a pista a sua area, para o zoom nao invadir a classificacao,
        a barra de botoes nem os avisos do topo."""

        if not active:
            self.window.ctx.scissor = None
            return
        # O retangulo de design vira unidades da janela (fit.to_window). O setter
        # ``ctx.scissor`` do Arcade ja multiplica pelo fator do monitor; fazer isso
        # aqui tambem deslocava o recorte da pista em telas acima de 100%.
        fit = self._canvas_fit()
        bottom, top = self._track_band()
        left_win, bottom_win = fit.to_window(self._standings_width, bottom)
        right_win, top_win = fit.to_window(DESIGN_WIDTH, top)
        x0 = max(0, int(left_win))
        y0 = max(0, int(bottom_win))
        x1 = max(0, int(right_win))
        y1 = max(0, int(top_win))
        self.window.ctx.scissor = (x0, y0, max(0, x1 - x0), max(0, y1 - y0))

    def _current_lap(self) -> int:
        return self._playback.current_lap(self._elapsed)

    def _current_rain(self) -> str:
        lap = self._current_lap()
        for segment in self._weather:
            if segment["from_lap"] <= lap <= segment["to_lap"]:
                return segment["rain"]
        return "dry"

    def on_update(self, dt: float) -> None:
        self._drain_save_results()
        # Enquanto a corrida roda, puxa os eventos pendentes do backend (chunks,
        # fim de etapa, fim do plano). Vale para a view ao vivo e tambem para a
        # reproducao de uma etapa ja concluida: a tela de carregamento nao recebe
        # mais ``on_update``, e as proximas etapas precisam continuar sendo drenadas.
        # Quando a fila esta vazia, a chamada nao faz nada.
        if self._live_poll is not None:
            self._live_poll()
        if self._paused:
            return
        # Resultado completo ja chegou (``finish_stage``/``finish_run``) e o playback ao vivo
        # alcancou a borda calculada: aplica o ``history`` automaticamente. Sem
        # isso, o fim do ao vivo ficaria so com dados da trajetoria (sem OUT,
        # ordem de chegada errada, sem L&C). A borda, no fim, coincide com o fim
        # da corrida, entao a transicao cai num instante em que o relogio ja
        # estava parado -- nao ha engasgo no meio do playback.
        if (
            self._live
            and self._pending_full_race is not None
            and self._elapsed >= self._playback.live_edge_ms - 1e-6
        ):
            self._ensure_full_applied()
        step = dt * BASE_PLAYBACK_SPEED * self._speed * self._direction
        # No modo ao vivo o teto do relogio e a BORDA do que ja foi calculado,
        # nao o fim da corrida (que ainda nao existe): ao alcanca-la o playback
        # para e espera o proximo chunk (pausa e espera, decisao de projeto).
        ceiling = (
            self._playback.live_edge_ms if self._playback.is_live else self._race_len_ms
        )
        self._elapsed = max(0.0, min(self._elapsed + step, ceiling))

    def apply_live_chunk(self, chunk: Mapping[str, Sequence]) -> None:
        """Anexe uma fatia de trajetoria recebida do backend (modo ao vivo).

        Estende o ``RacePlayback`` e atualiza o teto do relogio; a reproducao
        ja em curso passa a poder avancar ate a nova borda no proximo quadro.
        """

        # Estado da pista por tick (chave reservada): acumula no dict ``race``
        # que o painel de clima le, para agua/temperatura/borracha/umidade
        # variarem ao vivo. O playback ignora essa chave.
        weather = chunk.get("__track_conditions__")
        if weather:
            series = self._race.setdefault("track_conditions_live", [])
            series.extend(weather)
        # Controle de prova e paradas acumulados: o motor manda o acumulado a
        # cada chunk. Grava no dict ``race`` TODAS as fontes que o feed le
        # (bandeiras por volta, eventos, contatos E paradas de box) e reconstroi
        # o feed, para os logs aparecerem completos ao vivo -- iguais ao final.
        race_control = chunk.get("__race_control__")
        pit_events = chunk.get("__pit_events__")
        if race_control is not None or pit_events is not None:
            if race_control:
                self._race["race_control_by_lap"] = race_control.get(
                    "race_control_by_lap", []
                )
                self._race["race_control_events"] = race_control.get(
                    "race_control_events", []
                )
                self._race["contact_events_2d"] = race_control.get(
                    "contact_events_2d", []
                )
                self._race["retirement_log"] = race_control.get("retirement_log", [])
                for key in (
                    "race_control_timeline",
                    "safety_car_2d",
                    "yellow_zones",
                ):
                    self._race[key] = race_control.get(key, [])
            if pit_events is not None:
                # As entradas "Box: ..." do feed vem de ``pit_stop_events``.
                self._race["pit_stop_events"] = list(pit_events)
            self._feed = RaceControlFeed(
                self._race,
                {car.driver_id: car.name for car in self._playback.cars},
            )
        self._playback.extend_live(chunk)
        self._race_len_ms = self._playback.duration_ms

    def set_live_progress(self, lap: int, total: int) -> None:
        """Atualize o contador de voltas ja calculadas (eventos ``progress``)."""

        self._live_progress = (int(lap), int(total))

    def _build_speed_lookups(self) -> None:
        """Monte, por piloto, a conversao volta->distancia e o perfil de km/h.

        Chamado no ``__init__`` e de novo em ``_ensure_full_applied``, quando o
        resultado completo pode trazer carros que o 1o chunk ao vivo nao tinha.
        """

        per_driver = self._race.get("speed_profiles") or {}
        self._time_to_dist = {}
        self._speed_lookup = {}
        for car in self._playback.cars:
            profile = per_driver.get(car.driver_id, self._track_physical)
            self._time_to_dist[car.driver_id] = _build_time_to_distance(
                self._cum, profile
            )
            self._speed_lookup[car.driver_id] = _build_speed_lookup(profile)

    def finish_stage(self, race: dict) -> None:
        """A etapa desta view terminou enquanto a view ainda a mostrava ao vivo.

        A corrida completa da etapa (``race``, vinda do backend) vira a reproducao
        da view, sem esperar o plano inteiro. A montagem do ``history`` congela o
        laco por um instante, mas acontece uma vez, no fim da etapa. Os resultados
        continuam indisponiveis ate ``finish_run``.
        """

        if not self._live:
            return
        self._pending_full_race = race
        self._ensure_full_applied()

    def finish_run(self, outcome: LaunchOutcome, tournament: TournamentSession) -> None:
        """O plano inteiro terminou: libera "Resultados" com o torneio completo.

        ``tournament`` e montado uma vez pela tela de carregamento e dividido com
        todas as views da corrida. Libera o botao sem montar nada. Se a view ainda
        estiver ao vivo (a etapa nao chegou a terminar antes do fim do plano, o
        que o backend nao faz), guarda a corrida completa da etapa para
        ``_ensure_full_applied``. Chamadas repetidas nao fazem nada.
        """

        if self._run_tournament is not None:
            return
        self._run_tournament = tournament
        self._results_available = True
        if self._live:
            self._pending_full_race = outcome.races[self._stage_index - 1].race

    def _ensure_full_applied(self) -> None:
        """Monte e aplique o ``history`` completo, sob demanda.

        Chamado por "Resultados"/"Pular pro fim", por "Salvar"/"Proxima etapa" e
        pelo ``on_update`` quando o relogio alcanca o fim. Roda a montagem na
        hora. Idempotente: so monta uma vez (``_live`` vira False ao aplicar).
        """

        race = self._pending_full_race
        if race is None or not self._live:
            return
        full_cars = self._playback.build_full_cars(race)
        elapsed_before = self._elapsed
        self._playback.apply_full_cars(full_cars, race)
        self._live = False
        self._race = race
        # Carros novos no resultado completo (ausentes do 1o chunk) precisam dos
        # lookups de distancia/velocidade; recalcula para todos.
        self._build_speed_lookups()
        self._color_by_driver = _driver_colors(race, self._playback.cars)
        # Trajetoria completa e geometria da pista no modo completo (ao vivo so
        # havia os chunks acumulados no dict ``race``).
        self._trajectories = race.get("trajectories_2d") or self._trajectories
        self._space_2d = race.get("track_space_2d") or self._space_2d
        self._is_2d = bool(self._trajectories and self._space_2d)
        self._feed = RaceControlFeed(
            race, {car.driver_id: car.name for car in self._playback.cars}
        )
        self._weather = _weather_segments(race) or self._weather
        self._race_len_ms = self._playback.duration_ms
        # Volta inicial da sessao da etapa agora que o torneio existe.
        session = (
            self._tournament.stage(self._stage_index).planned.session
            if self._tournament is not None
            else None
        )
        self._start_lap = 1 if session is None else session.first_lap
        self._elapsed = min(elapsed_before, self._race_len_ms)
        self._show_fuel = self._playback.has_fuel or self._show_fuel
        self._standings_width = (
            FUEL_STANDINGS_WIDTH if self._show_fuel else STANDINGS_WIDTH
        )
        self._fuel_scale_kg = _fuel_scale_kg(self._playback) or self._fuel_scale_kg
        self._show_breakdown = self._playback.has_speed_breakdown

    def _notices_text(self) -> tuple[str, ...]:
        """Textos dos avisos atuais (para recriar a view final com os mesmos)."""

        return tuple(t.text for t in self._notice_texts)

    @staticmethod
    def _in_rect(x, y, rect) -> bool:
        left, bottom, width, height = rect
        return left <= x <= left + width and bottom <= y <= bottom + height

    def on_mouse_motion(self, x, y, dx, dy) -> None:
        x, y = self._logical_pointer(x, y)
        self._abort_hover = self._abort_available() and self._in_rect(
            x, y, self._abort_rect()
        )
        self._switch_hover = self._saveable and self._in_rect(x, y, self._switch_rect())
        self._end_hover = self._in_rect(x, y, self._end_rect())
        self._results_hover = self._in_rect(x, y, self._results_rect())
        self._back_hover = self._list_view is not None and self._in_rect(
            x, y, self._next_rect()
        )
        self._next_hover = self._next_visible() and self._in_rect(
            x, y, self._next_rect()
        )
        self._prev_hover = self._has_previous() and self._in_rect(x, y, self._prev_rect())

    def on_mouse_press(self, x, y, button, modifiers) -> None:
        x, y = self._logical_pointer(x, y)
        # Abortar: cancela o backend e volta a configuracao, sem esperar a corrida
        # inteira. Vale enquanto o plano nao terminou (ver ``_abort_available``).
        if self._abort_available() and self._in_rect(x, y, self._abort_rect()):
            self._on_abort_live()
            return
        # As setas de etapa valem tambem durante o calculo: trocam de etapa pelo
        # navegador (ao vivo ou reproducao). Fora do navegador, sao as do torneio.
        if self._has_previous() and self._in_rect(x, y, self._prev_rect()):
            self._ensure_full_applied()
            self._open_previous()
            return
        if self._next_visible() and self._in_rect(x, y, self._next_rect()):
            self._ensure_full_applied()
            self._open_next()
            return
        # Os botoes da barra inferior valem quando ha resultado: fora do modo ao
        # vivo, ou ao vivo apos o ``done`` (``_results_available``). Resultados e
        # "Pular pro fim" montam o history sob demanda (``_ensure_full_applied``)
        # -- o instante de processamento cai aqui, numa transicao que o usuario
        # iniciou, em vez de congelar o meio do playback. Selecao de pilotos e
        # paineis de decomposicao valem sempre.
        if not self._live or self._results_available:
            if self._list_view is not None and self._in_rect(x, y, self._next_rect()):
                self.window.show_view(self._list_view)
                return
            if self._saveable and self._in_rect(x, y, self._switch_rect()):
                self._ensure_full_applied()
                self._save_race()
                return
            if self._results_available and self._in_rect(x, y, self._results_rect()):
                self._ensure_full_applied()
                self._open_results()
                return
            if self._in_rect(x, y, self._end_rect()):
                self._ensure_full_applied()
                self._elapsed = self._race_len_ms
                self._paused = True
                self._direction = 1
                return
        if self._show_breakdown and self._press_breakdown(x, y):
            return
        if button == arcade.MOUSE_BUTTON_LEFT and self._start_standings_drag(x, y):
            return
        # Clique na area da pista com zoom aplicado inicia o arrasto.
        if self._zoom > _ZOOM_MIN and x > self._standings_width:
            self._track_drag = (x, y)

    def _press_breakdown(self, x: float, y: float) -> bool:
        """Trate o clique nos paineis e na tabela; devolve se consumiu o clique.

        Ordem: botao de fechar e faixa de titulo dos paineis (do topo para o
        fundo, respeitando a sobreposicao), depois as linhas da tabela (toggle).
        """

        # Paineis do topo para o fundo (fim da lista = topo).
        for panel in reversed(self._breakdown_panels):
            if self._in_rect(x, y, self._panel_close_rect(panel)):
                self._breakdown_panels.remove(panel)
                return True
            if self._in_rect(x, y, self._panel_title_rect(panel)):
                # Traz para frente e inicia o arraste pela faixa de titulo.
                self._breakdown_panels.remove(panel)
                self._breakdown_panels.append(panel)
                self._dragging_panel = panel
                self._drag_offset = (x - panel.x, y - panel.y)
                return True
            if self._in_rect(x, y, self._panel_body_rect(panel)):
                # Clicar no corpo so traz para frente, sem arrastar.
                self._breakdown_panels.remove(panel)
                self._breakdown_panels.append(panel)
                return True

        for driver_id, rect in self._standing_row_rects:
            if self._in_rect(x, y, rect):
                self._toggle_panel(driver_id)
                return True
        return False

    def _toggle_panel(self, driver_id: str) -> None:
        """Abre o painel do piloto, ou fecha se ja estiver aberto."""

        for panel in self._breakdown_panels:
            if panel.driver_id == driver_id:
                self._breakdown_panels.remove(panel)
                return
        # Cascata a partir do canto inferior direito, sempre dentro da janela.
        max_x = max(0.0, DESIGN_WIDTH - _PANEL_W)
        max_y = max(0.0, DESIGN_HEIGHT - _PANEL_H)
        # Coluna esquerda, onde ficam a classificacao e as mensagens: o primeiro
        # painel nasce embaixo e os seguintes sobem a cada abertura, sem sair da
        # janela. Cobrir a classificacao e a pista de fundo e aceito.
        slot = len(self._breakdown_panels)
        # Encostado na borda direita do espaco da classificacao, perto da pista.
        x = max(0.0, min(self._standings_width - _PANEL_W - _PANEL_RIGHT_GAP, max_x))
        y = min(_PANEL_BOTTOM + slot * _PANEL_STEP, max_y)
        self._breakdown_panels.append(_BreakdownPanel(driver_id, x, y))

    def on_mouse_drag(self, x, y, dx, dy, buttons, modifiers) -> None:
        x, y = self._logical_pointer(x, y)
        if self._standing_drag is not None:
            self._drag_standings(y)
            return
        # dx e dy chegam em unidades da janela; o arrasto da pista usa design.
        scale = self._canvas_fit().scale
        dx, dy = dx / scale, dy / scale
        panel = self._dragging_panel
        if panel is None:
            if self._track_drag is not None and self._zoom > _ZOOM_MIN:
                px, py = self._pan
                self._pan = self._clamp_pan((px + dx, py + dy), self._zoom)
            return
        ox, oy = self._drag_offset
        # Mantem o painel dentro do canvas, pela faixa de titulo.
        panel.x = max(0.0, min(x - ox, DESIGN_WIDTH - _PANEL_W))
        panel.y = max(0.0, min(y - oy, DESIGN_HEIGHT - _PANEL_H))

    def on_mouse_release(self, x, y, button, modifiers) -> None:
        self._dragging_panel = None
        self._track_drag = None
        self._standing_drag = None

    def on_key_press(self, symbol: int, modifiers: int) -> None:
        if symbol in (arcade.key.EQUAL, arcade.key.NUM_ADD):
            self._zoom_at(_ZOOM_STEP, *self._zoom_center())
            return
        if symbol in (arcade.key.MINUS, arcade.key.NUM_SUBTRACT):
            self._zoom_at(1 / _ZOOM_STEP, *self._zoom_center())
            return
        if symbol == arcade.key.SPACE:
            self._paused = not self._paused
        elif symbol == arcade.key.LEFT:
            self._direction = -1
            self._paused = False
        elif symbol == arcade.key.RIGHT:
            self._direction = 1
            self._paused = False
        elif symbol == arcade.key.UP:
            self._speed *= SPEED_FACTOR
        elif symbol == arcade.key.DOWN:
            self._speed = max(MIN_SPEED, self._speed / SPEED_FACTOR)
        elif symbol == arcade.key.R:
            self._elapsed = self._playback.lap_start_ms(self._start_lap)
            self._direction = 1
        elif symbol == arcade.key.M:
            self._open_saved_list()

    def _save_race(self) -> None:
        """Grava esta corrida (a exibida, nao o torneio), com nome padrao do backend."""

        if not self._saveable or self._saving:
            return
        self._saving = True
        self._save_message.text = "Salvando corrida…"
        self._save_message.color = _SAVE_OK_COLOR
        race = self._race
        results = self._save_results

        def run() -> None:
            try:
                meta = save_race(race)
            except (RuntimeError, OSError, ValueError) as error:
                results.put(("error", str(error)))
            else:
                results.put(("saved", str(meta.get("name", ""))))

        Thread(target=run, name="save-race", daemon=True).start()

    def _drain_save_results(self) -> None:
        while True:
            try:
                kind, text = self._save_results.get_nowait()
            except Empty:
                return
            self._saving = False
            if kind == "saved":
                self._save_message.text = f"Corrida salva como “{text}”."
                self._save_message.color = _SAVE_OK_COLOR
            else:
                self._save_message.text = f"Não foi possível salvar: {text}"
                self._save_message.color = _SAVE_ERROR_COLOR

    def _open_saved_list(self) -> None:
        """Corridas e torneios salvos; voltar retorna a esta corrida."""

        from frontend.arcade.saved_tournaments_view import SavedTournamentsView

        self.window.show_view(SavedTournamentsView(return_view=self))

    def _pos_at(self, screen, distance_m: float):
        d = distance_m % self._lap_length
        i = max(0, min(bisect_right(self._cum, d) - 1, len(self._cum) - 2))
        d0, d1 = self._cum[i], self._cum[i + 1]
        (x0, y0), (x1, y1) = screen[i], screen[i + 1]
        f = (d - d0) / (d1 - d0) if d1 > d0 else 0.0
        return (x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)

    def _spatial_at(self, driver_id: str, t_ms: float):
        """``(distance_m, lateral_m, speed_kmh)`` interpolados da trajetoria 2D.

        Os quatro primeiros campos são tempo, distância, lateral e velocidade.
        Trajetórias novas incluem a distância nos boxes no quinto campo.
        ``None`` quando o carro nao tem trajetoria (corrida nao-2D). Antes do
        primeiro e depois do ultimo ponto, vale a borda (grid de largada /
        chegada ou abandono).
        """

        point = self._playback.car(driver_id).spatial_at(t_ms)
        if point is None:
            return None
        return point.distance_m, point.lateral_m, point.speed_kmh

    def _pit_pos_at(self, distance_m: float):
        """Posição e normal no caminho aberto dos boxes recebido por HTTP."""

        i = max(
            1,
            min(
                bisect_right(self._pit_distances, distance_m),
                len(self._pit_distances) - 1,
            ),
        )
        d0, d1 = self._pit_distances[i - 1], self._pit_distances[i]
        # Caminho do CARRO (nasce no lateral real dele), nao a faixa desenhada.
        x0, y0 = self._pit_car_screen[i - 1]
        x1, y1 = self._pit_car_screen[i]
        # Pontas repetidas (mesma distância) não têm trecho: usa o próprio ponto.
        f = max(0.0, min(1.0, (distance_m - d0) / (d1 - d0))) if d1 > d0 else 0.0
        length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5 or 1.0
        return x0 + f * (x1 - x0), y0 + f * (y1 - y0), -(y1 - y0) / length, (x1 - x0) / length

    def _lane_scale_px(self, screen) -> float:
        """Metros laterais -> pixels, pela escala do desenho projetado atual.

        Converte o deslocamento lateral do motor (metros) para pixels usando a
        mesma razao perimetro-em-px / perimetro-em-metros do traçado desenhado,
        de modo que a faixa acompanhe o zoom da janela.
        """

        perimeter_px = sum(
            (
                (screen[i + 1][0] - screen[i][0]) ** 2
                + (screen[i + 1][1] - screen[i][1]) ** 2
            )
            ** 0.5
            for i in range(len(screen) - 1)
        )
        lap_m = self._space_2d.get("lap_length_m") or self._lap_length or 1.0
        return perimeter_px / lap_m

    def _lateral_scale(self, lane_px: float, lane_min_px: float) -> float:
        """Fator que leva a lateral física do carro para o asfalto DESENHADO.

        O asfalto é desenhado com piso de legibilidade (``lane_min_px``): numa
        pista longa ele fica ~2,6x mais largo que o físico. Sem este fator, o
        carro encostado na borda útil aparecia a um terço da meia-largura
        desenhada, como se estivesse no meio da pista. É só apresentação: o
        motor continua em metros físicos. ``lane_px`` e ``lane_min_px`` devem
        estar na mesma escala (ambos pré-zoom ou ambos pós-zoom); a razão não
        depende do zoom.
        """

        physical_px = self._space_2d.get("width_m", 12.0) * lane_px
        if physical_px <= 0:
            return 1.0
        return max(lane_min_px, physical_px) / physical_px

    def _space_pos_at(self, screen, lane_px: float, distance_m: float, lateral_m: float):
        """``(x, y)`` de tela a ``distance_m`` com deslocamento ``lateral_m``.

        Interpola o ponto da centerline e a normal projetada, e aplica o offset
        lateral em pixels. E a versao de tela de ``TrackSpace.position``.
        """

        d = distance_m % self._lap_length
        i = max(0, min(bisect_right(self._cum, d) - 1, len(self._cum) - 2))
        d0, d1 = self._cum[i], self._cum[i + 1]
        (x0, y0), (x1, y1) = screen[i], screen[i + 1]
        f = (d - d0) / (d1 - d0) if d1 > d0 else 0.0
        cx, cy = x0 + (x1 - x0) * f, y0 + (y1 - y0) * f
        (nx0, ny0), (nx1, ny1) = self._normals[i], self._normals[i + 1]
        nx, ny = nx0 + (nx1 - nx0) * f, ny0 + (ny1 - ny0) * f
        nlen = (nx * nx + ny * ny) ** 0.5 or 1.0
        offset = lateral_m * lane_px
        return (cx + nx / nlen * offset, cy + ny / nlen * offset, nx / nlen, ny / nlen)

    def _draw_cars(self, screen) -> None:
        """Desenho legado: circulo sobre a linha de centro (motor detalhado).

        Carros que abandonaram nao sao desenhados; os demais param na linha de
        chegada. O RacePlayback decide a volta e a fracao dela; o perfil fisico
        converte a fracao em distancia (reta rapida, curva lenta) e em km/h.
        """

        self._speed_kmh = {}
        for driver_id, laps in self._playback.on_track(self._elapsed):
            whole = int(laps)
            fraction = laps - whole
            to_dist = self._time_to_dist[driver_id]
            dist = whole * self._lap_length + to_dist(fraction)
            lookup = self._speed_lookup[driver_id]
            if lookup is not None:
                self._speed_kmh[driver_id] = lookup(dist)
            x, y = self._pos_at(screen, dist)
            self._car_anchors[driver_id] = (x, y)
            arcade.draw_circle_filled(
                x, y, CAR_RADIUS, self._color_by_driver[driver_id]
            )

    def _ensure_lane_geometry(self, screen, track_color) -> None:
        """Monte a faixa num ShapeElementList, recriando so quando preciso.

        A faixa (asfalto como triangle strip + duas bordas) so muda com zoom,
        arrasto ou cor da bandeira. Ela e montada em unidades de design, entao o
        redimensionamento da janela nao a invalida. Enquanto a chave de cache nao
        muda, o batch ja na GPU e reaproveitado.
        """

        # Zoom e deslocamento mudam a geometria da faixa; sem eles na chave, a pista
        # e a escala dos carros (_lane_px) ficariam presas no tamanho do primeiro quadro.
        key = (
            DESIGN_WIDTH,
            DESIGN_HEIGHT,
            tuple(track_color),
            self._zoom,
            self._pan,
        )
        if self._lane_cache_key == key and self._lane_shapes is not None:
            return
        lane_px = self._lane_scale_px(screen)
        half_px = self._track_half_px(screen)
        # Anel sem o ponto final repetido, subdividido para curvas suaves.
        ring = len(screen) - 1 if screen[0] == screen[-1] else len(screen)
        ratios = [
            self._width_ratio(self._cum[i] if self._cum else 0.0) for i in range(ring)
        ]
        centers, ratios = _subdivide_closed(screen[:ring], ratios)
        halves = [half_px * ratio for ratio in ratios]
        normals = _unit_normals([*centers, centers[0]])
        asphalt = (26, 28, 32, 255)
        edge = (*track_color[:3], 255)

        left = _edge_polyline(centers, normals, halves, 1.0)
        right = _edge_polyline(centers, normals, halves, -1.0)
        points: list[tuple[float, float]] = []
        for i in range(len(centers)):
            j = (i + 1) % len(centers)
            a, b, c, d = left[i], right[i], left[j], right[j]
            points.extend((a, b, c, b, d, c))
        colors = [asphalt] * len(points)
        # As bordas vem depois do asfalto, no mesmo buffer porque o
        # ``ShapeElementList`` nao garante a ordem entre formas diferentes.
        for side in (left, right):
            stroke = _closed_stroke(side, _TRACK_EDGE_LINE_PX)
            points.extend(stroke)
            colors.extend([edge] * len(stroke))
        shapes = arcade.shape_list.ShapeElementList()
        shapes.append(
            arcade.shape_list.create_triangles_filled_with_colors(points, colors)
        )
        self._lane_shapes = shapes
        self._lane_px = lane_px
        self._lane_cache_key = key

    def _draw_track_2d(self, screen, track_color) -> None:
        """Pista como faixa com largura, desenhada em batch pela GPU.

        A geometria vai para um ShapeElementList criado uma vez
        (``_ensure_lane_geometry``) e so e recriada ao redimensionar ou trocar a
        cor da bandeira; o desenho por frame e so um ``draw()`` em batch.
        """

        self._ensure_lane_geometry(screen, track_color)
        assert self._lane_shapes is not None
        self._lane_shapes.draw()

    def _draw_start_finish_line(self, screen) -> None:
        """Linha de chegada no ponto de distancia zero: onde cada volta comeca.

        Atravessa a faixa, perpendicular ao sentido do traçado. Na vista 2D a
        largura segue a faixa desenhada (mesma conta de ``_ensure_lane_geometry``).
        """

        if len(screen) < 2:
            return
        (x0, y0), (x1, y1) = screen[0], screen[1]
        dx, dy = x1 - x0, y1 - y0
        length = (dx * dx + dy * dy) ** 0.5
        if length == 0:
            return
        nx, ny = -dy / length, dx / length
        if self._is_2d:
            # Largura fisica, com piso de legibilidade (ver _track_half_px).
            lane_width = self._space_2d.get("width_m", 12.0) * self._lane_px
            lane_min, _ = self._lane_px_limits()
            visible = max(lane_min, lane_width)
            half = visible / 2.0 + 2.0
        else:
            half = 8.0
        arcade.draw_line(
            x0 - nx * half,
            y0 - ny * half,
            x0 + nx * half,
            y0 + ny * half,
            _START_LINE_COLOR,
            _START_LINE_WIDTH,
        )

    def _draw_cars_2d(self, screen) -> None:
        """Carro como retangulo orientado (hitbox) na posicao espacial real.

        Posicao longitudinal e lateral vem da trajetoria 2D exportada pelo
        motor, nao do tempo de volta: assim o grid de largada escalonado, a
        largada parada e os carros lado a lado aparecem como na fisica. O
        retangulo tem o tamanho fisico do carro, alinhado a tangente da pista.
        """

        lane_px = self._lane_px
        length_m = self._space_2d.get("car_length_m", 5.0)
        width_m = self._space_2d.get("car_width_m", 2.0)
        half_len, half_wid = _car_half_size_px(length_m, width_m, lane_px)
        # Lateral na escala do asfalto desenhado (ver ``_lateral_scale``).
        lateral_scale = self._lateral_scale(lane_px, self._lane_px_limits()[0])
        self._speed_kmh = {}
        for driver_id, laps in self._playback.on_track(self._elapsed):
            spatial = self._spatial_at(driver_id, self._elapsed)
            if spatial is None:
                whole = int(laps)
                to_dist = self._time_to_dist[driver_id]
                dist = whole * self._lap_length + to_dist(laps - whole)
                lateral = 0.0
                self._speed_kmh[driver_id] = (
                    lookup(dist) if (lookup := self._speed_lookup[driver_id]) else 0.0
                )
            else:
                dist, lateral, speed_kmh = spatial
                # Velocidade vem da propria trajetoria do motor (campo exportado),
                # para refletir a largada parada e o ritmo real por instante.
                self._speed_kmh[driver_id] = speed_kmh
            point = self._playback.car(driver_id).spatial_at(self._elapsed)
            if (
                point is not None
                and point.pit_distance_m is not None
                and self._pit_screen
            ):
                # O carro nos boxes segue o caminho dos boxes (``_pit_pos_at``).
                # NAO inventamos o movimento de entrada no frontend: o motor ja
                # desloca o carro para o lado dos boxes NOS 60 m antes da entrada
                # (``target_lateral_m = entry_side * usable * 0.75``, com avanco
                # longitudinal real), e a trajetoria exportada carrega esse
                # ``lateral_m``. Os quadros de pista ja desenham esse movimento;
                # aqui so seguimos o caminho. A conexao e suave porque o caminho
                # COMECA/TERMINA nesse mesmo lateral do motor (``car_off`` em
                # ``_build_pit_screen``).
                x, y, nx, ny = self._pit_pos_at(point.pit_distance_m)
                if self._pit_service_m is not None:
                    weight = _pit_bay_weight(
                        point.pit_distance_m,
                        self._pit_service_m,
                        self._speed_kmh[driver_id],
                    )
                    if weight > 0.0:
                        # A vaga fica do lado oposto a pista; ao longo da
                        # faixa, cada equipe tem a sua.
                        cx, cy, _, _ = self._space_pos_at(screen, lane_px, dist, 0.0)
                        side = 1.0 if (x - cx) * nx + (y - cy) * ny >= 0 else -1.0
                        out = side * weight * 2.6 * half_wid
                        along = weight * self._pit_bay_slot(driver_id) * 2.4 * half_len
                        x, y = x + nx * out - ny * along, y + ny * out + nx * along
            else:
                x, y, nx, ny = self._space_pos_at(
                    screen, lane_px, dist, lateral * lateral_scale
                )
            self._car_anchors[driver_id] = (x, y)
            # Tangente = perpendicular da normal; orienta o retangulo na pista.
            tx, ty = -ny, nx
            corners = [
                (x + tx * half_len + nx * half_wid, y + ty * half_len + ny * half_wid),
                (x + tx * half_len - nx * half_wid, y + ty * half_len - ny * half_wid),
                (x - tx * half_len - nx * half_wid, y - ty * half_len - ny * half_wid),
                (x - tx * half_len + nx * half_wid, y - ty * half_len + ny * half_wid),
            ]
            color = self._color_by_driver[driver_id]
            # Retangulo: dispensa a triangulacao em Python a cada quadro.
            fill_convex(corners, color)
            if half_wid >= 1.5:
                arcade.draw_polygon_outline(corners, (12, 14, 18), 1.0)

    def _pit_bay_slot(self, driver_id: str) -> float:
        """Posicao da vaga da equipe, centrada no ponto de servico."""

        def team(car) -> str:
            return car.team_name or car.driver_id

        teams = sorted({team(car) for car in self._playback.cars})
        return teams.index(team(self._playback.car(driver_id))) - (len(teams) - 1) / 2

    def _draw_yellow_zones(self, screen) -> None:
        """Faixa e bordas amarelas no trecho de cada zona vigente no instante.

        O preenchimento existe porque a borda normal da pista ja e amarelada.
        """

        t_ms = self._elapsed
        lane_px = self._lane_scale_px(screen)
        if not lane_px:
            return
        for zone in self._race.get("yellow_zones") or ():
            end = zone.get("end_ms")
            if t_ms < zone["start_ms"] or (end is not None and t_ms >= end):
                continue
            half_m = self._track_half_px(screen) / lane_px
            steps = 40
            edges = []
            for side in (-1.0, 1.0):
                points = []
                for k in range(steps + 1):
                    d = zone["start_ring_m"] + zone["length_m"] * k / steps
                    lateral = side * half_m * self._width_ratio(d)
                    points.append(
                        self._space_pos_at(screen, lane_px, d, lateral)[:2]
                    )
                edges.append(points)
            # Um quadrilatero por passo: a faixa inteira nao e um poligono convexo.
            right, left = edges
            for k in range(steps):
                arcade.draw_polygon_filled(
                    (right[k], right[k + 1], left[k + 1], left[k]), (255, 214, 0, 90)
                )
            for points in edges:
                arcade.draw_line_strip(points, (255, 214, 0), 3.0)

    def _draw_safety_car(self, screen) -> None:
        """Safety car: carro claro com giroflex ambar, fora da classificacao."""

        position = safety_car_position(
            self._race.get("safety_car_2d") or (), self._elapsed, self._lap_length
        )
        if position is None:
            return
        distance, pit_distance, lateral = position
        space = self._space_2d
        half_len, half_wid = _car_half_size_px(
            space.get("car_length_m", 5.0),
            space.get("car_width_m", 2.0),
            self._lane_px,
        )
        if pit_distance is not None and self._pit_screen:
            x, y, nx, ny = self._pit_pos_at(pit_distance)
        elif distance is not None:
            # Mesma escala lateral dos carros: a faixa dos boxes do motor cai
            # na ponta do caminho dos boxes desenhado (``car_off``).
            lane_px = self._lane_px
            scale = self._lateral_scale(lane_px, self._lane_px_limits()[0])
            x, y, nx, ny = self._space_pos_at(
                screen, lane_px, distance, lateral * scale
            )
        else:
            return
        tx, ty = -ny, nx
        corners = [
            (x + tx * half_len * a + nx * half_wid * b,
             y + ty * half_len * a + ny * half_wid * b)
            for a, b in ((1, 1), (1, -1), (-1, -1), (-1, 1))
        ]
        fill_convex(corners, (240, 242, 246))
        arcade.draw_polygon_outline(corners, (12, 14, 18), 1.0)
        # Pisca duas vezes por segundo no tempo da corrida.
        if int(self._elapsed / 250) % 2 == 0:
            arcade.draw_circle_filled(x, y, max(2.0, half_wid * 0.8), (255, 176, 0))
        text = getattr(self, "_safety_car_text", None)
        if text is None:
            text = self._safety_car_text = arcade.Text(
                "SC", 0, 0, (255, 176, 0), 10, bold=True, anchor_x="center"
            )
        self._draw_label(text, x, y + max(half_len, half_wid) + 4)

    def _driver_surname(self, driver_id: str) -> str:
        name = self._playback.car(driver_id).name
        return name.split()[-1].upper() if name else driver_id

    def _balloon_text(self, driver_id: str) -> arcade.Text:
        """Texto do balao: sobrenome e velocidade atual, reaproveitando o mesmo objeto."""

        text = self._balloon_texts.get(driver_id)
        if text is None:
            text = arcade.Text(
                "", 0, 0, PRIMARY_TEXT_COLOR, 9, bold=True, anchor_y="center"
            )
            self._balloon_texts[driver_id] = text
        speed = self._speed_kmh.get(driver_id)
        speed_part = "" if speed is None else f"  {speed:.0f} km/h"
        text.text = f"{self._driver_surname(driver_id)}{speed_part}"
        return text

    def _draw_balloons(self) -> None:
        """Balao com sobrenome e velocidade sobre cada carro com painel aberto.

        A ancora e a mesma posicao que desenhou o carro neste quadro, entao o balao
        acompanha o movimento. Carro fora da pista (ou abandonado) nao tem ancora,
        e o balao nao aparece.
        """

        if not self._show_breakdown:
            return
        width = DESIGN_WIDTH
        for panel in self._breakdown_panels:
            anchor = self._car_anchors.get(panel.driver_id)
            if anchor is None:
                continue
            x, y = anchor
            text = self._balloon_text(panel.driver_id)
            box_w = self._label_width(text) + 14
            # O balao fica sempre dentro da janela; a ponta continua no carro.
            left = min(max(x - box_w / 2, 4.0), width - box_w - 4.0)
            bottom = y + 16
            tip_x = min(max(x, left + 8), left + box_w - 8)
            color = self._color_by_driver[panel.driver_id]
            arcade.draw_polygon_filled(
                [(tip_x - 5, bottom), (tip_x + 5, bottom), (x, y + 8)], _BALLOON_BG
            )
            draw_rounded_panel(
                left, bottom, box_w, _BALLOON_H, _BALLOON_RADIUS, _BALLOON_BG, color
            )
            self._draw_label(text, left + 7, bottom + _BALLOON_H / 2)

    def on_draw(self) -> None:
        """Desenha o quadro no canvas de design.

        Formas e pista ficam na camera de design, que escala tudo uniformemente.
        Textos passam por _draw_label, que os desenha na camera padrao, para
        continuarem nitidos.
        """

        # Limpa a janela inteira, inclusive as sobras fora do quadro 16:9.
        self.clear(color=MENU_BACKGROUND_COLOR)
        self._car_anchors = {}
        width, height = DESIGN_WIDTH, DESIGN_HEIGHT
        screen = self._projected()

        with self._canvas_camera().activate():
            self._draw_header()

            status = self._feed.status_at(self._current_lap(), self._elapsed)
            track_color = (
                _TRACK_TINT.get(status.status, TRACK_EDGE_COLOR)
                if status
                else TRACK_EDGE_COLOR
            )
            self._clip_to_track_area(True)
            if self._is_2d:
                # A pit lane e desenhada ANTES do asfalto: o trecho em que ela
                # encosta na pista (pontas das rampas, onde o carro deixa ou
                # volta a faixa lateral) fica coberto pelo asfalto, e a faixa
                # aparece nascendo da borda. Sem isso, carros correndo na faixa
                # lateral pareciam passar por cima da pit lane. O traçado e a
                # fisica nao mudam; so a ordem de pintura. ``_ensure_lane_geometry``
                # vem antes para ``_lane_px`` ja estar atualizado neste quadro.
                self._ensure_lane_geometry(screen, track_color)
                if self._pit_screen:
                    # Espessura via ``_pit_lane_stroke_px``: a mesma que
                    # ``_build_pit_screen`` usa para manter a faixa fora da pista.
                    arcade.draw_line_strip(
                        self._pit_screen,
                        (190, 146, 52),
                        _pit_lane_stroke_px(self._lane_px),
                    )
                    arcade.draw_line_strip(
                        self._pit_screen, (64, 68, 74), max(3.0, 3.0 * self._lane_px)
                    )
                    if self._pit_service_m is not None:
                        sx, sy, _, _ = self._pit_pos_at(self._pit_service_m)
                        arcade.draw_circle_filled(sx, sy, 3, (245, 197, 66))
                self._draw_track_2d(screen, track_color)
                self._draw_start_finish_line(screen)
                self._draw_yellow_zones(screen)
                self._draw_cars_2d(screen)
                self._draw_safety_car(screen)
            else:
                arcade.draw_line_strip([*screen, screen[0]], track_color, 2)
                self._draw_start_finish_line(screen)
                self._draw_cars(screen)
            self._clip_to_track_area(False)

            self._draw_track_info()
            for i, notice in enumerate(self._notice_texts):
                self._draw_label(notice, width - 20, _NOTICE_TOP - i * _NOTICE_LINE)

            if self._paused:
                state = "PAUSADO"
            else:
                state = "<< voltando" if self._direction < 0 else "rodando"
            self._hud.text = (
                f"volta {self._current_lap()}/{self._total_laps}   "
                f"{self._speed:g}x   {state}"
            )
            self._draw_label(self._hud, 20, 34)
            self._draw_label(self._help, 20, 17)
            self._draw_balloons()
            # No modo ao vivo nao ha classificacao/bandeiras (dependem do
            # resultado completo); a tela mostra so os carros correndo e um
            # aviso de que a corrida ainda esta sendo calculada. Os botoes que
            # dependem do fim tambem ficam ocultos ate ``finish_run``.
            # A tela ao vivo e a MESMA do resultado final: classificacao, HUD,
            # clima e bandeiras sao desenhados normalmente. As colunas que
            # dependem do resultado completo (intervalo, pneu, combustivel)
            # aparecem vazias ate o ``done`` chegar por ``finish_run``, mas
            # posicao, nome e velocidade ja vem da trajetoria. O aviso de que a
            # corrida ainda e calculada fica no rodape.
            self._draw_standings(height)
            self._draw_race_control(status, width, height)
            # Os painéis vêm depois das mensagens para o feed não os atravessar.
            if self._show_breakdown:
                for panel in self._breakdown_panels:
                    self._draw_breakdown_panel(panel)
            # Abortar vale em toda etapa enquanto a corrida inteira nao terminou
            # (ao vivo ou replay); fica antes do bloco ao vivo, que retorna cedo.
            if self._abort_available():
                self._draw_button(
                    self._abort_rect(), self._abort_text, self._abort_hover
                )
            if self._live:
                # Os botoes do fim ficam DESABILITADOS enquanto a corrida e
                # calculada; quando o resultado chega (``_results_available``)
                # passam a valer, com a mesma posicao -- nada se desloca. O
                # contador mostra o progresso enquanto o calculo nao termina.
                disabled = not self._results_available
                if disabled:
                    done_laps, total_laps = self._live_progress
                    if total_laps:
                        self._live_hint.text = (
                            f"Calculando… {done_laps}/{total_laps} voltas simuladas"
                        )
                    else:
                        self._live_hint.text = "Calculando a corrida…"
                    # Abaixo do quadro de informações e depois dos avisos.
                    self._draw_label(
                        self._live_hint,
                        width - 20,
                        _NOTICE_TOP - len(self._notice_texts) * _NOTICE_LINE,
                    )
                if self._saveable:
                    self._draw_button(
                        self._switch_rect(),
                        self._switch_text,
                        self._switch_hover and not disabled,
                        disabled=disabled,
                    )
                self._draw_button(
                    self._end_rect(),
                    self._end_text,
                    self._end_hover and not disabled,
                    disabled=disabled,
                )
                if self._results_text is not None:
                    self._draw_button(
                        self._results_rect(),
                        self._results_text,
                        self._results_hover and not disabled,
                        primary=True,
                        disabled=disabled,
                    )
                self._draw_stage_arrows()
                return
            if self._saveable:
                self._draw_button(
                    self._switch_rect(), self._switch_text, self._switch_hover
                )
                if self._save_message.text:
                    save_left, save_bottom, save_w, save_h = self._switch_rect()
                    self._draw_label(
                        self._save_message,
                        save_left + save_w,
                        save_bottom + save_h + 6,
                    )
            self._draw_stage_arrows()
            self._draw_button(self._end_rect(), self._end_text, self._end_hover)
            # Com navegador, "Resultados" fica apagado ate ``finish_run``. Nas demais
            # views ``_results_available`` e verdadeiro e o desenho nao muda.
            self._draw_button(
                self._results_rect(),
                self._results_text,
                self._results_hover and self._results_available,
                primary=True,
                disabled=not self._results_available,
            )

    def _draw_header(self) -> None:
        """Faixa do topo com o logo e o título, no padrão das telas de menu."""

        height = DESIGN_HEIGHT - _HEADER_BOTTOM
        arcade.draw_lbwh_rectangle_filled(
            0, _HEADER_BOTTOM, DESIGN_WIDTH, height, _HEADER_BG
        )
        draw_backdrop(_HEADER_BOTTOM)
        arcade.draw_line(
            0, _HEADER_BOTTOM, DESIGN_WIDTH, _HEADER_BOTTOM, (*ACCENT_COLOR, 150), 1
        )
        middle = _HEADER_BOTTOM + height / 2
        draw_sharp_image(_LOGO_PATH, 24, middle - 11, 47, 22)
        arcade.draw_line(
            86, middle - 14, 86, middle + 14, (*ACCENT_COLOR, 190), 1.5
        )
        self._title.text = self._circuit
        self._draw_label(self._title, 100, middle)

    def _track_info_items(self) -> list[tuple[str, str, tuple]]:
        """(ícone, texto, cor) de cada condição mostrada no quadro da pista."""

        rain = self._current_rain()
        label, color = _RAIN_LABEL.get(rain, (rain, PRIMARY_TEXT_COLOR))
        items = [("sun" if rain == "dry" else "rain", label, color)]
        condition = track_condition_label(
            self._race, self._current_lap(), self._elapsed
        )
        for part in condition.split(" · ") if condition else ():
            name = part.split(" ")[0]
            items.append(
                (
                    _INFO_ICONS.get(name, "gauge"),
                    part[:1].upper() + part[1:],
                    PRIMARY_TEXT_COLOR,
                )
            )
        return items

    def _draw_track_info(self) -> None:
        """Quadro das condições da pista, alinhado à direita sob o cabeçalho."""

        items = self._track_info_items()
        widths = []
        for text, (_, value, color) in zip(self._info_texts, items):
            text.text = value
            text.color = color
            widths.append(self._label_width(text))
        # 12 de margem, 20 por ícone e 18 entre um item e o próximo.
        total = 24 + sum(widths) + 20 * len(widths) + 18 * (len(widths) - 1)
        left = _INFO_RIGHT - total
        outline = rounded_points(left, _INFO_BOTTOM, total, _INFO_HEIGHT, 8)
        fill_convex(outline, _CARD_BG)
        arcade.draw_polygon_outline(outline, PANEL_BORDER_COLOR, 1)
        x, middle = left + 12, _INFO_BOTTOM + _INFO_HEIGHT / 2
        for text, (icon, _, _), width in zip(self._info_texts, items, widths):
            draw_icon(icon, x + 7, middle, (150, 200, 255))
            self._draw_label(text, x + 20, middle)
            x += 20 + width + 18

    def _draw_stage_arrows(self) -> None:
        """Setas "<" e ">" nas posicoes da barra; a posicao fica vazia quando oculta.

        Sem torneio nem navegador, a posicao da proxima etapa vira "Voltar a lista"
        nas corridas salvas abertas da lista.
        """

        if self._has_previous():
            self._draw_button(self._prev_rect(), self._prev_text, self._prev_hover)
        if self._next_visible():
            self._draw_button(self._next_rect(), self._next_text, self._next_hover)
        elif self._list_view is not None:
            self._draw_button(self._next_rect(), self._back_text, self._back_hover)

    def _draw_button(
        self, rect, text, hover, primary: bool = False, disabled: bool = False
    ) -> None:
        left, bottom, width, height = rect
        if disabled:
            # Desabilitado (modo ao vivo): fundo apagado, sem realce de hover.
            color = _DISABLED_BG
        elif primary:
            color = _PRIMARY_HOVER if hover else _PRIMARY_BG
        else:
            color = _ROW_HOVER if hover else _SWITCH_BG
        fill_convex(rounded_points(left, bottom, width, height, _BAR_RADIUS), color)
        # Ajuste em unidades de design (minimo e tamanho base sao do canvas). O
        # tamanho resultante vai para _draw_label como o tamanho de design do rotulo.
        fit_button_text(text, width - 14, 11)
        original = text.color
        if disabled:
            text.color = _DISABLED_TEXT
        self._draw_label(
            text, left + width / 2, bottom + height / 2, base_size=text.font_size
        )
        if disabled:
            text.color = original

    #: Ordem fixa dos fatores no painel: cada um ocupa sempre o mesmo slot, para
    #: a leitura em tempo real nao "dancar" quando um valor muda.
    _BREAKDOWN_ORDER = (
        "corner",
        "transient",
        "tyre",
        "fuel",
        "weather",
        "race_control",
    )

    def _breakdown_fraction(self, breakdown, key: str) -> float:
        if key == "corner":
            return breakdown.corner
        if key == "transient":
            return breakdown.transient
        return breakdown.penalties.get(key, 0.0)

    def _panel_title_rect(self, panel) -> tuple:
        """Faixa de titulo (arrastar) no topo do painel."""

        return (panel.x, panel.y + _PANEL_H - _PANEL_TITLE_H, _PANEL_W, _PANEL_TITLE_H)

    def _panel_close_rect(self, panel) -> tuple:
        """Botao de fechar, no canto superior direito."""

        pad = (_PANEL_TITLE_H - _PANEL_CLOSE) / 2
        return (
            panel.x + _PANEL_W - _PANEL_CLOSE - pad,
            panel.y + _PANEL_H - _PANEL_TITLE_H + pad,
            _PANEL_CLOSE,
            _PANEL_CLOSE,
        )

    def _panel_body_rect(self, panel) -> tuple:
        return (panel.x, panel.y, _PANEL_W, _PANEL_H)

    def _draw_breakdown_panel(self, panel) -> None:
        """Desenhe o painel flutuante de um piloto: titulo, fechar e as barras.

        A velocidade efetiva aparece no titulo. Abaixo, cada fator ocupa um
        slot fixo: os que reduzem a velocidade empilham na barra "tira"; os que
        a aumentam (pneu novo, inercia) na barra "da". O comprimento de cada
        fatia e a fracao de ``v_max``, entao os numeros sao "% da velocidade
        maxima", nao "% da perda". Carro parado nao tem velocidade para
        decompor e mostra so o aviso. Reusa os mesmos ``arcade.Text`` movendo-os
        por painel, ja que o desenho e imediato.
        """

        did = panel.driver_id
        name = self._playback.car(did).name
        # Moldura e faixa de titulo.
        arcade.draw_lbwh_rectangle_filled(panel.x, panel.y, _PANEL_W, _PANEL_H, _PANEL_BG)
        arcade.draw_lbwh_rectangle_outline(
            panel.x, panel.y, _PANEL_W, _PANEL_H, _PANEL_BORDER, 1
        )
        tl, tb, tw, th = self._panel_title_rect(panel)
        arcade.draw_lbwh_rectangle_filled(tl, tb, tw, th, _PANEL_BORDER)
        cl, cb, cw, ch = self._panel_close_rect(panel)
        arcade.draw_lbwh_rectangle_outline(cl, cb, cw, ch, PRIMARY_TEXT_COLOR, 1)
        self._draw_label(self._breakdown_close_x, cl + cw / 2, cb + ch / 2)

        breakdown = self._playback.speed_breakdown_at(did, self._elapsed)
        title = self._breakdown_title
        title_x = panel.x + 8
        title_y = tb + th / 2
        # O titulo termina antes do botao de fechar (com uma folga).
        avail = cl - 6 - title_x
        if breakdown is None or breakdown.speed_kmh < 1.0:
            self._fit_breakdown_title(
                title, name[:20], avail, lambda n: f"{n} · parado"
            )
            self._draw_label(title, title_x, title_y)
            return
        pct = breakdown.effective * 100.0
        self._fit_breakdown_title(
            title,
            name[:16],
            avail,
            lambda n: f"{n}  {breakdown.speed_kmh:.0f} km/h · {pct:.0f}%",
        )
        self._draw_label(title, title_x, title_y)

        bar_w = _PANEL_W - 16
        bar_h = 10.0
        left = panel.x + 7
        takes_y = panel.y + _PANEL_H - _PANEL_TITLE_H - 5 - bar_h
        gives_y = takes_y - bar_h - 2
        self._draw_breakdown_bar(breakdown, left, takes_y, bar_w, bar_h, positive=True)
        self._draw_breakdown_bar(breakdown, left, gives_y, bar_w, bar_h, positive=False)

        col_w = bar_w / 2
        row_h = 10.5
        for i, key in enumerate(self._BREAKDOWN_ORDER):
            fraction = self._breakdown_fraction(breakdown, key)
            label, value = self._breakdown_legend[key]
            color = (
                _BREAKDOWN_EFFECTIVE_COLOR
                if fraction < 0
                else self._breakdown_slice_color(key)
            )
            col = i % 2
            rown = i // 2
            x0 = left + col * col_w
            y = gives_y - 11 - rown * row_h
            label.text = _BREAKDOWN_LABELS[key]
            label.color = color
            self._draw_label(label, x0, y)
            value.text = f"{-fraction * 100:+.1f}%"
            value.color = color
            self._draw_label(value, x0 + col_w - 8, y)

        # Linhas ocupadas pela legenda em duas colunas (a ultima pode ter um so).
        legend_rows = (len(self._BREAKDOWN_ORDER) + 1) // 2
        self._draw_breakdown_context(
            panel, did, left, gives_y - 11 - legend_rows * row_h, breakdown=breakdown
        )

    def _fit_breakdown_title(self, title, name: str, avail: float, build) -> None:
        """Escreve o titulo do painel dentro de ``avail`` unidades de design.

        Primeiro reduz a fonte (ate 8 pt). Se ainda nao couber, encurta o nome
        com reticencias. Medimos a largura real, porque a fonte varia entre
        maquinas.
        """

        self._apply_label_size(title, _BREAKDOWN_TITLE_PT)
        title.text = build(name)
        width = self._label_width(title)
        if width > avail:
            self._apply_label_size(
                title,
                max(_BREAKDOWN_TITLE_MIN_PT, _BREAKDOWN_TITLE_PT * avail / width),
            )
        size = len(name)
        while self._label_width(title) > avail and size > 1:
            size -= 1
            title.text = build(name[:size] + "…")

    def _compared_values(self, did: str) -> dict[str, float]:
        """Valores numéricos do painel que podem ser comparados entre pilotos."""

        values: dict[str, float | None] = {
            "velocidade base": self._playback.driver_v_max_kmh(did),
            "aceleração base": self._playback.driver_a_max_ms2(did),
        }
        attrs = self._playback.driver_attributes(did)
        if attrs is not None:
            values["ritmo"] = attrs.get("pace_offset_pct", 0.0)
            values["compostura"] = attrs.get("composure", 1.0)
            values["agressividade"] = attrs.get("aggression", 1.0)
            values["gestão de pneu"] = attrs.get("tyre_management_factor", 1.0)
        return {key: value for key, value in values.items() if value is not None}

    def _attribute_extremes(self) -> dict[str, tuple[float, float]]:
        """(melhor, pior) de cada valor fixo entre todos os pilotos da corrida.

        Arredondado na precisão mostrada, para empates visíveis terem a mesma
        cor. Valor igual para todos não destaca ninguém.
        """

        seen: dict[str, list[float]] = {}
        for car in self._playback.cars:
            for key, value in self._compared_values(car.driver_id).items():
                seen.setdefault(key, []).append(round(value, _COMPARED[key][1]))
        extremes = {}
        for key, numbers in seen.items():
            low, high = min(numbers), max(numbers)
            if low != high:
                extremes[key] = (high, low) if _COMPARED[key][0] else (low, high)
        return extremes

    def _draw_breakdown_context(
        self, panel, did, bar_w_left, top_y, breakdown=None
    ) -> None:
        """Seção de contexto: dividida em atributos do piloto e estado do carro."""

        left = panel.x + 8
        right = panel.x + _PANEL_W - 8
        sep_y = top_y - 3
        arcade.draw_line(left, sep_y, right, sep_y, _PANEL_BORDER, 1)

        v_max = self._playback.driver_v_max_kmh(did)
        a_max = self._playback.driver_a_max_ms2(did)
        attrs = self._playback.driver_attributes(did)
        car = self._playback.car(did)
        spatial = car.spatial_at(self._elapsed) if car else None
        tyre_state = car.tyre_at(self._elapsed) if car else None

        extremes = self._attribute_extremes()

        def mark(label: str, value: float | None) -> tuple:
            """Verde no melhor da corrida, vermelho no pior, branco no resto."""

            bounds = extremes.get(label)
            if bounds is None or value is None:
                return PRIMARY_TEXT_COLOR
            shown = round(value, _COMPARED[label][1])
            if shown == bounds[0]:
                return _GAINED_COLOR
            if shown == bounds[1]:
                return _LOST_COLOR
            return PRIMARY_TEXT_COLOR

        values = self._compared_values(did)
        pilot_rows = []
        if attrs is not None:
            pilot_rows.append(("ritmo", f"{attrs.get('pace_offset_pct', 0.0):+.2f}%"))
            pilot_rows.append(("compostura", f"{attrs.get('composure', 1.0):.2f}"))
            pilot_rows.append(("agressividade", f"{attrs.get('aggression', 1.0):.2f}"))
            pilot_rows.append(("gestão de pneu", f"{attrs.get('tyre_management_factor', 1.0):.2f}"))
        else:
            pilot_rows.append(("atributos de piloto", "indisponíveis"))

        car_rows = []
        if v_max is not None:
            car_rows.append(("velocidade base", f"{v_max:.0f} km/h"))
        if a_max is not None:
            car_rows.append(("aceleração base", f"{a_max:.1f} m/s²"))
        if tyre_state is not None and tyre_state.compound:
            car_rows.append(("pneu atual", tyre_state.compound))
        if spatial is not None and spatial.tyre_wear_laps is not None:
            car_rows.append(("desgaste do pneu", f"{spatial.tyre_wear_laps:.2f} v eq."))
        if breakdown is not None and breakdown.grip_factor is not None:
            car_rows.append(("aderência", f"{breakdown.grip_factor * 100:.1f}%"))
        if spatial is not None and spatial.fuel_kg is not None:
            car_rows.append(("combustível", f"{spatial.fuel_kg:.1f} kg"))

        cur_y = sep_y - 7
        if len(self._breakdown_section_headers) > 0:
            h1 = self._breakdown_section_headers[0]
            h1.text = "ATRIBUTOS DO PILOTO"
            self._draw_label(h1, left, cur_y)

        text_idx = 0
        cur_y -= 10
        for lbl, val in pilot_rows:
            if text_idx < len(self._breakdown_context):
                label, value = self._breakdown_context[text_idx]
                label.text = lbl
                self._draw_label(label, left, cur_y)
                value.text = val
                value.color = mark(lbl, values.get(lbl))
                self._draw_label(value, right, cur_y)
                text_idx += 1
            cur_y -= 9.5

        cur_y -= 2
        arcade.draw_line(left, cur_y, right, cur_y, _PANEL_BORDER, 1)
        cur_y -= 7

        if len(self._breakdown_section_headers) > 1:
            h2 = self._breakdown_section_headers[1]
            h2.text = "ESTADO DO CARRO"
            self._draw_label(h2, left, cur_y)

        cur_y -= 10
        for lbl, val in car_rows:
            if text_idx < len(self._breakdown_context):
                label, value = self._breakdown_context[text_idx]
                label.text = lbl
                self._draw_label(label, left, cur_y)
                value.text = val
                value.color = mark(lbl, values.get(lbl))
                self._draw_label(value, right, cur_y)
                text_idx += 1
            cur_y -= 9.5

    @staticmethod
    def _breakdown_slice_color(key: str) -> tuple:
        if key == "corner":
            return _BREAKDOWN_CORNER_COLOR
        if key == "transient":
            return _BREAKDOWN_TRANSIENT_COLOR
        return _BREAKDOWN_FACTOR_COLORS[key]

    def _draw_breakdown_bar(
        self, breakdown, left: float, y: float, bar_w: float, bar_h: float, *, positive: bool
    ) -> None:
        """Empilha numa barra os fatores do sinal pedido (tira vs da velocidade).

        ``positive=True`` desenha o que reduz a velocidade (fracao positiva);
        ``positive=False`` o que a aumenta (fracao negativa), em modulo. A
        escala e a mesma (fracao de ``v_max``), entao as duas barras sao
        comparaveis lado a lado.
        """

        cursor = left
        for key in self._BREAKDOWN_ORDER:
            fraction = self._breakdown_fraction(breakdown, key)
            take = fraction if positive else -fraction
            if take <= 0.0:
                continue
            seg_w = take * bar_w
            color = (
                self._breakdown_slice_color(key)
                if positive
                else _BREAKDOWN_EFFECTIVE_COLOR
            )
            arcade.draw_lbwh_rectangle_filled(cursor, y, seg_w, bar_h, color)
            cursor += seg_w
        arcade.draw_lbwh_rectangle_outline(left, y, bar_w, bar_h, _HEADER_COLOR, 1)

    def _draw_standings_scrollbar(
        self, top: float, line_h: float, visible: int, total: int, start: int
    ) -> None:
        """Barra de rolagem a esquerda da classificacao; so aparece se ela nao couber.

        O cursor vai do topo ao fim da faixa de linhas visiveis e acompanha
        ``start``, a primeira posicao mostrada.
        """

        metrics = self._standings_bar_metrics(top, line_h, visible, total)
        if metrics is None:
            return
        rail_top, rail_h, thumb_h, travel, max_start = metrics
        rail_bottom = rail_top - rail_h
        thumb_top = rail_top - travel * min(start, max_start) / max_start
        arcade.draw_lbwh_rectangle_filled(
            _STANDINGS_RAIL_X, rail_bottom, _STANDINGS_RAIL_W, rail_h, (30, 35, 45)
        )
        arcade.draw_lbwh_rectangle_filled(
            _STANDINGS_RAIL_X, thumb_top - thumb_h, _STANDINGS_RAIL_W, thumb_h, (111, 127, 148)
        )

    def _standings_visible(self, top: float, line_h: float) -> int:
        """Posicoes que cabem entre ``top`` e a margem acima do feed, no maximo 20."""

        fits = int((top - _STANDINGS_BOTTOM) // line_h) + 1
        return max(1, min(_STANDINGS_MAX_VISIBLE, fits))

    @staticmethod
    def _standings_bar_metrics(
        top: float, line_h: float, visible: int, total: int
    ) -> tuple[float, float, float, float, int] | None:
        """Barra da classificacao: (topo do trilho, altura do trilho, altura do cursor,
        curso do cursor, primeira posicao maxima). None quando todas as posicoes cabem.

        O desenho e o arrasto usam esta conta, para o cursor seguir o ponteiro.
        """

        if total <= visible:
            return None
        rail_top = top + line_h / 2
        rail_h = visible * line_h
        thumb_h = max(20.0, rail_h * visible / total)
        return rail_top, rail_h, thumb_h, rail_h - thumb_h, total - visible

    def _standings_bar_now(self) -> tuple[float, float, float, float, int] | None:
        """Barra da classificacao no estado atual, com os mesmos argumentos de
        ``_draw_standings``."""

        top, line_h = _STANDINGS_TOP, _STANDINGS_LINE
        total = len(self._playback.standings(self._elapsed))
        visible = self._standings_visible(top, line_h)
        return self._standings_bar_metrics(top, line_h, visible, total)

    def _start_standings_drag(self, x: float, y: float) -> bool:
        """Inicia o arrasto se o clique cair no trilho da classificacao (design)."""

        metrics = self._standings_bar_now()
        if metrics is None:
            return False
        rail_top, rail_h = metrics[0], metrics[1]
        rail_bottom = rail_top - rail_h
        # Faixa de clique com 4 px de folga em cada lado do trilho.
        if not (
            _STANDINGS_RAIL_X - 4 <= x <= _STANDINGS_RAIL_X + _STANDINGS_RAIL_W + 4
            and rail_bottom <= y <= rail_top
        ):
            return False
        self._standing_drag = (y, min(self._standing_scroll, metrics[4]))
        return True

    def _drag_standings(self, y: float) -> None:
        """Move a primeira posicao visivel conforme o ponteiro (y em design)."""

        if self._standing_drag is None:
            return
        metrics = self._standings_bar_now()
        if metrics is None or metrics[3] <= 0:
            return
        travel, max_start = metrics[3], metrics[4]
        start, start_scroll = self._standing_drag
        # Arrastar o cursor para baixo (y decrescendo) rola a classificacao para baixo.
        position = round(start_scroll - (y - start) * max_start / travel)
        self._standing_scroll = min(max(0, position), max_start)

    def on_mouse_scroll(self, x, y, scroll_x, scroll_y) -> None:
        """Roda sobre a classificacao rola uma posicao por passo."""

        x, y = self._logical_pointer(x, y)
        if x > self._standings_width:
            # Roda sobre a pista aplica zoom no ponto sob o ponteiro.
            if scroll_y:
                self._zoom_at(_ZOOM_WHEEL ** scroll_y, x, y)
            return
        total = len(self._playback.standings(self._elapsed))
        visible = self._standings_visible(_STANDINGS_TOP, _STANDINGS_LINE)
        self._standing_scroll = min(
            max(self._standing_scroll - int(scroll_y), 0), max(0, total - visible)
        )

    def _column_x(self, key: str) -> int:
        """Posicao x, a partir da margem da tabela, da coluna ``key``.

        A coluna KM/H depende da largura da tabela: sem combustivel a tabela e
        mais estreita e a pista comeca antes, entao a coluna recua.
        """

        if key == "speed":
            return _SPEED_X_FUEL if self._show_fuel else _SPEED_X_PLAIN
        return _STANDING_COLUMNS[key][1]

    def _draw_standings(self, height: int) -> None:
        """Classificacao ao vivo com pneu, paradas, posicoes ganhas e combustivel.

        O composto e o do ultimo retrato do carro e "VOL" e a volta do piloto
        (nao zera nos boxes); "BOX" marca a volta que termina com parada; quem abandonou mostra a causa. O
        combustivel e interpolado dentro da volta, e "L&C" marca a volta feita
        em lift-and-coast.
        """

        left = 20
        header_y = _STANDINGS_HEADER_Y
        top = _STANDINGS_TOP
        line_h = _STANDINGS_LINE
        for key, text in self._header_texts.items():
            if key in _FUEL_COLUMNS and not self._show_fuel:
                continue
            self._draw_label(text, left + self._column_x(key), header_y)

        standings = self._playback.standings(self._elapsed)
        while len(self._row_texts) < len(standings):
            self._row_texts.append(
                {
                    key: arcade.Text(
                        "",
                        0,
                        0,
                        PRIMARY_TEXT_COLOR,
                        7 if key in ("tyre", "saving") else _ROW_FONT_PT,
                        anchor_x=anchor,
                        anchor_y="center",
                        bold=key in ("tyre", "saving"),
                        batch=self._standings_batch,
                    )
                    for key, (_, _, anchor) in _STANDING_COLUMNS.items()
                }
            )
        self._standing_row_rects = []
        visible = self._standings_visible(top, line_h)
        self._standing_scroll = min(
            self._standing_scroll, max(0, len(standings) - visible)
        )
        start = self._standing_scroll
        for offset, row in enumerate(standings[start : start + visible]):
            texts = self._row_texts[offset]
            y = top - offset * line_h
            car_color = self._color_by_driver.get(row.driver_id, PRIMARY_TEXT_COLOR)
            cells = self._standing_cells(row, car_color)
            # Guarda a faixa clicavel da linha (do topo para baixo) para a
            # selecao do carro do grafico de decomposicao de velocidade.
            rect = (left - 4, y - line_h / 2, self._standings_width - left, line_h)
            self._standing_row_rects.append((row.driver_id, rect))
            # Realca as linhas cujos paineis estao abertos (pode ser varias).
            if self._show_breakdown and any(
                p.driver_id == row.driver_id for p in self._breakdown_panels
            ):
                arcade.draw_lbwh_rectangle_filled(*rect, _SELECTED_ROW_COLOR)
            if self._show_fuel and row.fuel_kg is not None and not row.retired:
                self._draw_fuel_gauge(left, y, row.fuel_kg, row.lift_and_coast)
            for key, text in texts.items():
                value, color = cells.get(key, ("", text.color))
                if key in _FUEL_COLUMNS and not self._show_fuel:
                    value = ""
                # So reatribui o que mudou: cada troca refaz o layout.
                if text.text != value:
                    text.text = value
                if text.color != color:
                    text.color = color
            # Posicoes de design das colunas. Um Text guarda x/y em unidades da
            # janela depois de desenhado, entao o layout le os valores daqui.
            name_x = left + self._column_x("name")
            time_x = left + self._column_x("time")
            self._fit_name_and_time(texts, name_x, time_x)
            for key, (value, color) in cells.items():
                if key in _FUEL_COLUMNS and not self._show_fuel:
                    continue
                x = left + self._column_x(key)
                if key == "tyre" and value:
                    arcade.draw_circle_outline(x, y, _TYRE_RADIUS, color, 2)
                self._apply_label_size(texts[key])
                texts[key].position = self._canvas_fit().to_window(x, y)
        for texts in self._row_texts[len(standings[start : start + visible]) :]:
            for text in texts.values():
                if text.text:
                    text.text = ""
        with self.window.default_camera.activate():
            self._standings_batch.draw()
        self._draw_standings_scrollbar(top, line_h, visible, len(standings), start)

    def _fit_name_and_time(self, texts: dict, name_x: float, time_x: float) -> None:
        """Impede que o intervalo (ou "CONTATO", "BATIDA"...) cubra o nome.

        O nome e alinhado a esquerda, em ``name_x``, e o intervalo, a direita,
        com a borda direita em ``time_x``. Ambos em unidades de design. Medimos a
        largura real dos textos, porque a fonte muda de uma maquina para outra:
        primeiro reduzimos o intervalo ate caber entre o fim do nome e a sua
        coluna; se o nome ainda invadir essa folga, reduzimos o nome. Os tamanhos
        sao restaurados a cada quadro, entao linhas normais continuam em 12 pt.
        """

        name, time = texts["name"], texts["time"]
        self._apply_label_size(name, _ROW_FONT_PT)
        self._apply_label_size(time, _ROW_FONT_PT)
        name_right = name_x + self._label_width(name)
        room_for_time = time_x - (name_right + _ROW_TEXT_GAP)
        time_width = self._label_width(time)
        if time_width > room_for_time > 0:
            self._apply_label_size(
                time, max(_ROW_MIN_FONT_PT, _ROW_FONT_PT * room_for_time / time_width)
            )
            time_width = self._label_width(time)
        time_left = time_x - time_width
        name_width = self._label_width(name)
        if name_right > time_left - _ROW_TEXT_GAP and name_width > 0:
            room_for_name = time_left - _ROW_TEXT_GAP - name_x
            if room_for_name > 0:
                self._apply_label_size(
                    name, max(_ROW_MIN_FONT_PT, _ROW_FONT_PT * room_for_name / name_width)
                )

    def _draw_fuel_gauge(
        self, left: float, y: float, fuel_kg: float, lift_and_coast: bool
    ) -> None:
        """Barra horizontal do tanque, cheia em ``_fuel_scale_kg``."""

        if self._fuel_scale_kg is None:
            return
        offset, gauge_w, gauge_h = _FUEL_GAUGE
        gauge_left = left + offset
        bottom = y - gauge_h / 2
        fraction = max(0.0, min(fuel_kg / self._fuel_scale_kg, 1.0))
        if fraction > 0.0:
            color = _LIFT_COAST_COLOR if lift_and_coast else _FUEL_COLOR
            arcade.draw_lbwh_rectangle_filled(
                gauge_left, bottom, gauge_w * fraction, gauge_h, color
            )
        arcade.draw_lbwh_rectangle_outline(
            gauge_left, bottom, gauge_w, gauge_h, _HEADER_COLOR, 1
        )

    def _standing_cells(self, row, car_color) -> dict[str, tuple[str, tuple]]:
        """Texto e cor de cada coluna de uma linha da classificacao."""

        if row.retired:
            time_text = _RETIREMENT_LABEL.get(row.retirement_cause, "OUT")
        elif row.position == 1:
            leader = self._playback.car(row.driver_id)
            time_text = _format_clock(min(self._elapsed, leader.finish_time_ms))
        elif row.gap_ms is None:
            time_text = "-"
        else:
            time_text = _format_gap(row.gap_ms)

        tyre = row.tyre
        letter, tyre_color = ("", car_color)
        stops_text = ""
        if tyre is not None and not row.retired:
            letter, tyre_color = _COMPOUND_STYLE.get(
                tyre.compound, ("?", _HEADER_COLOR)
            )
            stops_text = str(tyre.stops)

        if row.retired:
            delta = ("", car_color)
        elif row.in_pit:
            delta = ("BOX", _PIT_COLOR)
        elif row.positions_gained is None:
            delta = ("", car_color)
        elif row.positions_gained > 0:
            delta = (f"+{row.positions_gained}", _GAINED_COLOR)
        elif row.positions_gained < 0:
            delta = (str(row.positions_gained), _LOST_COLOR)
        else:
            delta = ("=", _HEADER_COLOR)

        fuel_text = ""
        saving = ("", car_color)
        if row.fuel_kg is not None and not row.retired:
            fuel_text = f"{row.fuel_kg:.1f}"
            if row.lift_and_coast:
                saving = ("L&C", _LIFT_COAST_COLOR)

        speed = self._speed_kmh.get(row.driver_id)
        speed_text = "" if speed is None or row.retired else f"{speed:.0f}"

        code = _team_code(getattr(row, "team_name", ""))
        name_text = f"{row.name[:14]} · {code}" if code else row.name[:18]
        return {
            "position": (str(row.position), car_color),
            "name": (name_text, car_color),
            "time": (time_text, car_color),
            "tyre": (letter, tyre_color),
            "lap": (str(row.lap), car_color),
            "stops": (stops_text, car_color),
            "delta": delta,
            "fuel": (fuel_text, car_color),
            "saving": saving,
            "speed": (speed_text, car_color),
        }

    def _draw_race_control(self, status, width: int, height: int) -> None:
        """Faixa do estado da pista no topo e ultimas mensagens embaixo."""

        if status is not None:
            if status.restart and status.status == "GREEN":
                background, foreground = _RESTART_STYLE
            else:
                background, foreground = _STATUS_STYLE.get(
                    status.status, (_SWITCH_BG, PRIMARY_TEXT_COLOR)
                )
            # A faixa acompanha o texto (com um minimo), em vez de largura fixa.
            # Com largura fixa, ela cobria o inicio da linha de clima (canto
            # superior direito) e o titulo da pista (canto superior esquerdo).
            band_h = 28
            self._status_text.text = status.label
            band_w = max(
                _STATUS_BAND_MIN_W, self._label_width(self._status_text) + 28
            )
            # Dentro do cabeçalho, encostada à direita: não cobre mais nada.
            left = _INFO_RIGHT - band_w
            bottom = (_HEADER_BOTTOM + height - band_h) / 2
            fill_convex(
                rounded_points(left, bottom, band_w, band_h, _BAR_RADIUS), background
            )
            self._status_text.color = foreground
            self._draw_label(
                self._status_text, left + band_w / 2, bottom + band_h / 2
            )

        entries = self._feed.entries_through(self._playback.leader_laps(self._elapsed), self._elapsed)
        recent = entries[-_FEED_LINES:]
        # A mais recente fica embaixo, logo acima do HUD; as antigas sobem.
        for i, entry in enumerate(reversed(recent)):
            text = self._feed_texts[i]
            text.text = f"V{entry.lap:<3} {entry.text}"
            text.color = _FEED_TINT.get(entry.status, _FEED_COLOR)
            self._draw_label(text, 20, _FEED_BOTTOM + i * _FEED_LINE)


def _format_clock(ms: float) -> str:
    total_seconds = ms / 1000.0
    minutes = int(total_seconds // 60)
    seconds = total_seconds - minutes * 60
    return f"{minutes}:{seconds:06.3f}"


def _format_gap(ms: float) -> str:
    return f"+{ms / 1000.0:.3f}"


# Codigos curtos das equipes conhecidas; o resto cai no fallback generico.
# So abreviam a exibicao compacta da classificacao; o nome completo aparece no
# painel de decomposicao de cada carro.
_TEAM_CODES = {
    "Red Bull": "RBR",
    "McLaren": "MCL",
    "Ferrari": "FER",
    "Mercedes": "MER",
    "Aston Martin": "AST",
    "Alpine F1 Team": "ALP",
    "RB F1 Team": "RB",
    "Haas F1 Team": "HAA",
    "Williams": "WIL",
    "Sauber": "SAU",
}


def _team_code(team_name: str) -> str:
    """Abrevie o nome da equipe para a classificacao compacta.

    Usa o codigo conhecido quando existe; senao, as tres primeiras letras da
    primeira palavra em maiusculas. Vazio continua vazio (corridas salvas antes
    de a equipe ser exposta).
    """

    team_name = (team_name or "").strip()
    if not team_name:
        return ""
    if team_name in _TEAM_CODES:
        return _TEAM_CODES[team_name]
    return team_name.split()[0][:3].upper()


def _fuel_scale_kg(playback: RacePlayback) -> float | None:
    """Massa que enche o medidor: o teto regulamentar ou, sem ele, a maior
    carga de largada. ``None`` quando nao ha escala positiva para desenhar.
    """

    if playback.max_fuel_kg is not None:
        return playback.max_fuel_kg
    largest = max(
        (car.fuel_states[0].kg for car in playback.cars if car.fuel_states),
        default=0.0,
    )
    return largest if largest > 0.0 else None


def _weather_segments(race: dict) -> list[dict]:
    setup = race.get("setup") if isinstance(race, dict) else None
    segments = setup.get("weather") if isinstance(setup, dict) else None
    return segments if isinstance(segments, list) else []


def _race_title(race: dict, track: dict) -> str:
    """Nome da pista quando o modelo a conhece; senao, o ID do circuito.

    A geometria nao traz nome. ``track_reference`` traz o nome do circuito
    calibrado, mas, para pistas fora do modelo, ele descreve o circuito de
    reserva ("mediana do campo"), e ai o ID e mais honesto.
    """

    reference = race.get("track_reference") if isinstance(race, dict) else None
    circuit_id = str(track["circuit_id"])
    if isinstance(reference, dict) and reference.get("model_track_id") == circuit_id:
        name = reference.get("model_track_name")
        if name:
            return str(name)
    return circuit_id


def _race_circuit_id(race: dict) -> str | None:
    setup = race.get("setup") if isinstance(race, dict) else None
    track_id = setup.get("track_id") if isinstance(setup, dict) else None
    return track_id or None


def show(saved_id: str | None = None) -> None:
    window = arcade.Window(SCREEN_WIDTH, SCREEN_HEIGHT, "Simulação", resizable=True)
    if saved_id:
        try:
            window.show_view(_load_race_view(saved_id))
        except (
            urllib.error.HTTPError,
            urllib.error.URLError,
            RuntimeError,
            ValueError,
        ) as error:
            raise SystemExit(f"não foi possível abrir a corrida: {error}") from error
    else:
        from frontend.arcade.saved_tournaments_view import SavedTournamentsView

        window.show_view(SavedTournamentsView())
    arcade.run()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Visualiza corridas simuladas salvas.")
    parser.add_argument(
        "--saved",
        dest="saved_id",
        default=None,
        help="abre direto uma corrida salva por id (sem passar pelo menu)",
    )
    args = parser.parse_args()
    show(args.saved_id)
