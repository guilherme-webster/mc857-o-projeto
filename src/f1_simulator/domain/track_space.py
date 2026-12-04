"""Fatia 1 do motor 2D (ADR 0011): pista como faixa com largura e lateral.

Esta camada envolve a linha de centro de ``track_geometry`` numa faixa 2D: cada
ponto ganha um vetor normal (perpendicular ao traçado) e a pista ganha uma
largura. Com isso, um ponto da pista passa a ser descrito por duas coordenadas,
``(distancia_longitudinal, deslocamento_lateral)``, e convertido para ``(x, y)``
no mesmo plano normalizado do desenho.

Fronteiras (ADR 0011): esta é geometria de física, isolada do motor por volta e
da ``track_geometry`` de desenho, que permanece intocada. A largura e as
dimensões de carro são hipóteses assumidas e não calibradas; os eixos x,y
continuam adimensionais (herdados do desenho), enquanto a distância longitudinal
está em metros, como em ``cumulative_distance_m``.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from math import ceil, hypot, pi, sin, sqrt
from zlib import crc32

from f1_simulator.domain.driver_error import DriverErrors
from f1_simulator.domain.pit_lane import (
    PitLaneParameters,
    PitLanePath,
    PitLaneState,
    PitStopRequest,
    pit_transit_speed_ms,
)
from f1_simulator.domain.random_source import RandomSource
from f1_simulator.domain.red_flag import PITTING, UNLAPPING, RedFlagProcedure
from f1_simulator.domain.safety_car import SafetyCar
from f1_simulator.domain.spatial_contact import (
    ASSUMED_CONTACT,
    ContactTracker,
    contact_consequence,
)
from f1_simulator.domain.speed_dynamics import (
    DEFAULT_CAR_PHYSICS,
    CarPhysics,
    speed_ceiling,
)
from f1_simulator.domain.track_geometry import TrackGeometry
from f1_simulator.domain.yellow_flag import YellowZones

#: Passo de tempo da integracao sub-volta (s). Hipotese assumida (ADR 0011):
#: menor passo aproxima melhor o continuo e custa mais. 100 ms (era 50 ms ate a
#: otimizacao de desempenho do commit 9c94abd) equilibra as duas coisas para o
#: uso educacional.
ASSUMED_TIME_STEP_S = 0.1

#: Velocidade lateral de troca de faixa, proporcional a velocidade do carro:
#: ``ratio * velocidade``, entre o piso e o teto (m/s). Com 0,1 o carro anda
#: 1 m de lado a cada 10 m a frente e so atinge o teto a partir de 216 km/h. O
#: piso evita que um carro quase parado atras de outro fique preso sem poder
#: desviar. Hipoteses assumidas, nao calibradas.
ASSUMED_LANE_CHANGE_MS = 6.0
ASSUMED_LANE_CHANGE_SPEED_RATIO = 0.1
ASSUMED_LANE_CHANGE_MIN_MS = 0.5
LANE_CHANGE_VERSION = "speed-proportional-lane-change-assumed-v2"


def lane_change_speed_ms(speed_ms: float) -> float:
    """Velocidade lateral maxima (m/s) de um carro a ``speed_ms`` (m/s)."""

    return max(
        ASSUMED_LANE_CHANGE_MIN_MS,
        min(ASSUMED_LANE_CHANGE_MS, ASSUMED_LANE_CHANGE_SPEED_RATIO * speed_ms),
    )

def pit_side_lateral_m(
    track: TrackSpace,
    pit_lane: PitLanePath,
    entry_distance_m: float,
    approach_lateral_fraction: float,
) -> float:
    """Lateral (m, com sinal) em que um carro encosta para entrar nos boxes.

    O lado e o do primeiro ponto do pit lane em relacao ao eixo na entrada; a
    distancia e a fracao ``approach_lateral_fraction`` da largura util local.
    Pilotos e safety car usam a mesma regra, e o frontend ancora o caminho dos
    boxes nesse lateral, entao quem chega por ele entra sem salto.
    """

    p_enter = pit_lane.points[1]
    c_x, c_y = track.position(entry_distance_m, 0.0)
    pos_l = track.position(entry_distance_m, 1.0)
    nx, ny = pos_l[0] - c_x, pos_l[1] - c_y
    dx, dy = p_enter[1] - c_x, p_enter[2] - c_y
    entry_side = 1.0 if (dx * nx + dy * ny) >= 0 else -1.0
    usable = track.bounds_at(entry_distance_m).usable_m
    return entry_side * usable * approach_lateral_fraction


#: Folga longitudinal (m) a partir da qual um carro mais rapido "sente" o da
#: frente e considera tentar passar. Ordem de grandeza de alguns comprimentos
#: de carro; nao calibrada.
ASSUMED_FOLLOW_TRIGGER_M = 20.0
#: Histerese: encerra uma tentativa cujo alvo escapou para alem da janela
#: inicial, sem alternar entre atacar e desistir a cada cruzamento de 20 m.
ASSUMED_PASS_ABORT_GAP_M = 3 * ASSUMED_FOLLOW_TRIGGER_M
#: Longe do alvo, so desiste quem ficou claramente mais lento que ele.
ASSUMED_PASS_GIVE_UP_RATIO = 0.99
#: Espaco que a faixa de ataque precisa ter a frente para a tentativa comecar.
ASSUMED_PASS_CLEAR_AHEAD_M = 10.0
PASS_OPPORTUNITY_VERSION = "passing-opportunity-revalidation-assumed-v2"

#: Margem lateral (m) abaixo da qual os corpos lado a lado "roçam": soma das
#: meias-larguras mais esta folga. Nao calibrada.
ASSUMED_RUBBING_MARGIN_M = 0.3

#: Largura de pista assumida (m). Hipótese não calibrada: ordem de grandeza de
#: uma pista de F1, suficiente para dois carros lado a lado. Vira parâmetro
#: versionado quando o motor 2D consumir larguras por circuito.
ASSUMED_TRACK_WIDTH_M = 12.0

#: Distancia (m) a partir da largada em que a colisao fica suprimida numa
#: largada parada. O grid parte com os carros emparelhados e lentos; sem esta
#: zona neutra eles se tocariam ao se desenrolar do grid, gerando abandonos
#: irreais na largada. Cobre a aceleracao inicial ate o pelotao se espalhar;
#: depois dela a colisao volta. Hipotese de apresentacao, nao calibrada.
ASSUMED_START_ZONE_M = 500.0

#: Trecho (m, apos a linha) em que, na largada parada, cada carro segue reto na
#: faixa do proprio lugar no grid antes de disputar posicao ou ir ao centro.
#: Hipotese de apresentacao, nao calibrada.
ASSUMED_START_STRAIGHT_M = 150.0
#: Espalhamento (m) do fim desse trecho entre pilotos, para nao virarem juntos.
ASSUMED_START_STRAIGHT_SPREAD_M = 200.0

#: Abertura da largada parada: com o pelotao compacto, cada carro antecipa a
#: frenagem em relacao ao da frente (em vez de so parar na exclusao espacial) e
#: troca de faixa mais devagar. Hipoteses assumidas, nao calibradas.
OPENING_PACK_VERSION = "opening-pack-assumed-v1"
ASSUMED_OPENING_M = 1500.0
ASSUMED_OPENING_LATERAL_MS = 2.0

#: Disputa de posicao (hipoteses assumidas, nao calibradas). Atras de um carro
#: o piloto antecipa a frenagem em toda a corrida. Nas retas longas, o vacuo
#: (que aqui resume tambem a asa movel) da velocidade a quem vem de tras.
RACECRAFT_VERSION = "racecraft-assumed-v2"
#: Na largada o pelotao compacto freia com mais antecedencia; depois dela uma
#: antecipacao grande custava tempo em toda curva e o lider escapava sozinho.
ASSUMED_OPENING_BRAKING_MS2 = 10.0
ASSUMED_FOLLOW_BRAKING_MS2 = 25.0
ASSUMED_FOLLOW_GAP_M = 1.0
ASSUMED_TOW_GAIN = 0.05
ASSUMED_VSC_FOLLOW_GAP_M = 12.0
#: Fora de uma ultrapassagem o piloto volta a propria linha sem pressa; na
#: velocidade lateral de ataque isso parecia um salto sem motivo.
ASSUMED_RETURN_LATERAL_MS = 1.5
ASSUMED_TOW_RANGE_M = 60.0
ASSUMED_TOW_LATERAL_M = 4.0
#: Reta: o teto local e o de adiante ficam acima desta fracao do maximo, para o
#: vacuo nao empurrar o carro para dentro da zona de freada.
ASSUMED_TOW_STRAIGHT_SHARE = 0.85
ASSUMED_TOW_LOOKAHEAD_M = (0.0, 75.0, 150.0)

#: Em pista livre cada piloto oscila em torno do centro em vez de andar todos
#: sobre a mesma linha: amplitude (fracao da meia largura util) e comprimento de
#: onda (m, minimo e variacao). Hipoteses de apresentacao, nao calibradas.
DRIVER_LINES_VERSION = "driver-lines-assumed-v1"
ASSUMED_LINE_AMPLITUDE = 0.35
ASSUMED_LINE_WAVELENGTH_M = 600.0
ASSUMED_LINE_WAVELENGTH_SPREAD_M = 700.0


def _driver_fraction(driver_id: str, salt: str) -> float:
    """Valor estavel em [0, 1) por piloto, sem consumir o sorteio da corrida."""

    return (crc32(f"{salt}:{driver_id}".encode()) % 1000) / 1000.0


def _preferred_line_m(driver_id: str, distance_m: float, usable_m: float) -> float:
    """Lateral que o piloto busca em pista livre neste ponto da corrida."""

    wavelength = (ASSUMED_LINE_WAVELENGTH_M
                  + ASSUMED_LINE_WAVELENGTH_SPREAD_M * _driver_fraction(driver_id, "wave"))
    phase = 2 * pi * _driver_fraction(driver_id, "phase")
    return ASSUMED_LINE_AMPLITUDE * usable_m * sin(2 * pi * distance_m / wavelength + phase)

#: Dimensões assumidas de um carro (m), para a exclusão espacial e a colisão das
#: fatias seguintes. Não calibradas; ordem de grandeza de um F1 moderno.
ASSUMED_CAR_LENGTH_M = 5.0
ASSUMED_CAR_WIDTH_M = 2.0


@dataclass(frozen=True, slots=True)
class LateralBounds:
    """Faixa lateral utilizável, em metros a partir da linha de centro.

    ``half_width`` é o afastamento máximo para cada lado; um carro de largura
    ``car_width`` pode centrar-se em ``[-usable, +usable]`` sem sair da pista.
    """

    half_width_m: float
    car_width_m: float

    def __post_init__(self) -> None:
        if self.half_width_m <= 0:
            raise ValueError("half_width_m deve ser positivo")
        if not 0 < self.car_width_m <= 2 * self.half_width_m:
            raise ValueError("car_width_m deve caber na largura da pista")

    @property
    def usable_m(self) -> float:
        """Maior deslocamento lateral do centro do carro sem sair da pista."""

        return self.half_width_m - self.car_width_m / 2


@dataclass(frozen=True, slots=True)
class SpacePoint:
    """Ponto da linha de centro com a normal unitaria para o lado esquerdo.

    ``nx, ny`` apontam para a esquerda do sentido de corrida, de modo que um
    deslocamento lateral positivo leva o carro para esse lado. A escala xy é a
    normalizada do desenho; a largura real entra como fator ao converter metros
    de deslocamento em unidades xy.
    """

    distance_m: float
    cx: float
    cy: float
    nx: float
    ny: float


@dataclass(frozen=True, slots=True)
class TrackSpace:
    """Faixa 2D da pista: linha de centro, normais e largura.

    Converte ``(distancia, deslocamento_lateral_em_m)`` para ``(x, y)`` no plano
    do desenho. A conversão de metros laterais para unidades xy usa a escala que
    relaciona o comprimento real da volta ao perimetro normalizado, para que a
    largura não dependa do tamanho arbitrario do desenho.
    """

    points: tuple[SpacePoint, ...]
    lap_length_m: float
    width_m: float
    xy_per_metre: float
    geometry: TrackGeometry
    #: Largura (m) em fracoes iguais da volta; vazio significa ``width_m`` em
    #: toda a pista. ``width_m`` continua sendo o valor representativo.
    width_profile_m: tuple[float, ...] = ()

    @property
    def bounds(self) -> LateralBounds:
        return LateralBounds(self.width_m / 2, ASSUMED_CAR_WIDTH_M)

    def width_at(self, distance_m: float) -> float:
        """Largura a ``distance_m`` (periodica), interpolada no perfil."""

        profile = self.width_profile_m
        if not profile or not self.lap_length_m:
            return self.width_m
        position = (distance_m % self.lap_length_m) / self.lap_length_m * len(profile)
        index = int(position)
        a = profile[index % len(profile)]
        b = profile[(index + 1) % len(profile)]
        return a + (b - a) * (position - index)

    def bounds_at(self, distance_m: float) -> LateralBounds:
        return LateralBounds(self.width_at(distance_m) / 2, ASSUMED_CAR_WIDTH_M)

    def position(self, distance_m: float, lateral_m: float) -> tuple[float, float]:
        """Ponto ``(x, y)`` a ``distance_m`` ao longo da volta e ``lateral_m`` do centro."""

        d = distance_m % self.lap_length_m if self.lap_length_m else 0.0
        pts = self.points
        lo, hi = 0, len(pts) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if pts[mid].distance_m < d:
                lo = mid + 1
            else:
                hi = mid
        i = max(1, lo)
        a, b = pts[i - 1], pts[i]
        span = b.distance_m - a.distance_m
        f = (d - a.distance_m) / span if span > 0 else 0.0
        cx = a.cx + (b.cx - a.cx) * f
        cy = a.cy + (b.cy - a.cy) * f
        nx = a.nx + (b.nx - a.nx) * f
        ny = a.ny + (b.ny - a.ny) * f
        # Interpolar normais unitarias reduz seu modulo nas curvas. Sem esta
        # normalizacao, um deslocamento em metros encolhe em relacao ao frontend
        # e a projecao usada na exclusao, embora o eixo de distancia seja igual.
        norm = hypot(nx, ny)
        if norm <= 1e-12:
            nx, ny = a.nx, a.ny
        else:
            nx, ny = nx / norm, ny / norm
        offset = lateral_m * self.xy_per_metre
        return (cx + nx * offset, cy + ny * offset)


def build_track_space(
    geometry: TrackGeometry,
    width_m: float = ASSUMED_TRACK_WIDTH_M,
    width_profile_m: Sequence[float] = (),
) -> TrackSpace:
    """Envolva a linha de centro numa faixa com largura e normais por ponto.

    A normal de cada ponto vem da direcao media dos segmentos vizinhos, girada
    90 graus para a esquerda e normalizada. O fechamento do anel usa o primeiro
    ponto como vizinho do ultimo, coerente com a polilinha fechada do desenho.
    """

    if width_m <= 0:
        raise ValueError("width_m deve ser positivo")
    tp = geometry.track_points
    if len(tp) < 2:
        raise ValueError("geometria precisa de pelo menos dois pontos")

    unique = len(tp) - 1  # ultimo ponto repete o primeiro
    lap_length_m = geometry.lap_length_m

    # Perimetro normalizado, para relacionar metros reais a unidades xy.
    perimeter_xy = 0.0
    for i in range(unique):
        dx = tp[i + 1].x_normalized - tp[i].x_normalized
        dy = tp[i + 1].y_normalized - tp[i].y_normalized
        perimeter_xy += (dx * dx + dy * dy) ** 0.5
    xy_per_metre = perimeter_xy / lap_length_m if lap_length_m else 0.0

    points: list[SpacePoint] = []
    for i in range(len(tp)):
        prev_i = (i - 1) % unique
        next_i = (i + 1) % unique if i < unique else 1 % unique
        tx = tp[next_i].x_normalized - tp[prev_i].x_normalized
        ty = tp[next_i].y_normalized - tp[prev_i].y_normalized
        length = (tx * tx + ty * ty) ** 0.5 or 1.0
        tx, ty = tx / length, ty / length
        # Normal para a esquerda do sentido de corrida: gira a tangente 90 graus.
        nx, ny = -ty, tx
        points.append(
            SpacePoint(
                distance_m=tp[i].cumulative_distance_m,
                cx=tp[i].x_normalized,
                cy=tp[i].y_normalized,
                nx=nx,
                ny=ny,
            )
        )
    return TrackSpace(
        tuple(points),
        lap_length_m,
        width_m,
        xy_per_metre,
        geometry,
        tuple(width_profile_m),
    )


@dataclass(slots=True)
class CarSpaceState:
    """Estado espacial mutavel de um carro no motor 2D (fatia 1).

    ``distance_m`` e a posicao longitudinal acumulada (pode exceder o
    comprimento da volta; a volta e ``distance_m // lap_length``).
    ``lateral_m`` e o deslocamento do centro da pista, positivo para a esquerda,
    limitado por ``LateralBounds.usable_m``. ``speed_ms`` e a velocidade escalar
    ao longo do traçado. As fatias seguintes acrescentam exclusao, disputa e
    colisao sobre este estado.
    """

    driver_id: str
    distance_m: float = 0.0
    lateral_m: float = 0.0
    speed_ms: float = 0.0
    length_m: float = ASSUMED_CAR_LENGTH_M
    width_m: float = ASSUMED_CAR_WIDTH_M
    #: Faixa lateral que o carro procura ocupar. A ultrapassagem move este alvo;
    #: ``lateral_m`` caminha ate ele, limitado por ``lane_change_speed_ms``.
    target_lateral_m: float = 0.0
    #: ``driver_id`` do carro que esta sendo ultrapassado agora. Enquanto nao
    #: nulo, o atacante mantem a faixa de ataque ate completar a passagem, em vez
    #: de reavaliar do zero e oscilar ao lado do adversario.
    overtaking: str | None = None
    #: Lado do alvo (+1 ou -1) escolhido no inicio da manobra. Recalcula-lo pela
    #: posicao a cada passo fazia o atacante saltar de um lado para o outro.
    overtaking_side: float = 0.0
    #: ``True`` quando o carro abandonou por contato; para de andar e deixa de
    #: bloquear ou disputar.
    retired: bool = False
    retired_time_s: float | None = None
    #: Fator (<=1 tipico) aplicado ao teto de velocidade neste trecho. E o gancho
    #: por onde pneu, combustivel e clima reduzem o ritmo do carro no motor 2D,
    #: atualizado volta a volta por quem orquestra a corrida. 1.0 e neutro.
    speed_scale: float = 1.0
    #: Pedido ainda em pista e estado no caminho aberto dos boxes. A distância
    #: classificatória continua em ``distance_m``; não é a extensão do atalho.
    pit_request: PitStopRequest | None = None
    pit_state: PitLaneState | None = None
    #: Depois de sair dos boxes, o carro segue colado do lado dos boxes
    #: (``pit_merge_lateral_m``) ate ``pit_merge_until_m`` (distancia de
    #: corrida), espelhando a aproximacao da entrada; so entao volta a decidir a
    #: faixa livremente. ``None`` fora desse trecho.
    pit_merge_lateral_m: float | None = None
    pit_merge_until_m: float | None = None
    #: Estado de recursos emitido nos snapshots; atualizado pelo domínio a
    #: cada movimento, inclusive serviço/fila dos boxes.
    fuel_kg: float | None = None
    tyre_wear_laps: float | None = None
    #: Decomposicao da velocidade no instante corrente (speed_scale e as fatias
    #: que variam por tick: pneu, combustivel, clima). Preenchido pelo
    #: orquestrador a cada ``_apply_scale``; emitido nos snapshots para o
    #: frontend mostrar a decomposicao por tick, nao por volta. ``None`` quando
    #: a decomposicao nao esta ativa.
    speed_breakdown: dict | None = None
    #: Fracao do ritmo proprio que o controle de prova permite neste passo
    #: (zona amarela, safety car, vermelha); 1.0 quando nada limita.
    control_limit: float = 1.0
    team_name: str = ""
    #: Visita ao pit lane por bandeira vermelha, conduzida por ``red_flag``.
    red_flag_visit: bool = False
    #: Linha de onde partiu a ultima largada parada (muda na relargada).
    start_line_m: float = 0.0
    #: Posicao em [0, 1] na faixa de velocidades do pit lane; sorteada pela
    #: semente da corrida.
    pit_pace: float = 0.5

    def clamp_lateral(self, bounds: LateralBounds) -> None:
        """Mantenha o carro dentro da pista, sem estourar a borda."""

        limit = bounds.usable_m
        self.lateral_m = max(-limit, min(limit, self.lateral_m))
        self.target_lateral_m = max(-limit, min(limit, self.target_lateral_m))


@dataclass(frozen=True, slots=True)
class MotionSample:
    """Estado de um carro num instante da integracao sub-volta."""

    time_s: float
    distance_m: float
    speed_ms: float


def _ceiling_at(cum: list[float], ceiling: list[float], distance_m: float) -> float:
    """Velocidade-teto interpolada numa distancia dentro da volta."""

    lap_length = cum[-1]
    d = distance_m % lap_length if lap_length else 0.0
    i = max(1, min(bisect_right(cum, d), len(cum) - 1))
    d0, d1 = cum[i - 1], cum[i]
    f = (d - d0) / (d1 - d0) if d1 > d0 else 0.0
    return ceiling[i - 1] + (ceiling[i] - ceiling[i - 1]) * f


def integrate_single_car(
    geometry: TrackGeometry,
    physics: CarPhysics = DEFAULT_CAR_PHYSICS,
    *,
    dt_s: float = ASSUMED_TIME_STEP_S,
    initial_speed_ms: float | None = None,
    max_steps: int = 1_000_000,
) -> tuple[MotionSample, ...]:
    """Integre uma volta de um carro por passos de tempo (fatia 2 do ADR 0011).

    A cada passo o carro ajusta a velocidade em direcao ao teto da curvatura,
    limitado pela tracao e pela freada que o envelope permite naquela
    velocidade (``accel_limit_ms2``/``brake_limit_ms2``), e avanca
    ``speed * dt`` metros. Para quando
    completa uma volta (``distance_m >= lap_length``). O tempo de volta emerge da
    soma dos passos; com ``dt`` pequeno, aproxima o ``steady_lap`` por distancia
    do ADR 0010. Um unico carro, sem lateral nem disputa: essas entram nas
    fatias seguintes.
    """

    if dt_s <= 0:
        raise ValueError("dt_s deve ser positivo")
    cum, ceiling = speed_ceiling(geometry, physics)
    lap_length = cum[-1]

    # Velocidade inicial de regime: o teto no ponto de partida evita largada
    # parada e aproxima o giro continuo de ``steady_lap``.
    speed = ceiling[0] if initial_speed_ms is None else max(0.0, initial_speed_ms)
    distance = 0.0
    time_s = 0.0
    samples = [MotionSample(time_s, distance, speed)]
    steps = 0
    while distance < lap_length and steps < max_steps:
        target = _ceiling_at(cum, ceiling, distance)
        if speed < target:
            speed = min(target, speed + physics.accel_limit_ms2(speed) * dt_s)
        elif speed > target:
            speed = max(target, speed - physics.brake_limit_ms2(speed) * dt_s)
        distance += speed * dt_s
        time_s += dt_s
        samples.append(MotionSample(time_s, distance, speed))
        steps += 1
    return tuple(samples)


def lap_time_ms_2d(samples: tuple[MotionSample, ...], lap_length_m: float) -> float:
    """Tempo de volta (ms) interpolado no instante em que cruza ``lap_length_m``.

    Interpola no ultimo passo para nao herdar o erro de ter ultrapassado a linha
    dentro de ``dt``; e a comparacao justa com o tempo por distancia do ADR 0010.
    """

    if len(samples) < 2:
        return 0.0
    before, after = samples[-2], samples[-1]
    span = after.distance_m - before.distance_m
    if span <= 0:
        return after.time_s * 1000.0
    f = (lap_length_m - before.distance_m) / span
    f = max(0.0, min(1.0, f))
    return (before.time_s + (after.time_s - before.time_s) * f) * 1000.0


@dataclass(frozen=True, slots=True)
class FieldSample:
    """Retrato de todos os carros num instante da integracao multi-carro."""

    time_s: float
    cars: tuple[CarSpaceState, ...]


@dataclass(frozen=True, slots=True)
class MotionIncrement:
    """Movimento efetivo de um subpasso, antes de serviço ou fim de volta.

    ``distance_m`` é extensão física, distinta do progresso classificatório
    nos boxes. A velocidade média usa essa distância/tempo; o esforço
    longitudinal vem da mudança de velocidade, não do teto desejado.
    """

    start_distance_m: float
    distance_m: float
    dt_s: float
    speed_ms: float
    acceleration_ms2: float
    time_s: float
    in_pit: bool


def _notify_motion(
    car: CarSpaceState,
    callback: Callable[[CarSpaceState, MotionIncrement], None] | None,
    start_distance: float,
    start_speed: float,
    dt_s: float,
    time_s: float,
    physical_distance: float | None = None,
    in_pit: bool = False,
) -> None:
    if callback is None or dt_s <= 1e-10:
        return
    distance = (
        max(0.0, car.distance_m - start_distance)
        if physical_distance is None
        else physical_distance
    )
    callback(
        car,
        MotionIncrement(
            start_distance,
            distance,
            dt_s,
            distance / dt_s,
            0.0 if in_pit else (car.speed_ms - start_speed) / dt_s,
            time_s,
            in_pit,
        ),
    )


def _same_lane(a: CarSpaceState, b: CarSpaceState) -> bool:
    """Duas faixas se sobrepoem se os corpos se cruzam lateralmente."""

    return (
        a.pit_state is None
        and b.pit_state is None
        and abs(a.lateral_m - b.lateral_m) < (a.width_m + b.width_m) / 2.0
    )


def _advance_pit_lane(
    car: CarSpaceState,
    cars: list[CarSpaceState],
    path: PitLanePath,
    parameters: PitLaneParameters,
    dt_s: float,
    time_s: float,
    on_event,
    race_distance_m: float,
    on_motion=None,
) -> None:
    """Consuma movimento e serviço sem custo temporal adicional por volta.

    Carros em boxes fazem fila no mesmo caminho. Na saída, aguardam uma folga
    na pista principal (inclusive de retardatários) antes de se reinserir.
    A espera e o serviço mantêm a distância de corrida constante.
    """

    assert car.pit_request is not None and car.pit_state is not None
    request = car.pit_request
    remaining = dt_s
    moved_m = 0.0  # deslocamento nos boxes acumulado neste passo

    def event(name: str) -> None:
        if on_event is not None:
            on_event(car, name, time_s - remaining)

    while remaining > 1e-10:
        state = car.pit_state
        assert state is not None
        if (
            not state.serviced
            and state.path_distance_m >= path.service_distance_m - 1e-9
        ):
            if state.service_remaining_s == 0:
                state = replace(state, service_remaining_s=request.service_time_s)
                car.pit_state = state
                car.speed_ms = 0.0
                event("service_started")
                # O callback pode ampliar o serviço para o abastecimento.
                state = car.pit_state
                assert state is not None
            used = min(remaining, state.service_remaining_s)
            remaining -= used
            car.speed_ms = 0.0
            car.pit_state = replace(
                state, service_remaining_s=state.service_remaining_s - used
            )
            _notify_motion(
                car,
                on_motion,
                car.distance_m,
                0.0,
                used,
                time_s - remaining,
                physical_distance=0.0,
                in_pit=True,
            )
            if car.retired:
                return
            if car.pit_state.service_remaining_s <= 1e-9:
                car.pit_state = replace(
                    car.pit_state, serviced=True, service_remaining_s=0.0
                )
                event("service_completed")
            continue

        if state.path_distance_m >= path.length_m - 1e-9:
            exit_at = path.race_distance(request.entry_distance_m, path.length_m)
            blocked = any(
                other is not car
                and not other.retired
                and other.pit_state is None
                and other.distance_m < race_distance_m
                and abs(
                    (other.distance_m - exit_at + path.lap_length_m / 2)
                    % path.lap_length_m
                    - path.lap_length_m / 2
                )
                < (car.length_m + other.length_m) / 2 + parameters.merge_gap_m
                for other in cars
            )
            car.speed_ms = 0.0 if blocked else parameters.speed_limit_kmh / 3.6
            _notify_motion(
                car,
                on_motion,
                car.distance_m,
                0.0,
                remaining,
                time_s,
                physical_distance=0.0,
                in_pit=True,
            )
            if car.retired:
                return
            if not blocked:
                car.pit_state = None
                car.pit_request = None
                car.target_lateral_m = car.lateral_m
                # Volta a pista pela faixa do lado dos boxes (o lateral com que
                # entrou) e so a deixa apos ``exit_merge_distance_m``.
                car.pit_merge_lateral_m = car.lateral_m
                car.pit_merge_until_m = car.distance_m + parameters.exit_merge_distance_m
                event("exit")
            break

        target = path.length_m if state.serviced else path.service_distance_m
        nearest_ahead = None
        min_ahead_gap = 1e9

        for other in cars:
            if (
                other is car
                or other.retired
                or other.pit_state is None
                or other.red_flag_visit
            ):
                continue
            ahead_dist = other.pit_state.path_distance_m
            if ahead_dist > state.path_distance_m:
                # Se o carro a frente esta parado em servico (trocando pneus no box):
                # Carros de equipes rivais estao estacionados na sua baia (working lane)
                # e nao bloqueiam a fast lane. Apenas companheiros de equipe (mesmo box)
                # fazem fila de double-stack.
                if (
                    other.pit_state.service_remaining_s > 0
                    and car.team_name
                    and other.team_name
                    and car.team_name != other.team_name
                ):
                    continue
                safe_gap = (car.length_m + other.length_m) / 2.0
                target = min(target, ahead_dist - safe_gap)
                gap_to_car = ahead_dist - state.path_distance_m - safe_gap
                if gap_to_car < min_ahead_gap:
                    min_ahead_gap = gap_to_car
                    nearest_ahead = other

        # Variacao individual deterministica de velocidade no pit lane (entre ~66 e ~76 km/h):
        s_pit = state.path_distance_m
        transit_speed = pit_transit_speed_ms(car.pit_pace, s_pit, path.length_m)

        if not state.serviced:
            # Aproximacao do box de servico: desaceleracao gradual nos ultimos 35 metros
            dist_to_box = path.service_distance_m - s_pit
            if dist_to_box <= 0:
                cur_target_speed = 0.0
            elif dist_to_box < 35.0:
                cur_target_speed = max(1.0, transit_speed * ((dist_to_box / 35.0) ** 0.6))
            else:
                cur_target_speed = transit_speed
        else:
            # Saida do box de servico: aceleracao gradual nos primeiros 25 metros
            dist_from_box = s_pit - path.service_distance_m
            if dist_from_box < 25.0:
                cur_target_speed = max(2.0, transit_speed * min(1.0, 0.25 + 0.75 * ((dist_from_box + 1.0) / 25.0) ** 0.5))
            else:
                cur_target_speed = transit_speed

        # Seguimento de carro a frente na mesma via:
        # Se o carro a frente esta em movimento, acompanhamos o ritmo dele!
        # Apenas se estiver parado (double-stack) desaceleramos ate parar atras dele.
        if nearest_ahead is not None and min_ahead_gap < 20.0:
            ahead_v = nearest_ahead.speed_ms
            ratio = max(0.0, min(1.0, min_ahead_gap / 20.0))
            follow_v = ahead_v + (transit_speed - ahead_v) * (ratio ** 0.5)
            cur_target_speed = min(cur_target_speed, max(ahead_v, follow_v))

        step = max(
            0.0,
            min(
                target - state.path_distance_m,
                remaining * cur_target_speed,
            ),
        )
        if step <= 1e-10:
            # Quem segue em fila avanca ate o limite e so entao e barrado no
            # resto do passo: a velocidade e a media do que andou, nao zero.
            car.speed_ms = moved_m / dt_s
            _notify_motion(
                car,
                on_motion,
                car.distance_m,
                0.0,
                remaining,
                time_s,
                physical_distance=0.0,
                in_pit=True,
            )
            break
        elapsed = min(remaining, step / max(cur_target_speed, 1e-6))
        remaining -= elapsed
        start_distance = car.distance_m
        car.speed_ms = cur_target_speed
        moved_m += step
        car.pit_state = replace(state, path_distance_m=state.path_distance_m + step)
        car.distance_m = path.race_distance(
            request.entry_distance_m, car.pit_state.path_distance_m
        )
        _notify_motion(
            car,
            on_motion,
            start_distance,
            car.speed_ms,
            elapsed,
            time_s - remaining,
            physical_distance=step,
            in_pit=True,
        )
        if car.retired:
            return


def integrate_field(
    cars: list[CarSpaceState],
    track: TrackSpace,
    physics_by_id: dict[str, CarPhysics],
    *,
    total_laps: int,
    dt_s: float = ASSUMED_TIME_STEP_S,
    aggression_by_id: dict[str, float] | None = None,
    rng: RandomSource | None = None,
    on_lap_complete=None,
    neutralized_lap=None,
    safety_car: SafetyCar | None = None,
    red_flag: RedFlagProcedure | None = None,
    yellow_zones: YellowZones | None = None,
    standing_start: bool = False,
    driver_lines: bool = False,
    pit_lane: PitLanePath | None = None,
    pit_parameters: PitLaneParameters = PitLaneParameters(),
    on_pit_event=None,
    on_motion=None,
    on_sample=None,
    check_cancelled=None,
    contact_events: list[dict] | None = None,
    contact_risk: Callable[[], float] | None = None,
    driver_errors: DriverErrors | None = None,
    max_steps: int = 10_000_000,
) -> tuple[FieldSample, ...]:
    """Avance varios carros por passos de tempo, com ultrapassagem e colisao (fatia 5).

    ``check_cancelled``, quando fornecido, e chamado a cada passo e pode
    interromper o calculo por excecao; o integrador nao conhece transporte ou
    persistencia e nao devolve uma corrida parcial como resultado completo.

    ``on_sample(sample)``, quando fornecido, recebe cada ``FieldSample`` assim
    que e produzido (o retrato inicial do grid e um por passo), permitindo que a
    borda transmita o progresso espacial ao vivo. E observacao pura: nao muda a
    fisica nem o ``samples`` devolvido ao final.

    A cada passo, um carro preso atras de outro mais lento na sua faixa tenta se
    deslocar para um lado livre e passar; a passagem acontece pela posicao, nao
    por sorteio. ``aggression_by_id`` (1.0 neutro) antecipa e alarga a tentativa:
    um carro mais agressivo busca o espaco mais cedo. Carro livre retorna suave
    ao centro.

    Contatos exigem encontro dos corpos projetados. Cada episodio e avaliado
    uma vez pela velocidade relativa: toque leve nao causa abandono. A margem
    lateral pertence ao planejamento, nao ao sorteio de acidentes. ``rng``
    controla a consequencia de impactos, nunca a existencia geometrica deles.
    ``contact_risk()``, avaliado a cada passo, multiplica a chance de um
    impacto virar abandono (o motor passa o efeito da agua na pista).

    ``neutralized_lap(lap)`` (ADR 0011, controle de prova) informa se a volta em
    curso esta sob neutralizacao (SC/VSC/vermelha). Em volta neutralizada nao ha
    disputa por faixa nem sorteio de colisao: os carros seguem a fila no ritmo
    reduzido que o orquestrador impoe via ``speed_scale``, como numa corrida
    real atras do Safety Car. ``None`` preserva o comportamento sem controle de
    prova. A volta de cada carro e a sua propria (``distance_m // lap_length``),
    o que mantem o gancho local ao carro.

    ``standing_start`` (ADR 0011) faz o pelotao largar parado: cada carro parte
    de ``speed_ms=0`` e acelera pela propria fisica, como um grid real. O default
    ``False`` preserva a largada de regime do ADR 0010 (inicia no teto do ponto
    de partida), usada por ``integrate_single_car`` e pelos testes das fatias.

    ``safety_car``, quando fornecido, e movido a cada passo e limita o ritmo de
    quem esta na fila; seus retardatarios autorizados saem para o lado e passam.

    Com ``pit_lane``, um ``pit_request`` reserva a entrada absoluta do carro.
    Os boxes têm movimento separado, fila, serviço e reinserção por folga. O
    callback ``on_pit_event(car, tipo, time_s)`` informa os instantes de entrada,
    início/fim de serviço e saída; ele permite aplicar pneus sem usar a janela.
    """

    if dt_s <= 0:
        raise ValueError("dt_s deve ser positivo")
    if total_laps < 1:
        raise ValueError("total_laps deve ser positivo")
    aggression_by_id = aggression_by_id or {}

    ceilings: dict[str, tuple[list[float], list[float]]] = {}
    for car in cars:
        physics = physics_by_id[car.driver_id]
        ceilings[car.driver_id] = speed_ceiling(track.geometry, physics)
        car.clamp_lateral(track.bounds_at(car.distance_m))
        # Largada parada (opt-in): o carro parte de zero e acelera pela propria
        # fisica, como um grid real. Sem ela, mantem-se a largada de regime do
        # ADR 0010, que inicia no teto do ponto de partida para o tempo de volta
        # emergir de um giro continuo comparavel ao ``steady_lap``.
        if not standing_start and car.speed_ms == 0.0 and car.pit_state is None:
            car.speed_ms = ceilings[car.driver_id][1][0]

    race_distance = total_laps * track.lap_length_m
    lap_length = track.lap_length_m
    by_id = {c.driver_id: c for c in cars}
    laps_done = {c.driver_id: 0 for c in cars}
    # Ordem estavel por ``driver_id`` para o retrato (``FieldSample``) e para a
    # montagem do ``plan_by_id``. Nao e a ordem de PROCESSAMENTO do passo, que e
    # por posicao (ver o laco abaixo).
    order = sorted(cars, key=lambda c: c.driver_id)
    # Fisica e teto por carro nao mudam: resolve-se o lookup uma vez, nao a cada
    # um dos milhoes de passos. A ORDEM de processamento, porem, e por posicao
    # (frente para tras) dentro do laco -- ver abaixo.
    plan_by_id = {
        car.driver_id: (physics_by_id[car.driver_id], *ceilings[car.driver_id])
        for car in order
    }
    samples = [FieldSample(0.0, tuple(_frozen(c) for c in order))]
    # ``on_sample`` recebe cada retrato assim que e produzido (o inicial e os do
    # laco), para a borda transmitir a trajetoria enquanto a corrida corre. E
    # observacao pura: nao altera o resultado e ``samples`` segue completo.
    if on_sample is not None:
        on_sample(samples[0])
    time_s = 0.0
    steps = 0
    contact_tracker = ContactTracker()
    while steps < max_steps and any(
        c.distance_m < race_distance and not c.retired for c in cars
    ):
        if check_cancelled is not None:
            check_cancelled()
        time_s += dt_s
        previous = {c.driver_id: _frozen(c) for c in cars}
        # Projecoes dos vizinhos sao compartilhadas pelo passo e atualizadas
        # depois de cada movimento, evitando uma nova busca por par de carros.
        projected_poses = {c.driver_id: _projected_rectangle(track, c, c.distance_m)
                           for c in cars if c.pit_state is None and not c.retired}
        by_distance = sorted((c for c in cars if c.pit_state is None), key=lambda c: c.distance_m)
        if safety_car is not None:
            safety_car.advance(cars, dt_s, race_distance)
        if red_flag is not None:
            red_flag.advance(dt_s, safety_car)
        # Ordem fisica no anel, da frente para tras, inclusive em dobragens:
        # cada seguidor reage a posicao ja atualizada do carro a sua frente.
        for car in _front_to_back(cars, lap_length, race_distance):
            if car.retired or car.distance_m >= race_distance:
                continue
            physics, cum, ceiling = plan_by_id[car.driver_id]
            red = red_flag is not None and red_flag.active
            car.control_limit = 1.0
            if car.red_flag_visit:
                red_flag.move_in_pit(car, dt_s)
                completed = int(car.distance_m // lap_length)
                if on_lap_complete is not None and completed > laps_done[car.driver_id]:
                    laps_done[car.driver_id] = completed
                    if completed <= total_laps:
                        on_lap_complete(car, completed)
                if car.pit_state is None:
                    projected_poses[car.driver_id] = _projected_rectangle(track, car, car.distance_m)
                continue
            if red:
                red_flag.request_entry(car)
            if car.pit_state is not None:
                assert pit_lane is not None
                _advance_pit_lane(
                    car,
                    cars,
                    pit_lane,
                    pit_parameters,
                    dt_s,
                    time_s,
                    on_pit_event,
                    race_distance, on_motion,
                )
                completed = int(car.distance_m // lap_length)
                if not car.retired and on_lap_complete is not None and completed > laps_done[car.driver_id]:
                    laps_done[car.driver_id] = completed
                    if completed <= total_laps:
                        on_lap_complete(car, completed)
                if car.pit_state is None:
                    projected_poses[car.driver_id] = _projected_rectangle(track, car, car.distance_m)
                continue
            start_distance, start_speed = car.distance_m, car.speed_ms
            start_lateral = car.lateral_m
            #: So em pista livre de regras especiais (volta suave a linha).
            cruising = False
            car_lap = int(car.distance_m // lap_length) + 1
            neutralized = neutralized_lap is not None and neutralized_lap(car_lap)
            unlapping = False
            if safety_car is not None:
                unlapping = safety_car.unlapping(car)
                neutralized = safety_car.holds_position(car) or neutralized
            neutralized = red or neutralized

            # (1) decisao de faixa: tenta passar quem segura, senao volta ao centro.
            # Sob neutralizacao a fila se mantem: o carro converge ao centro e
            # nao busca ultrapassagem, como atras do Safety Car.
            usable = track.bounds_at(car.distance_m).usable_m
            if unlapping:
                # Unica ultrapassagem sob safety car: sai da fila enquanto ha
                # alguem logo a frente nela.
                p = safety_car.parameters
                busy = any(
                    other is not car
                    and not other.retired
                    and other.pit_state is None
                    and not safety_car.unlapping(other)
                    and (
                        _signed_gap(car.distance_m, other.distance_m, lap_length)
                        > -(car.length_m + other.length_m)
                    )
                    and _signed_gap(car.distance_m, other.distance_m, lap_length)
                    < p.unlap_pull_out_m
                    for other in cars
                )
                car.overtaking = None
                car.target_lateral_m = (
                    usable * p.unlap_lateral_fraction if busy else 0.0
                )
            elif red and not (
                red_flag.phase in (PITTING, UNLAPPING) and car.pit_request is not None
                and car.pit_request.entry_distance_m - car.distance_m
                <= pit_parameters.approach_distance_m
            ):
                car.overtaking = None
                car.target_lateral_m = red_flag.lateral_target_m(car, usable)
            elif neutralized and not red:
                car.overtaking = None
                car.target_lateral_m = 0.0
            elif (
                car.pit_request is not None
                and pit_lane is not None
                and len(pit_lane.points) > 1
                and 0
                < car.pit_request.entry_distance_m - car.distance_m
                <= pit_parameters.approach_distance_m
            ):
                # Carro que vai parar nos boxes vai para o lado da entrada do pit
                # lane com antecedência (``approach_distance_m``), como um piloto
                # real que se posiciona na faixa dos boxes antes da linha:
                car.overtaking = None
                car.target_lateral_m = pit_side_lateral_m(
                    track,
                    pit_lane,
                    car.pit_request.entry_distance_m,
                    pit_parameters.approach_lateral_fraction,
                )
            elif (
                car.pit_merge_until_m is not None
                and car.distance_m < car.pit_merge_until_m
            ):
                # Saida dos boxes: espelho da entrada. O carro segue colado do
                # lado dos boxes, sem disputar posicao, ate o fim do trecho.
                car.overtaking = None
                car.target_lateral_m = car.pit_merge_lateral_m
            elif standing_start and car.distance_m - car.start_line_m < (
                ASSUMED_START_STRAIGHT_M
                + ASSUMED_START_STRAIGHT_SPREAD_M
                * _driver_fraction(car.driver_id, "start")
            ):
                car.overtaking = None
                car.target_lateral_m = car.lateral_m
            elif yellow_zones is not None and yellow_zones.inside(car.distance_m):
                # Amarela: mantem a faixa em que esta, sem tentar passar.
                car.overtaking = None
                car.target_lateral_m = car.lateral_m
            else:
                car.pit_merge_lateral_m = None
                car.pit_merge_until_m = None
                cruising = True
                car.target_lateral_m = _lane_decision(
                    car,
                    by_id,
                    by_distance,
                    ceilings,
                    race_distance,
                    usable,
                    aggression_by_id.get(car.driver_id, 1.0),
                    lap_length,
                    _preferred_line_m(car.driver_id, car.distance_m, usable)
                    if driver_lines else 0.0,
                )
            # Erro de pilotagem: vai para cima do carro da frente e, ate o
            # impacto ou o fim do erro, deixa de ser contido por ele.
            victim = None
            if driver_errors is not None:
                victim_id = driver_errors.victim_of(car.driver_id)
                if victim_id is not None:
                    victim = by_id[victim_id]
                    if (
                        victim.retired
                        or victim.pit_state is not None
                        or driver_errors.expired(car.driver_id, time_s)
                        or (safety_car is not None and safety_car.active)
                        or red
                    ):
                        driver_errors.finish(car.driver_id)
                        victim = None
            if victim is not None:
                car.target_lateral_m = victim.lateral_m
                visible = [c for c in by_distance if c is not victim]
                solid = [c for c in cars if c is not victim]
            else:
                visible, solid = by_distance, cars

            # (2) move a lateral em direcao ao alvo, limitada pela velocidade
            # lateral, proporcional a velocidade atual do carro.
            # Com o safety car a fila ja tem regras proprias, e a troca lenta
            # de faixa impede o segundo colocado de se juntar a ela.
            opening = (
                standing_start
                and car.distance_m - car.start_line_m < ASSUMED_OPENING_M
                and not (safety_car is not None and safety_car.active)
            )
            max_step_lat = lane_change_speed_ms(car.speed_ms) * dt_s
            if car.overtaking is None and cruising:
                max_step_lat = min(max_step_lat, ASSUMED_RETURN_LATERAL_MS * dt_s)
            if opening:
                max_step_lat = min(max_step_lat, ASSUMED_OPENING_LATERAL_MS * dt_s)
            delta = car.target_lateral_m - car.lateral_m
            lateral = car.lateral_m + max(-max_step_lat, min(max_step_lat, delta))
            if lateral != car.lateral_m:
                car.lateral_m = _limit_lateral_move(
                    car, lateral, visible, race_distance, lap_length
                )
            car.clamp_lateral(track.bounds_at(car.distance_m))

            # (3) velocidade longitudinal: acelera/freia em direcao ao teto.
            # O teto e reduzido por ``speed_scale`` (pneu, combustivel, clima).
            # Os limites dependem da velocidade (downforce), como no ADR 0015.
            target = _ceiling_at(cum, ceiling, car.distance_m) * car.speed_scale
            # Se vai entrar no pit lane, desacelera gradualmente nos ultimos 80 metros:
            if (
                car.pit_request is not None
                and 0 < car.pit_request.entry_distance_m - car.distance_m <= 80.0
            ):
                dist_to_entry = car.pit_request.entry_distance_m - car.distance_m
                pit_entry_speed = pit_parameters.speed_limit_kmh / 3.6
                target = min(
                    target,
                    pit_entry_speed + (target - pit_entry_speed) * (dist_to_entry / 80.0)
                )
            own_target = target
            # SC, VSC e vermelha: sem vacuo, erro de freada ou disputa.
            neutralized_field = neutralized or (
                safety_car is not None and safety_car.active
            )
            virtual = neutralized and not red and not (
                safety_car is not None and safety_car.active
            )
            if not neutralized_field and _in_tow(
                car, by_distance, cum, ceiling, lap_length
            ):
                target *= 1.0 + ASSUMED_TOW_GAIN
                own_target = target
            if red:
                target = red_flag.target_speed_ms(car, target, safety_car)
            elif safety_car is not None:
                target = safety_car.target_speed_ms(car, target, cars, race_distance)
            if yellow_zones is not None and not red:
                target = yellow_zones.target_speed_ms(car, target, cars)
            if virtual and not unlapping:
                target = _hold_position_ms(car, target, cars, lap_length)
            if own_target > 0:
                car.control_limit = min(1.0, target / own_target)
            if victim is not None:
                target = max(
                    target,
                    driver_errors.speed_floor_ms(car.driver_id, victim.speed_ms),
                )
            elif not neutralized_field:
                front = _nearest_ahead_same_lane(
                    car, by_distance, race_distance, lap_length
                )
                if (
                    driver_errors is not None
                    and front is not None
                    and rng is not None
                    and (
                        not standing_start
                        or car.distance_m - car.start_line_m >= ASSUMED_START_ZONE_M
                    )
                    and (yellow_zones is None or not yellow_zones.inside(car.distance_m))
                    and _ceiling_at(
                        cum,
                        ceiling,
                        car.distance_m + driver_errors.parameters.braking_lookahead_m,
                    )
                    < driver_errors.parameters.braking_drop
                    * _ceiling_at(cum, ceiling, car.distance_m)
                ):
                    driver_errors.consider(
                        car,
                        front,
                        _forward_gap(car.distance_m, front.distance_m, lap_length)
                        - (front.length_m + car.length_m) / 2.0,
                        rng,
                        1.0 if contact_risk is None else contact_risk(),
                        time_s,
                    )
                if front is not None:
                    free = (
                        _forward_gap(car.distance_m, front.distance_m, lap_length)
                        - (front.length_m + car.length_m) / 2.0
                        - ASSUMED_FOLLOW_GAP_M
                    )
                    braking = (
                        ASSUMED_OPENING_BRAKING_MS2
                        if opening
                        else ASSUMED_FOLLOW_BRAKING_MS2
                    )
                    target = min(
                        target,
                        sqrt(
                            front.speed_ms**2
                            + 2.0 * braking * max(0.0, free)
                        ),
                    )
            speed = car.speed_ms
            if speed < target:
                car.speed_ms = min(target, speed + physics.accel_limit_ms2(speed) * dt_s)
            elif speed > target:
                car.speed_ms = max(target, speed - physics.brake_limit_ms2(speed) * dt_s)

            # (4) avanco com exclusao: usa a faixa lateral JA atualizada, entao
            # um carro que saiu da esteira do da frente deixa de ser bloqueado.
            proposed = car.distance_m + car.speed_ms * dt_s
            ahead = _nearest_ahead_same_lane(car, visible, race_distance, lap_length)
            if ahead is not None:
                gap = _forward_gap(car.distance_m, ahead.distance_m, lap_length)
                limit = _follow_limit_m(car, ahead, gap, dt_s)
                if proposed > limit:
                    proposed = limit
                    car.speed_ms = min(car.speed_ms, ahead.speed_ms)
                    car.speed_ms = min(car.speed_ms, ahead.speed_ms)
            # O planejamento considera faixas; a ultima barreira usa os mesmos
            # corpos projetados em qualquer direcao, inclusive durante a troca.
            proposed, lateral, touched = _limit_projected_motion(
                track, car, start_distance, start_lateral, proposed,
                car.lateral_m, solid, race_distance,
                pose_cache=projected_poses,
            )
            car.lateral_m = lateral
            if red:
                proposed = red_flag.limit_distance_m(car, proposed)
            if proposed < start_distance + car.speed_ms * dt_s - 1e-7:
                realized = max(0.0, (proposed-start_distance)/dt_s)
                # Numa curva os retangulos se tocam so pela diferenca de rumo.
                # O avanco do passo e contido, mas o carro nao precisa ficar
                # mais lento que quem o bloqueia: zerar a velocidade derrubava
                # o carro a quase parado atras de alguem em movimento.
                if touched:
                    realized = max(
                        realized, min(by_id[other].speed_ms for other in touched)
                    )
                car.speed_ms = min(car.speed_ms, realized)
            request = car.pit_request
            if request is not None and proposed >= request.entry_distance_m:
                if pit_lane is None:
                    raise ValueError("pedido de parada sem geometria de pit lane")
                # Apenas bloqueia se outro carro acabou de ingressar no mesmo exato instante (marco zero):
                entry_blocked = any(
                    other is not car
                    and not other.retired
                    and other.pit_state is not None
                    and other.pit_state.path_distance_m < 0.1
                    for other in cars
                )
                if entry_blocked:
                    car.distance_m = max(
                        start_distance, request.entry_distance_m - 0.1
                    )
                    car.speed_ms = min(car.speed_ms, pit_parameters.speed_limit_kmh / 3.6)
                    _notify_motion(car, on_motion, start_distance, start_speed, dt_s, time_s)
                    continue
                travel_s = max(
                    0.0,
                    (request.entry_distance_m - car.distance_m)
                    / max(car.speed_ms, 1e-9),
                )
                car.distance_m = request.entry_distance_m
                _notify_motion(
                    car,
                    on_motion,
                    start_distance,
                    start_speed,
                    travel_s,
                    time_s - dt_s + travel_s,
                )
                if car.retired:
                    continue
                car.target_lateral_m = car.lateral_m
                car.overtaking = None
                if red:
                    car.speed_ms = min(car.speed_ms, pit_parameters.speed_limit_kmh / 3.6)
                    red_flag.enter(car)
                    continue
                car.pit_state = PitLaneState()
                car.speed_ms = min(car.speed_ms, pit_parameters.speed_limit_kmh / 3.6)
                if on_pit_event is not None:
                    on_pit_event(car, "entry", time_s - dt_s + travel_s)
                _advance_pit_lane(
                    car,
                    cars,
                    pit_lane,
                    pit_parameters,
                    max(0.0, dt_s - travel_s),
                    time_s,
                    on_pit_event,
                    race_distance, on_motion,
                )
            else:
                car.distance_m = proposed
                _notify_motion(car, on_motion, start_distance, start_speed, dt_s, time_s)

            if car.pit_state is None:
                projected_poses[car.driver_id] = _projected_rectangle(track, car, car.distance_m)

            # Volta concluida: avisa o orquestrador (pneu, combustivel, clima
            # atualizam ``speed_scale`` do carro para a proxima volta).
            completed = int(car.distance_m // lap_length)
            if not car.retired and on_lap_complete is not None and completed > laps_done[car.driver_id]:
                laps_done[car.driver_id] = completed
                if completed <= total_laps:
                    on_lap_complete(car, completed)

        # (5) colisao: pares lado a lado com corpos rocando podem se tocar.
        # Sob neutralizacao nao ha contato de disputa: o pelotao anda em fila.
        # Na zona de largada parada tambem nao: o grid parte emparelhado e lento,
        # e os carros se tocariam ao se desenrolar, gerando abandonos irreais.
        # A supressao e por par (dentro de ``_resolve_collisions``): vale
        # enquanto QUALQUER dos dois ainda esta na zona, para um retardatario
        # agrupado nao colidir so porque o lider ja saiu dela.
        field_neutralized = (red_flag is not None and red_flag.active) or neutralized_lap is not None and any(
            neutralized_lap(int(c.distance_m // lap_length) + 1)
            for c in cars
            if not c.retired and c.distance_m < race_distance
        )
        start_zone_m = ASSUMED_START_ZONE_M if standing_start else 0.0
        if not field_neutralized:
            _resolve_collisions(
                cars, race_distance, aggression_by_id, rng, dt_s, start_zone_m,
                lap_length, track=track, previous=previous, tracker=contact_tracker,
                events=contact_events, time_s=time_s,
                risk_multiplier=1.0 if contact_risk is None else contact_risk(),
            )
            if driver_errors is not None:
                _end_errors_on_impact(track, by_id, driver_errors)
        else:
            contact_tracker.active.clear()

        sample = FieldSample(time_s, tuple(_frozen(c) for c in order))
        samples.append(sample)
        if on_sample is not None:
            on_sample(sample)
        steps += 1
    return tuple(samples)


def _forward_gap(origin: float, destination: float, lap_length_m: float) -> float:
    """Distancia para a frente no anel, sem alterar o progresso da corrida."""

    return (destination - origin) % lap_length_m


def _limit_projected_motion(track, car, start_distance, start_lateral,
                            proposed_distance, proposed_lateral, cars, race_distance_m,
                            *, pose_cache=None):
    """Percorra o movimento e limite a primeira entrada em outro corpo.

    A exclusao consulta XY e retangulos orientados, preservando o eixo
    classificatorio original. Subpassos de no maximo meia largura reduzem
    atravessamentos entre extremos livres. Estados inicialmente invalidos nao
    sao reparados por salto; sao tratados pelo detector de contato.
    """
    probe = replace(car, distance_m=start_distance, lateral_m=start_lateral)
    start_pose = _projected_rectangle(track, probe, start_distance)
    travel = abs(proposed_distance-start_distance) + abs(proposed_lateral-start_lateral)
    reach = travel * 2 + hypot(car.length_m, car.width_m)
    neighbors = []
    rear_neighbors = []
    for other in cars:
        if (other is car or other.retired or other.pit_state is not None
                or other.distance_m >= race_distance_m):
            continue
        pose = (pose_cache.get(other.driver_id) if pose_cache is not None else None)
        if pose is None:
            pose = _projected_rectangle(track, other, other.distance_m)
        if hypot(pose[0]-start_pose[0], pose[1]-start_pose[1]) > reach + other.length_m:
            continue
        if _rectangles_overlap(probe, start_pose, other, pose):
            continue
        if _signed_gap(start_distance, other.distance_m, track.lap_length_m) < 0:
            rear_neighbors.append((other, pose))
            continue
        neighbors.append((other, pose))
    # Um carro traseiro restringe a troca lateral, nao o avanco do lider. O
    # seguidor reagira ao lider atualizado ao ser processado neste passo.
    # Misturar as duas restricoes cria espera circular em curvas apertadas.
    rear_touched = set()
    if rear_neighbors and proposed_lateral != start_lateral:
        def rear_hits(fraction):
            probe.lateral_m = start_lateral + (proposed_lateral-start_lateral)*fraction
            pose = _projected_rectangle(track, probe, start_distance)
            return {other.driver_id for other, other_pose in rear_neighbors
                    if _rectangles_overlap(probe, pose, other, other_pose)}

        lateral_steps = max(1, ceil(abs(proposed_lateral-start_lateral)/max(.25, car.width_m/2)))
        last_clear = 0.0
        for index in range(1, lateral_steps+1):
            fraction = index/lateral_steps
            rear_touched = rear_hits(fraction)
            if rear_touched:
                lo, hi = last_clear, fraction
                for _ in range(16):
                    mid = (lo+hi)/2
                    if rear_hits(mid):
                        hi = mid
                    else:
                        lo = mid
                proposed_lateral = start_lateral + (proposed_lateral-start_lateral)*lo
                break
            last_clear = fraction
    if not neighbors:
        return proposed_distance, proposed_lateral, rear_touched

    def hits(fraction, lateral_target):
        probe.lateral_m = start_lateral + (lateral_target-start_lateral)*fraction
        distance = start_distance + (proposed_distance-start_distance)*fraction
        pose = _projected_rectangle(track, probe, distance)
        return {other.driver_id for other, other_pose in neighbors
                if _rectangles_overlap(probe, pose, other, other_pose)}

    steps = max(1, ceil(travel / max(0.25, car.width_m / 2)))
    last = 0.0
    for index in range(1, steps+1):
        fraction = index/steps
        touched = hits(fraction, proposed_lateral)
        if touched:
            # Bloqueio lateral permite continuar na faixa atual quando o
            # percurso longitudinal esta livre; evita parar toda a fila.
            if proposed_lateral != start_lateral and all(
                not hits(k/steps, start_lateral) for k in range(1, steps+1)
            ):
                return proposed_distance, start_lateral, touched
            lo, hi = last, fraction
            for _ in range(16):
                mid = (lo+hi)/2
                if hits(mid, proposed_lateral):
                    hi = mid
                else:
                    lo = mid
            return (start_distance+(proposed_distance-start_distance)*lo,
                    start_lateral+(proposed_lateral-start_lateral)*lo, touched)
        last = fraction
    return proposed_distance, proposed_lateral, set()


def _projected_rectangle(
    track: TrackSpace, car: CarSpaceState, distance_m: float
) -> tuple[float, float, float, float]:
    """Centro em metros e normal unitaria, como na projecao do frontend.

    A distancia de corrida permanece no eixo original: so a consulta espacial
    usa a escala media XY. Normalizar a normal interpolada corresponde ao
    desenho dos corpos; a geometria e a calibracao nao sao reparametrizadas.
    """
    d = distance_m % track.lap_length_m
    points = track.points
    lo, hi = 0, len(points) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if points[mid].distance_m < d:
            lo = mid + 1
        else:
            hi = mid
    a, b = points[max(1, lo) - 1], points[max(1, lo)]
    span = b.distance_m - a.distance_m
    f = (d - a.distance_m) / span if span > 0 else 0.0
    nx = a.nx + (b.nx - a.nx) * f
    ny = a.ny + (b.ny - a.ny) * f
    length = hypot(nx, ny)
    if length <= 1e-12:
        nx, ny = a.nx, a.ny
    else:
        nx, ny = nx / length, ny / length
    return (
        (a.cx + (b.cx - a.cx) * f) / track.xy_per_metre + nx * car.lateral_m,
        (a.cy + (b.cy - a.cy) * f) / track.xy_per_metre + ny * car.lateral_m,
        nx,
        ny,
    )


def _rectangles_overlap(
    a: CarSpaceState, pose_a: tuple[float, float, float, float],
    b: CarSpaceState, pose_b: tuple[float, float, float, float],
) -> bool:
    """Intersecao estrita de retangulos orientados; tangencia e permitida."""
    x, y, nx, ny = pose_a
    bx, by, mx, my = pose_b
    dx, dy = bx - x, by - y
    for ax, ay in ((nx, ny), (-ny, nx), (mx, my), (-my, mx)):
        radius_a = (abs(ax * nx + ay * ny) * a.width_m / 2
                    + abs(-ax * ny + ay * nx) * a.length_m / 2)
        radius_b = (abs(ax * mx + ay * my) * b.width_m / 2
                    + abs(-ax * my + ay * mx) * b.length_m / 2)
        if abs(dx * ax + dy * ay) >= radius_a + radius_b - 1e-9:
            return False
    return True


def _limit_projected_advance(
    track: TrackSpace, car: CarSpaceState, ahead: CarSpaceState, proposed: float
) -> float:
    """Limite sobreposicao final com o proximo carro da mesma faixa.

    Busca um limite entre o estado atual livre e a posicao proposta
    sobreposta, supondo uma unica transicao nesse intervalo. Estados ja sobrepostos nao sao corrigidos por teletransporte.
    Este recorte nao detecta atravessamentos entre extremos livres, nem
    substitui a regra de contato ou a exclusao lateral.
    """
    if track.xy_per_metre <= 0:
        return proposed
    ahead_pose = _projected_rectangle(track, ahead, ahead.distance_m)
    end_pose = _projected_rectangle(track, car, proposed)
    # Círculos envolventes evitam SAT e busca binaria para carros distantes.
    reach = (hypot(car.length_m, car.width_m)
             + hypot(ahead.length_m, ahead.width_m)) / 2
    if hypot(end_pose[0] - ahead_pose[0], end_pose[1] - ahead_pose[1]) >= reach:
        return proposed
    if not _rectangles_overlap(car, end_pose, ahead, ahead_pose):
        return proposed
    if _rectangles_overlap(car, _projected_rectangle(track, car, car.distance_m),
                           ahead, ahead_pose):
        return proposed
    lo, hi = car.distance_m, proposed
    # A extremidade livre e conservada; a precisao e de cerca de 5 mm para
    # um avanco de 20 m, sem custo de dezenas de projecoes por contato.
    for _ in range(12):
        mid = (lo + hi) / 2
        if _rectangles_overlap(car, _projected_rectangle(track, car, mid),
                               ahead, ahead_pose):
            hi = mid
        else:
            lo = mid
    return lo


def _signed_gap(origin: float, destination: float, lap_length_m: float) -> float:
    """Separacao local assinada; uma volta inteira nao separa corpos na pista."""

    return (destination - origin + lap_length_m / 2) % lap_length_m - lap_length_m / 2


def _front_to_back(
    cars: list[CarSpaceState], lap_length_m: float, race_distance_m: float
) -> list[CarSpaceState]:
    """Corte o anel na maior folga e processe cada pelotao da frente para tras.

    Isso faz um retardatario ser atualizado antes do carro que o alcanca, sem
    confundir posicao fisica com voltas completas. O corte deixa de assegurar
    essa ordem se o pelotao ocupar todo o anel; esse caso nao cabe neste modelo.
    Desempates por ID tornam a ordem independente da lista de entrada.
    """

    active = sorted(
        (c for c in cars if not c.retired and c.pit_state is None
         and c.distance_m < race_distance_m),
        key=lambda c: (c.distance_m % lap_length_m, c.driver_id),
    )
    if not active:
        return sorted(cars, key=lambda c: c.driver_id)
    gaps = [
        _forward_gap(active[i].distance_m, active[(i + 1) % len(active)].distance_m,
                     lap_length_m)
        for i in range(len(active))
    ]
    cut = max(range(len(active)), key=gaps.__getitem__)
    ordered = list(reversed(active[cut + 1:] + active[:cut + 1]))
    active_ids = {id(c) for c in active}
    ordered.extend(sorted((c for c in cars if id(c) not in active_ids),
                          key=lambda c: c.driver_id))
    return ordered


def _limit_lateral_move(
    car: CarSpaceState,
    lateral: float,
    cars: list[CarSpaceState],
    race_distance_m: float,
    lap_length_m: float,
) -> float:
    """Nao atravesse lateralmente um corpo ja emparelhado no anel.

    Estados iniciais ja sobrepostos nao sao reparados por teletransporte: o
    bloqueio se aplica aos pares que iniciam o movimento com folga valida.
    """

    for other in cars:
        if (other is car or other.retired or other.pit_state is not None
                or other.distance_m >= race_distance_m):
            continue
        if abs(_signed_gap(car.distance_m, other.distance_m, lap_length_m)) >= (
            car.length_m + other.length_m
        ) / 2:
            continue
        width = (car.width_m + other.width_m) / 2
        # Arredondamento em ponto flutuante nao deve trazer a folga de volta
        # para dentro do limiar estrito de rocamento.
        clearance = width + ASSUMED_RUBBING_MARGIN_M + 1e-9
        # Parar exatamente na largura dos corpos os prenderia dentro da zona
        # de rocamento e fabricaria sorteios de contato a cada passo. Preserve a
        # margem existente; se ja estiver nela, nao teletransporte o carro.
        if car.lateral_m <= other.lateral_m - width:
            lateral = min(lateral, max(car.lateral_m, other.lateral_m - clearance))
        elif car.lateral_m >= other.lateral_m + width:
            lateral = max(lateral, min(car.lateral_m, other.lateral_m + clearance))
    return lateral


def _side_by_side(a: CarSpaceState, b: CarSpaceState, lap_length_m: float | None = None) -> bool:
    """Se os dois carros se sobrepoem longitudinalmente (andam emparelhados)."""

    gap = (b.distance_m - a.distance_m if lap_length_m is None else
           _signed_gap(a.distance_m, b.distance_m, lap_length_m))
    # Subtrair distancias acumuladas grandes introduz erro de arredondamento:
    # dois carros em fila com exatos 5 m de intervalo nao estao lado a lado.
    return abs(gap) < (a.length_m + b.length_m) / 2.0 - 1e-7


def _rubbing(a: CarSpaceState, b: CarSpaceState, lap_length_m: float | None = None) -> bool:
    """Se os corpos quase se encostam lateralmente estando emparelhados."""

    lateral_clearance = abs(a.lateral_m - b.lateral_m) - (a.width_m + b.width_m) / 2.0
    return _side_by_side(a, b, lap_length_m) and lateral_clearance < ASSUMED_RUBBING_MARGIN_M


def _resolve_collisions(
    cars: list[CarSpaceState],
    race_distance_m: float,
    aggression_by_id: dict[str, float],
    rng: RandomSource | None,
    dt_s: float,
    start_zone_m: float = 0.0,
    lap_length_m: float | None = None,
    *,
    track: TrackSpace | None = None,
    previous: dict[str, CarSpaceState] | None = None,
    tracker: ContactTracker | None = None,
    events: list[dict] | None = None,
    time_s: float = 0.0,
    risk_multiplier: float = 1.0,
) -> None:
    """Detecte corpos, registre o episodio e avalie sua consequencia uma vez.

    O motor sempre fornece ``track``. A projeção retilinea sem pista permite
    testes unitarios da regra, inclusive de pares separados por uma volta.
    A zona de largada preserva a supressao de acidentes preexistente.
    Tocar lentamente nao e o mesmo que sofrer um impacto de alta energia.
    ``risk_multiplier`` vai para ``contact_consequence`` (agua na pista).
    """
    tracker = tracker if tracker is not None else ContactTracker()
    active = sorted(
        (c for c in cars if not c.retired and c.pit_state is None and c.distance_m < race_distance_m),
        key=lambda c: c.driver_id,
    )

    def pose(car, distance=None):
        distance = car.distance_m if distance is None else distance
        if track is not None:
            return _projected_rectangle(track, car, distance)
        return distance, car.lateral_m, 0.0, 1.0

    poses = {c.driver_id: pose(c) for c in active}
    nearby = set()
    for i in range(len(active)):
        for j in range(i + 1, len(active)):
            a, b = active[i], active[j]
            if a.retired or b.retired:
                continue
            if (
                a.distance_m - a.start_line_m < start_zone_m
                or b.distance_m - b.start_line_m < start_zone_m
            ):
                continue
            pa, pb = poses[a.driver_id], poses[b.driver_id]
            if track is None and lap_length_m is not None:
                pb = (pa[0] + _signed_gap(a.distance_m, b.distance_m, lap_length_m), *pb[1:])
            clearance = ASSUMED_CONTACT.episode_clearance_m
            if hypot(pa[0] - pb[0], pa[1] - pb[1]) > (
                hypot(a.length_m, a.width_m) + hypot(b.length_m, b.width_m)
            ) / 2 + clearance:
                continue
            pair = (a.driver_id, b.driver_id)
            if _rectangles_overlap(replace(a, length_m=a.length_m + clearance,
                                          width_m=a.width_m + clearance), pa,
                                   replace(b, length_m=b.length_m + clearance,
                                           width_m=b.width_m + clearance), pb):
                nearby.add(pair)
            if not _rectangles_overlap(a, pa, b, pb):
                continue
            episode = tracker.enter(pair)
            if episode is None:
                continue
            # Velocidade normal relativa no eixo de menor penetracao. A
            # velocidade absoluta ao redor da pista nao determina a gravidade.
            axes = ((pa[2], pa[3]), (-pa[3], pa[2]),
                    (pb[2], pb[3]), (-pb[3], pb[2]))
            dx, dy = pb[0] - pa[0], pb[1] - pa[1]
            def penetration(axis):
                ax, ay = axis
                def radius(car, p):
                    return (abs(ax*p[2] + ay*p[3])*car.width_m
                            + abs(-ax*p[3] + ay*p[2])*car.length_m) / 2
                return radius(a, pa) + radius(b, pb) - abs(dx*ax + dy*ay)
            normal = min(axes, key=penetration)
            def velocity(car, p):
                old = previous.get(car.driver_id) if previous else None
                lateral_speed = ((car.lateral_m-old.lateral_m)/dt_s
                                 if old is not None and dt_s > 0 else 0.0)
                # A velocidade fisica ja vem do integrador. Diferenciar XY
                # novamente converteria as irregularidades da polilinha em
                # energia de impacto, duplicando distorcoes da geometria mockada.
                return (car.speed_ms*p[3] + lateral_speed*p[2],
                        -car.speed_ms*p[2] + lateral_speed*p[3])
            va, vb = velocity(a, pa), velocity(b, pb)
            orientation = 1.0 if dx*normal[0] + dy*normal[1] >= 0 else -1.0
            closing = max(0.0, ((va[0]-vb[0])*normal[0]
                                + (va[1]-vb[1])*normal[1])*orientation)
            if previous and a.driver_id in previous and b.driver_id in previous:
                old_a, old_b = previous[a.driver_id], previous[b.driver_id]
                if _rectangles_overlap(old_a, pose(old_a), old_b, pose(old_b)):
                    # Nao invente um novo impacto a partir de um estado que
                    # ja nasceu sobreposto; registre o toque para diagnostico.
                    closing = 0.0
            agg_a = aggression_by_id.get(a.driver_id, 1.0)
            agg_b = aggression_by_id.get(b.driver_id, 1.0)
            label = f"collision:{a.driver_id}:{b.driver_id}:episode:{episode}"
            consequence = contact_consequence(
                closing, (agg_a + agg_b)/2, rng, label, risk_multiplier=risk_multiplier
            )
            retired_ids = []
            if consequence.retires:
                total = agg_a + agg_b
                assert rng is not None
                victim = a if rng.uniform01(f"{label}:culprit") < (agg_a/total if total else 0.5) else b
                victim.retired = True
                victim.retired_time_s = time_s
                retired_ids.append(victim.driver_id)
            if events is not None:
                events.append({"time_ms": round(time_s*1000, 3), "driver_ids": list(pair),
                               "lap": max(1, int(min(a.distance_m,b.distance_m) / lap_length_m)+1)
                               if lap_length_m else 1,
                               "episode": episode, "kind": consequence.kind,
                               "detection": "overlap",
                               "closing_speed_ms": round(closing, 6),
                               "retired_driver_ids": retired_ids})
    tracker.retain(nearby)


def _lane_decision(
    car: CarSpaceState,
    by_id: dict[str, CarSpaceState],
    by_distance: list[CarSpaceState],
    ceilings: dict[str, tuple[list[float], list[float]]],
    race_distance_m: float,
    usable_m: float,
    aggression: float,
    lap_length_m: float,
    home_m: float = 0.0,
) -> float:
    """Faixa lateral que o carro deve buscar neste passo.

    A manobra tem compromisso: uma vez iniciada (``car.overtaking``), o atacante
    mantem a faixa de ataque ate ficar na frente com folga, em vez de reavaliar
    do zero a cada passo -- o que o faria oscilar ao lado do adversario sem nunca
    passar. Sem bloqueio a frente e sem manobra ativa, converge ao centro.
    """

    # Manobra em andamento: segue atacando ate completar a passagem.
    if car.overtaking is not None:
        target = by_id.get(car.overtaking)
        clearance = (
            (car.length_m + target.length_m) / 2.0 if target is not None else 0.0
        )
        done = (
            target is None
            or target.pit_state is not None
            or target.distance_m >= race_distance_m
            or target.retired
            or _signed_gap(car.distance_m, target.distance_m, lap_length_m) <= -clearance
        )
        if done:
            car.overtaking = None
            return _safe_center(car, by_distance, race_distance_m, usable_m, lap_length_m, home_m)
        gap = _signed_gap(car.distance_m, target.distance_m, lap_length_m)
        my_free = _ceiling_at(*ceilings[car.driver_id], target.distance_m)*car.speed_scale
        target_free = _ceiling_at(*ceilings[target.driver_id], target.distance_m)*target.speed_scale
        # Uma oportunidade perdida nao e compromisso de perseguir o mesmo
        # carro pela volta inteira. Emparelhado, mantenha o espaco ate poder
        # retornar sem atravessar o outro corpo.
        if (gap > ASSUMED_PASS_ABORT_GAP_M
                or (gap > 2 * clearance and my_free < ASSUMED_PASS_GIVE_UP_RATIO * target_free)):
            car.overtaking = None
            return _safe_center(car, by_distance, race_distance_m, usable_m, lap_length_m, home_m)
        side = car.overtaking_side or (
            1.0 if car.lateral_m >= target.lateral_m else -1.0
        )
        reach = car.width_m * (0.8 + 0.4 * aggression)
        candidate = max(-usable_m, min(usable_m, target.lateral_m + side * reach))
        # O compromisso existente nao revalida o corredor a cada passo.
        return candidate

    ahead = _nearest_ahead_same_lane(car, by_distance, race_distance_m, lap_length_m)
    if ahead is None:
        return _safe_center(car, by_distance, race_distance_m, usable_m, lap_length_m, home_m)
    gap = _forward_gap(car.distance_m, ahead.distance_m, lap_length_m)
    if gap > ASSUMED_FOLLOW_TRIGGER_M:
        return _safe_center(car, by_distance, race_distance_m, usable_m, lap_length_m, home_m)
    # O seguidor pode ter sido freado ate a velocidade do lider pela exclusao.
    # Seu teto efetivo em pista livre ainda revela se existe vantagem para passar.
    # Compare ambos na mesma posicao para nao criar vantagem apenas porque o
    # carro da frente ja chegou ao trecho mais lento de uma curva.
    my_ceiling = _ceiling_at(*ceilings[car.driver_id], ahead.distance_m) * car.speed_scale
    ahead_ceiling = _ceiling_at(*ceilings[ahead.driver_id], ahead.distance_m) * ahead.speed_scale
    if my_ceiling <= ahead_ceiling:
        # Tetos iguais nao revelam uma fila: o lider pode estar limitado por
        # outro carro. So trate isso como oportunidade quando o par da frente
        # estiver na folga minima longitudinal existente. Consultar o teto do
        # atacante na posicao do lider evita confundir aproximacao de curva com
        # diferenca de ritmo entre posicoes distintas. Nao infere outros motivos
        # para reducao de velocidade.
        obstruction = _nearest_ahead_same_lane(ahead, by_distance, race_distance_m, lap_length_m)
        minimum_gap = (ahead.length_m + obstruction.length_m) / 2 if obstruction else 0.0
        queued = (obstruction is not None
                  and _forward_gap(ahead.distance_m, obstruction.distance_m, lap_length_m)
                  <= minimum_gap + 1e-7)
        if not queued or my_ceiling <= ahead.speed_ms:
            return car.lateral_m

    reach = car.width_m * (0.8 + 0.4 * aggression)
    for side in (1.0, -1.0):
        candidate = max(-usable_m, min(usable_m, ahead.lateral_m + side * reach))
        if _side_is_clear(car, candidate, by_distance, race_distance_m, lap_length_m):
            # Compromete-se com a ultrapassagem deste carro.
            car.overtaking = ahead.driver_id
            car.overtaking_side = side
            return candidate
    return car.lateral_m


def _safe_center(
    car: CarSpaceState,
    by_distance: list[CarSpaceState],
    race_distance_m: float,
    usable_m: float,
    lap_length_m: float,
    home_m: float = 0.0,
) -> float:
    """Alvo lateral mais proximo de ``home_m`` (a linha do piloto) sem invadir um carro emparelhado.

    Um carro livre tende ao centro (``0``), mas se outro carro esta emparelhado
    longitudinalmente entre ele e o centro, parar junto a esse carro em vez de
    atravessa-lo evita o contato irreal da largada (dois carros da mesma fileira
    indo ao centro ao mesmo tempo). Mantem o deslocamento atual quando o caminho
    ao centro nao esta livre.
    """

    min_gap = (car.width_m + ASSUMED_CAR_WIDTH_M) / 2.0 + ASSUMED_RUBBING_MARGIN_M
    target = home_m
    for other in by_distance:
        if other.driver_id == car.driver_id or other.retired:
            continue
        if other.distance_m >= race_distance_m:
            continue
        if not _side_by_side(car, other, lap_length_m):
            continue
        # Outro carro entre a posicao atual e o centro, do lado do movimento.
        if car.lateral_m > home_m and other.lateral_m < car.lateral_m:
            target = max(target, other.lateral_m + min_gap)
        elif car.lateral_m < home_m and other.lateral_m > car.lateral_m:
            target = min(target, other.lateral_m - min_gap)
    # Nao ultrapassa a borda nem se afasta da linha alem de onde esta.
    if car.lateral_m >= home_m:
        target = max(home_m, min(car.lateral_m, min(usable_m, target)))
    else:
        target = min(home_m, max(car.lateral_m, max(-usable_m, target)))
    return target


def _side_is_clear(
    car: CarSpaceState,
    candidate_lateral_m: float,
    by_distance: list[CarSpaceState],
    race_distance_m: float,
    lap_length_m: float,
) -> bool:
    """Verifique a faixa e a chegada de carros traseiros a velocidade constante.

    O horizonte e o tempo necessario para atingir o alvo na velocidade lateral
    maxima ja assumida pelo motor. Durante esse tempo o carro percorre a lateral
    linearmente e os demais mantem lateral e velocidades longitudinais atuais.
    Nao e garantia contra aceleracoes, outras mudancas de faixa ou geometria
    cartesiana divergente do eixo; tambem conserva a janela estatica existente.
    Esta consulta ocorre na escolha inicial da passagem, nao durante a manobra
    comprometida nem no retorno ao centro.
    """

    probe = CarSpaceState(
        driver_id=car.driver_id,
        distance_m=car.distance_m,
        lateral_m=candidate_lateral_m,
        length_m=car.length_m,
        width_m=car.width_m,
    )
    displacement = candidate_lateral_m - car.lateral_m
    duration_s = abs(displacement) / lane_change_speed_ms(car.speed_ms)
    for other in by_distance:
        if other.driver_id == car.driver_id:
            continue
        if other.retired or other.pit_state is not None or other.distance_m >= race_distance_m:
            continue
        longitudinal_gap = _signed_gap(car.distance_m, other.distance_m, lap_length_m)
        if -car.length_m <= longitudinal_gap <= ASSUMED_PASS_CLEAR_AHEAD_M:
            if _same_lane(probe, other):
                return False
        # A regra adicional trata carros que se aproximam por tras. Os pares
        # ja lado a lado ou a frente continuam sob a regra espacial existente.
        if longitudinal_gap >= -car.length_m or other.speed_ms <= car.speed_ms:
            continue
        if duration_s == 0:
            continue
        # Intervalo em que as faixas laterais se sobrepoem, incluindo a
        # travessia ate o alvo; ele pode ser menor que o tempo total da manobra.
        half_width = (car.width_m + other.width_m) / 2
        t1 = (other.lateral_m - half_width - car.lateral_m) / displacement * duration_s
        t2 = (other.lateral_m + half_width - car.lateral_m) / displacement * duration_s
        start = max(0.0, min(t1, t2))
        end = min(duration_s, max(t1, t2))
        if start >= end:
            continue
        relative_speed = other.speed_ms - car.speed_ms
        gap_start = longitudinal_gap + relative_speed * start
        gap_end = longitudinal_gap + relative_speed * end
        half_length = (car.length_m + other.length_m) / 2
        if min(gap_start, gap_end) < half_length and max(gap_start, gap_end) > -half_length:
            return False
    return True


#: Emparelhado com sobreposicao, o de tras anda nesta fracao do ritmo do outro.
_OVERLAP_YIELD_RATIO = 0.9


def _follow_limit_m(
    car: CarSpaceState, ahead: CarSpaceState, gap_m: float, dt_s: float
) -> float:
    """Ate onde ``car`` pode avancar neste passo sem entrar em ``ahead``.

    Se os dois ja se sobrepoem (encostaram lado a lado), parar em seco faria o
    carro frear de repente no meio da pista: ele segue um pouco mais devagar que
    o outro, ate se separarem.
    """

    limit = car.distance_m + gap_m - (ahead.length_m + car.length_m) / 2.0
    if limit >= car.distance_m - 1e-6:
        return max(car.distance_m, limit)
    return car.distance_m + _OVERLAP_YIELD_RATIO * ahead.speed_ms * dt_s


def _nearest_ahead_same_lane(
    car: CarSpaceState,
    by_distance: list[CarSpaceState],
    race_distance_m: float,
    lap_length_m: float,
) -> CarSpaceState | None:
    """Carro imediatamente a frente, na mesma faixa lateral; ``None`` se livre.

    Um carro que ja cruzou a linha de chegada sai da pista e deixa de bloquear,
    senao prenderia para sempre quem vinha atras e a corrida nao terminaria.
    """

    best: CarSpaceState | None = None
    best_gap = float("inf")
    for other in by_distance:
        if other.driver_id == car.driver_id:
            continue
        if other.retired:
            continue
        if other.distance_m >= race_distance_m:
            continue
        if not _same_lane(car, other):
            continue
        gap = _forward_gap(car.distance_m, other.distance_m, lap_length_m)
        # Quando uma entrada ja veio sobreposta, escolha um lider estavel em
        # vez de imobilizar os dois por se enxergarem a distancia zero.
        if gap == 0.0 and other.driver_id < car.driver_id:
            continue
        if gap < best_gap:
            best = other
            best_gap = gap
    return best


def _in_tow(
    car: CarSpaceState,
    by_distance: list[CarSpaceState],
    cum: list[float],
    ceiling: list[float],
    lap_length_m: float,
) -> bool:
    """Se ``car`` esta numa reta com alguem logo a frente, de quem pega vacuo."""

    floor = ASSUMED_TOW_STRAIGHT_SHARE * max(ceiling)
    if any(
        _ceiling_at(cum, ceiling, car.distance_m + ahead) < floor
        for ahead in ASSUMED_TOW_LOOKAHEAD_M
    ):
        return False
    return any(
        other is not car
        and not other.retired
        and other.pit_state is None
        and car.length_m
        < _forward_gap(car.distance_m, other.distance_m, lap_length_m)
        <= ASSUMED_TOW_RANGE_M
        and abs(other.lateral_m - car.lateral_m) < ASSUMED_TOW_LATERAL_M
        for other in by_distance
    )


def _end_errors_on_impact(track, by_id, driver_errors: DriverErrors) -> None:
    """Encerre o erro de quem ja alcancou a vitima; ele sai no ritmo dela."""

    for car in by_id.values():
        victim_id = driver_errors.victim_of(car.driver_id)
        if victim_id is None:
            continue
        victim = by_id[victim_id]
        if _rectangles_overlap(
            car,
            _projected_rectangle(track, car, car.distance_m),
            victim,
            _projected_rectangle(track, victim, victim.distance_m),
        ):
            car.speed_ms = min(car.speed_ms, victim.speed_ms)
            driver_errors.finish(car.driver_id)


def _hold_position_ms(
    car: CarSpaceState,
    target_ms: float,
    cars: list[CarSpaceState],
    lap_length_m: float,
) -> float:
    """Sob VSC ninguem passa: perto do da frente, em qualquer faixa, nao anda mais."""

    for other in cars:
        if other is car or other.retired or other.pit_state is not None:
            continue
        gap = _forward_gap(car.distance_m, other.distance_m, lap_length_m)
        # Empate exato: so um dos dois cede, para ambos nao pararem.
        if gap < 1e-9 and other.driver_id > car.driver_id:
            continue
        if gap < ASSUMED_VSC_FOLLOW_GAP_M:
            target_ms = min(target_ms, max(5.0, 0.97 * other.speed_ms))
    return target_ms


def _limited_breakdown(car: CarSpaceState) -> dict | None:
    """Cobre de ``race_control`` o que o limite do passo tira do ritmo proprio.

    Sem isso a perda aparece no painel como aceleracao/freio. So afeta o relato:
    o movimento ja usou o alvo limitado.
    """

    breakdown = car.speed_breakdown
    if breakdown is None or car.control_limit >= 1.0:
        return breakdown
    scale = breakdown["speed_scale"]
    shares = dict(breakdown["delta_shares"])
    shares["race_control"] = round(
        shares.get("race_control", 0.0) + scale * (1.0 - car.control_limit), 6
    )
    return {
        **breakdown,
        "speed_scale": round(scale * car.control_limit, 6),
        "delta_shares": shares,
    }


def _frozen(car: CarSpaceState) -> CarSpaceState:
    """Copia imutavel do estado, para o retrato nao mudar nos passos seguintes."""

    return CarSpaceState(
        driver_id=car.driver_id,
        distance_m=car.distance_m,
        lateral_m=car.lateral_m,
        speed_ms=car.speed_ms,
        length_m=car.length_m,
        width_m=car.width_m,
        target_lateral_m=car.target_lateral_m,
        overtaking=car.overtaking,
        overtaking_side=car.overtaking_side,
        retired=car.retired,
        retired_time_s=car.retired_time_s,
        speed_scale=car.speed_scale,
        pit_request=car.pit_request,
        pit_state=car.pit_state,
        fuel_kg=car.fuel_kg,
        tyre_wear_laps=car.tyre_wear_laps,
        speed_breakdown=_limited_breakdown(car),
        control_limit=car.control_limit,
        team_name=car.team_name,
    )
