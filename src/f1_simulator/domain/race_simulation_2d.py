"""Motor de corrida 2D (ADR 0011): roda a fisica espacial de ``track_space`` e
produz o mesmo ``history`` por volta que o motor por volta, para o frontend e as
corridas salvas lerem sem mudanca.

A fisica continua em ``track_space`` (posicao, ultrapassagem, colisao). Aqui se
converte a trajetoria continua em retratos de fim de volta e se traduzem, para a
moeda espacial do 2D, os efeitos que o motor por volta cobra em tempo:

- desgaste e queima são integrados por movimento; desgaste e massa atuais,
  junto com clima, modulam a velocidade (``speed_scale``);
- as paradas percorrem a pit lane e consomem tempo real no serviço;
- o controle de prova (SC, VSC, amarela, vermelha, relargada) reusa o automato
  de ``race_control``: ``LapEffects`` modula o ``speed_scale`` de todos os
  carros na volta neutralizada, e ``track_space`` segura a fila sem disputa nem
  contato naquelas voltas;
- a bandeira azul nao precisa de aproximacao temporal como no motor por volta:
  no 2D o retardatario ja esta fisicamente atras em ``distance_m``, entao a fila
  o mantem atras do carro que vai dar a volta nele.

Fronteiras (ADR 0011): este e o motor 2D, selecionavel. O resultado continua um
cenario hipotetico, nao comparavel ao historico; a estrategia e as heuristicas
reusadas sao as mesmas do motor por volta. Tudo rotulado em ``assumptions``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, replace

from f1_simulator.domain.attribute_effects import (
    detailed_degradation_factor,
)
from f1_simulator.domain.driver_error import ASSUMED_DRIVER_ERROR, DriverErrors
from f1_simulator.domain.dynamic_usage import (
    DynamicUsageParameters,
    curvature_profile,
    usage_delta,
    usage_reference,
)
from f1_simulator.domain.fuel import FuelPlan, RefuelStopParameters
from f1_simulator.domain.model_parameters import (
    CompoundParameters,
    ModelParameters,
    TrackParameters,
)
from f1_simulator.domain.pit_lane import (
    PitLaneParameters,
    PitStopRequest,
    build_pit_lane,
)
from f1_simulator.domain.race_control import (
    GREEN,
    HEURISTIC_RACE_CONTROL,
    RED,
    SC,
    VSC,
    YELLOW,
    Incident,
    LapEffects,
    RaceControlParameters,
    RaceControlState,
    effects,
    respond,
    step,
)
from f1_simulator.domain.random_source import RandomSource
from f1_simulator.domain.red_flag import (
    ASSUMED_RED_FLAG,
    FORMATION,
    GRID,
    RedFlagProcedure,
)
from f1_simulator.domain.safety_car import (
    ASSUMED_SAFETY_CAR,
    RETURNING,
    SafetyCar,
)
from f1_simulator.domain.spatial_contact import ASSUMED_CONTACT
from f1_simulator.domain.speed_dynamics import (
    CarPhysics,
    GripLapTimes,
    physics_for,
    speed_ceiling,
    steady_lap,
)
from f1_simulator.domain.strategy import (
    OPPORTUNISTIC_FRACTION_RANGE,
    OPPORTUNISTIC_FRACTION_VERSION,
    WEATHER_HESITATION_AGGRESSION_SPAN,
    WEATHER_HESITATION_NOISE_WATER,
    WEATHER_REACTION_MAX_LAPS,
    WEATHER_REACTION_VERSION,
    FuelStatus,
    HeuristicPitStrategy,
    SpatialPitPlanningParameters,
    StrategyState,
    TyreStrategy,
)
from f1_simulator.domain.track_condition import LiveTrackCondition, TrackState
from f1_simulator.domain.track_geometry import TrackGeometry
from f1_simulator.domain.track_space import (
    ASSUMED_CAR_LENGTH_M,
    ASSUMED_CAR_WIDTH_M,
    ASSUMED_FOLLOW_BRAKING_MS2,
    ASSUMED_FOLLOW_GAP_M,
    ASSUMED_LANE_CHANGE_MIN_MS,
    ASSUMED_LANE_CHANGE_MS,
    ASSUMED_LANE_CHANGE_SPEED_RATIO,
    ASSUMED_LINE_AMPLITUDE,
    ASSUMED_LINE_WAVELENGTH_M,
    ASSUMED_LINE_WAVELENGTH_SPREAD_M,
    ASSUMED_OPENING_BRAKING_MS2,
    ASSUMED_OPENING_LATERAL_MS,
    ASSUMED_OPENING_M,
    ASSUMED_PASS_ABORT_GAP_M,
    ASSUMED_RETURN_LATERAL_MS,
    ASSUMED_START_STRAIGHT_M,
    ASSUMED_START_STRAIGHT_SPREAD_M,
    ASSUMED_TOW_GAIN,
    ASSUMED_TOW_RANGE_M,
    ASSUMED_VSC_FOLLOW_GAP_M,
    DRIVER_LINES_VERSION,
    LANE_CHANGE_VERSION,
    OPENING_PACK_VERSION,
    PASS_OPPORTUNITY_VERSION,
    RACECRAFT_VERSION,
    CarSpaceState,
    FieldSample,
    MotionIncrement,
    _ceiling_at,
    build_track_space,
    integrate_field,
    lane_change_speed_ms,
    pit_side_lateral_m,
)
from f1_simulator.domain.tyre_temperature import (
    ASSUMED_TYRE_TEMPERATURE,
    TyreTemperatureParameters,
    hot_wear_factor,
    warmup_grip_factor,
    window_grip_factor,
)
from f1_simulator.domain.tyres import TyreSet, tyre_penalty_ms
from f1_simulator.domain.wet_tyres import (
    ASSUMED_WET_TYRES,
    contact_multiplier,
    crash_multiplier,
    relative_grip,
    wear_factor,
    wet_compound_used,
)
from f1_simulator.domain.yellow_flag import ASSUMED_YELLOW_ZONE, YellowZones

RUNNING = "RUNNING"
RETIRED = "RETIRED"
CONTACT = "CONTACT"
MECHANICAL = "MECHANICAL"
FUEL = "FUEL"
WEATHER = "WEATHER"

#: Chance-base de um carro rodar sozinho por volta com a pista SATURADA (agua
#: 1,0) e o pneu adequado. O risco real por volta e
#: ``base * agua * crash_multiplier(composto, agua, compostura)``: cresce com a
#: agua e dispara com o pneu errado (``crash_multiplier``), e a compostura do
#: piloto o atenua. Com pista seca (agua 0) nao ha risco. So atua no motor 2D,
#: como o abandono mecanico.
#:
#: A v3 (0,00045) ancorava a ordem de grandeza no historico Trotman v128
#: (2004-2024, ``scripts/analyze_wet_incidents.py``): ~1,35 abandonos extras por
#: 1000 voltas de carro com chuva. A v4 reduz para 0,00025 (~0,75 por 1000) por
#: escolha do grupo, que viu abandonos demais; ja nao reproduz o historico.
ASSUMED_WEATHER_CRASH_BASE_PER_LAP = 0.00025
WEATHER_CRASH_PARAMETER_VERSION = "assumed-weather-crash-v4"

#: Quanto da perda de ritmo na chuva um piloto recupera por ponto de
#: agressividade acima de 1,0 (e perde a mais por ponto abaixo). Escolhido, nao
#: medido: na faixa de 0,6 a 1,5 e com chuva custando 20% da velocidade, separa
#: os extremos em cerca de 1%. O risco nao e tocado aqui: o erro de pilotagem ja
#: cresce com a agressividade.
ASSUMED_WET_AGGRESSION_GAIN = 0.05
WET_AGGRESSION_VERSION = "assumed-wet-aggression-v1"


def wet_loss_ms(weather_ms: float, water: float, aggression: float) -> float:
    """Perda por clima da volta ajustada pela agressividade do piloto.

    So atua com agua na pista e sobre perdas: pista seca (inclusive o efeito da
    borracha) e ganhos passam sem mudanca.
    """

    if water <= 0.0 or weather_ms <= 0.0:
        return weather_ms
    return weather_ms * (1.0 - ASSUMED_WET_AGGRESSION_GAIN * (aggression - 1.0))


#: Regra do instante do abandono mecanico e por chuva (ADR 0017). O sorteio
#: continua por volta, no cruzamento da linha da volta ``n``, com o mesmo
#: rotulo e o mesmo risco. Se ``u < risco``, a falha e AGENDADA para a volta
#: ``n + 1`` na fracao ``u / risco``. Condicionada a ``u < risco``, essa fracao
#: e uniforme em [0, 1), entao o ponto sai sem sorteio extra: a sequencia da
#: semente so muda depois do primeiro abandono. O carro para no ponto (como na
#: pane seca), com ``retired_time_s`` interpolado no passo. Heuristica.
RETIREMENT_POINT_VERSION = "retirement-point-v1"

#: Espacamento longitudinal (m) entre posicoes de largada no grid 2D. Cada
#: carro fica numa posicao longitudinal distinta (fila escalonada, nao 2x2),
#: com folga maior que o comprimento do carro para nunca largarem emparelhados
#: -- o que evitaria o contato artificial da largada. Hipotese de apresentacao.
GRID_ROW_SPACING_M = 10.0

#: Deslocamento lateral (m) alternado por posicao, so para o visual de grid
#: (um carro mais a um lado, o proximo ao outro). Pequeno o bastante para caber
#: na pista; como os carros ja estao separados longitudinalmente, nao chegam a
#: roçar. Hipotese de apresentacao.
GRID_LATERAL_OFFSET_M = 2.0


#: Sob SC/VSC o carro e pouco exigido: so esta fracao das quebras sorteadas em
#: ritmo pleno se confirma. Hipotese assumida (neutralized-mechanical-assumed-v1).
ASSUMED_NEUTRALIZED_MECHANICAL_SHARE = 0.25

def _lap_crossing_times_ms(
    samples: tuple[FieldSample, ...],
    driver_id: str,
    lap_length_m: float,
    total_laps: int,
) -> tuple[list[float], bool, int | None, float | None]:
    """Instantes (ms) em que o carro cruza cada volta, e seu desfecho.

    Interpola linearmente o instante em que ``distance_m`` cruza ``k *
    lap_length`` entre dois retratos. Retorna os tempos por volta concluida, se
    o carro abandonou, a volta do abandono e o instante (ms) do abandono.
    """

    times_ms: list[float] = []
    retired = False
    retired_on: int | None = None
    retired_at_ms: float | None = None
    next_lap = 1
    prev = None
    for sample in samples:
        car = next(c for c in sample.cars if c.driver_id == driver_id)
        if prev is not None and next_lap <= total_laps:
            target = next_lap * lap_length_m
            if prev[1] < target <= car.distance_m:
                span = car.distance_m - prev[1]
                f = (target - prev[1]) / span if span > 0 else 0.0
                t_ms = (prev[0] + (sample.time_s - prev[0]) * f) * 1000.0
                times_ms.append(t_ms)
                next_lap += 1
        if car.retired and not retired:
            retired = True
            retired_on = len(times_ms) + 1
            retired_at_ms = (
                car.retired_time_s if car.retired_time_s is not None else sample.time_s
            ) * 1000.0
        prev = (sample.time_s, car.distance_m)
    return times_ms, retired, retired_on, retired_at_ms


#: Cadencia fixa (ms) da amostragem da trajetoria exportada. Um ponto por carro
#: a cada intervalo, mais as transicoes de fase (pista/boxes) e o ultimo. O
#: espacamento temporal uniforme reconstroi um movimento suave no frontend
#: (amostrar por limiar de distancia dava intervalos irregulares e stutter).
TRAJECTORY_SAMPLE_MS = 200.0


def _trajectories_2d(
    samples: tuple[FieldSample, ...],
    driver_ids: list[str],
    race_distance_m: float,
) -> dict[str, list[list[float | None]]]:
    """Trajetoria espacial por carro ao longo do tempo, comprimida p/ o frontend.

    Cada ponto e ``[t_ms, distance_m, lateral_m, speed_kmh, pit_distance_m,
    fuel_kg, tyre_wear_laps, speed_scale, delta_shares]``. Campos de recursos
    ausentes são nulos. O quinto campo é nulo na pista e é a distância no
    caminho aberto nos boxes. Os dois ultimos sao a decomposicao da velocidade
    NO INSTANTE da amostra (``speed_scale`` e a reparticao das fatias
    pneu/combustivel/clima/controle), para o frontend mostrar a
    decomposicao por tick em vez de por volta; sao nulos quando a decomposicao
    nao esta ativa. Mudanças de fase preservam os dois lados da transição,
    inclusive o início/fim do serviço, para a interpolação não apagar o tempo
    parado. Posição longitudinal, deslocamento lateral e velocidade vêm do
    motor, para o frontend exibi-los sem derivar de segmentos. A serie amostra
    os retratos disponiveis a cada ``TRAJECTORY_SAMPLE_MS``, alem das
    transicoes, do primeiro e do ultimo instante. A reproducao usa Hermite
    monotona na pista e interpolacao linear nos boxes.

    Formato de lista (``[t, d, lat, v, pit_d]``) em vez de dict por ponto para encolher
    o JSON; o frontend le por indice. O primeiro ponto (t=0) fixa o grid de
    largada; o ultimo fecha a serie na chegada ou no abandono.
    """

    streamer = _TrajectoryStreamer(driver_ids, race_distance_m)
    for sample in samples:
        streamer.feed(sample)
    streamer.finish()
    return streamer.series


class _TrajectoryStreamer:
    """Converte ``FieldSample`` em trajetoria comprimida, de forma incremental.

    Mantem o mesmo criterio de amostragem de ``_trajectories_2d`` (cadencia fixa
    de ``TRAJECTORY_SAMPLE_MS``, preservacao das transicoes de fase, fechamento
    por abandono/chegada), mas processa os retratos UM A UM em ``feed``, sem
    exigir a sequencia inteira de antemao. Isso permite emitir a trajetoria em
    fatias de tempo enquanto a corrida ainda e calculada (playback incremental):
    alimentar os retratos em ordem e drenar ``take_new`` por janela reconstroi
    exatamente a mesma serie que o processamento de uma vez so -- a equivalencia
    e por construcao, pois a logica de amostragem e unica.

    O estado por carro (``last_t``, ``previous``, ``done``) atravessa as fatias,
    entao um ponto emitido perto da borda de uma janela nao e perdido nem
    duplicado na seguinte.
    """

    def __init__(self, driver_ids: list[str], race_distance_m: float) -> None:
        self.series: dict[str, list[list[float | None]]] = {
            did: [] for did in driver_ids
        }
        self._driver_ids = driver_ids
        self._race_distance_m = race_distance_m
        # Instante do ultimo ponto emitido por carro: a amostragem e por CADENCIA
        # TEMPORAL FIXA (``TRAJECTORY_SAMPLE_MS``), nao por limiar de distancia. O
        # espacamento irregular da amostragem por limiar fazia o avanco por frame
        # oscilar no frontend (stutter visual mesmo com velocidade constante); um
        # passo de tempo uniforme reconstroi um movimento suave.
        self._last_t: dict[str, float | None] = {did: None for did in driver_ids}
        # Maior distancia de corrida ja emitida por carro (campo 1): usada para
        # impedir que o retrocesso da reconstrucao na entrada dos boxes vaze
        # para a trajetoria e faca o contador de voltas recuar (ver ``_push``).
        self._last_distance: dict[str, float | None] = {did: None for did in driver_ids}
        self._done: set[str] = set()
        self._previous: dict[str, tuple[list, str]] = {}
        # Marca de corte por carro: o indice do primeiro ponto ainda nao
        # drenado por ``take_new``. Permite emitir so o segmento novo numa fatia.
        self._taken: dict[str, int] = {did: 0 for did in driver_ids}

    @staticmethod
    def _phase(car) -> str:
        if car.pit_state is None:
            return "track"
        if car.pit_state.service_remaining_s > 0:
            return "service"
        return "out" if car.pit_state.serviced else "in"

    @staticmethod
    def _point(t_ms: float, car) -> list:
        bd = car.speed_breakdown
        return [
            round(t_ms, 1),
            round(car.distance_m, 2),
            round(car.lateral_m, 3),
            round(car.speed_ms * 3.6, 1),
            round(car.pit_state.path_distance_m, 3)
            if car.pit_state is not None
            else None,
            round(car.fuel_kg, 6) if car.fuel_kg is not None else None,
            round(car.tyre_wear_laps, 6) if car.tyre_wear_laps is not None else None,
            bd["speed_scale"] if bd is not None else None,
            bd["delta_shares"] if bd is not None else None,
            bd.get("grip_factor") if bd is not None else None,
        ]

    def _push(self, did: str, point: list[float | None]) -> None:
        # A distancia de corrida (campo 1) e, por contrato, monotonica: a volta
        # exibida vem dela (``distance_m // lap_length``). Na TRANSICAO pista->
        # boxes o motor reescreve ``car.distance_m`` a partir da projecao da
        # entrada, que pode ficar uma fracao de volta ATRAS do ultimo valor
        # interpolado em pista; emitir esse retrocesso faria o contador de
        # voltas do playback ao vivo recuar a cada parada. Elevamos o campo ao
        # ultimo valor emitido, preservando a monotonicidade sem tocar na fisica
        # (o deslocamento dentro dos boxes e pequeno e o XY vem do campo de pit).
        last_d = self._last_distance.get(did)
        if last_d is not None and point[1] is not None and point[1] < last_d:
            point[1] = last_d
        else:
            self._last_distance[did] = point[1]
        self.series[did].append(point)
        self._last_t[did] = point[0]

    def feed(self, sample: FieldSample) -> None:
        """Processe um retrato, acrescentando os pontos amostrados que ele gera."""

        t_ms = sample.time_s * 1000.0
        for car in sample.cars:
            did = car.driver_id
            if did in self._done:
                continue
            phase = self._phase(car)
            if not self.series[did]:
                self._push(did, self._point(t_ms, car))  # grid de largada (t=0)
                self._previous[did] = (self._point(t_ms, car), phase)
                continue
            if car.retired or car.distance_m >= self._race_distance_m:
                stop_ms = (
                    car.retired_time_s * 1000
                    if car.retired_time_s is not None
                    else t_ms
                )
                self._push(did, self._point(stop_ms, car))
                self._done.add(did)
                continue
            point = self._point(t_ms, car)
            prior, prior_phase = self._previous[did]
            self._previous[did] = (point, phase)
            # Troca de fase (pista/boxes): preserva os dois lados da transicao,
            # senao a interpolacao apagaria o tempo parado no serviço.
            if phase != prior_phase:
                if prior[0] > self._last_t[did]:
                    self._push(did, prior)
                self._push(did, point)
                continue
            # Cadencia fixa: emite um ponto a cada ``TRAJECTORY_SAMPLE_MS``.
            if t_ms - self._last_t[did] >= TRAJECTORY_SAMPLE_MS - 1e-6:
                self._push(did, point)

    def finish(self) -> None:
        """Feche a serie no ultimo instante conhecido de quem nao abandonou."""

        for did in self._driver_ids:
            prev = self._previous.get(did)
            if did not in self._done and prev and prev[0][0] > self._last_t[did]:
                self._push(did, prev[0])

    def take_new(self) -> dict[str, list[list[float | None]]]:
        """Devolva e consuma os pontos acrescentados desde a ultima chamada.

        Um chunk de trajetoria para a borda emitir ao vivo. Concatenar todos os
        ``take_new`` (e o ultimo, apos ``finish``) reproduz ``series`` inteira.
        """

        chunk: dict[str, list[list[float | None]]] = {}
        for did in self._driver_ids:
            points = self.series[did]
            start = self._taken[did]
            if start < len(points):
                chunk[did] = points[start:]
                self._taken[did] = len(points)
            else:
                chunk[did] = []
        return chunk


def _classification(states: dict[str, dict]) -> list[dict]:
    """Ordene e numere os carros pela regra da corrida (igual ao motor por volta)."""

    ordered = sorted(
        states.values(),
        key=lambda s: (
            s["status"] == RETIRED,
            -s["laps_completed"],
            s["total_time_ms"],
            s["driver_id"],
        ),
    )
    rows = []
    for index, s in enumerate(ordered, start=1):
        laps = s["laps_completed"]
        row = {
            "position": index,
            "driver_id": s["driver_id"],
            "name": s["name"],
            "team_name": s.get("team_name", ""),
            "total_time_ms": round(s["total_time_ms"], 1),
            "lap_time_ms": round(s["total_time_ms"] / laps, 1) if laps else 0.0,
            "laps_completed": laps,
            "status": s["status"],
            "compound": s["compound"],
            "tyre_age_laps": s["tyre_age_laps"],
            "tyre_wear_laps": round(s["tyre_wear_laps"], 6)
            if s["tyre_wear_laps"] is not None
            else None,
            "stops_made": s["stops_made"],
            "retirement_cause": s["retirement_cause"],
            "blocked_laps": 0,
        }
        if s.get("fuel_kg") is not None:
            row["fuel_kg"] = round(s["fuel_kg"], 3)
            row["fuel_saving_laps"] = s["fuel_saving_laps"]
            row["refuels_made"] = s["refuels_made"]
        rows.append(row)
    return rows


def _on_track_distance_m(
    motion: MotionIncrement, race_distance_m: float, fraction: float = 1.0
) -> float:
    """Metros deste passo que emborracham a pista (issue #119).

    A pit lane nao conta e o que passa da bandeirada e cortado na linha (o
    integrador pode cruzar a linha antes de interpolar a chegada). Quando o
    carro fica sem combustivel no meio do passo, so a ``fraction`` realmente
    percorrida conta, como no PR #185.
    """

    if motion.in_pit:
        return 0.0
    return min(
        motion.distance_m * fraction,
        max(0.0, race_distance_m - motion.start_distance_m),
    )


def simulate_2d_race(
    entrants: list[dict],
    geometry: TrackGeometry,
    *,
    total_laps: int,
    rng: RandomSource,
    base_physics: CarPhysics = CarPhysics(),
    base_physics_by_id: Mapping[str, CarPhysics] | None = None,
    pit_execution_by_id: Mapping[str, float] | None = None,
    pit_stop_variation: RefuelStopParameters | None = None,
    compounds: dict[str, CompoundParameters] | None = None,
    track_params: TrackParameters | None = None,
    model_parameters: ModelParameters | None = None,
    fuel: FuelPlan | None = None,
    track_states: Sequence[TrackState] | None = None,
    live_track: LiveTrackCondition | None = None,
    tyre_temperature: TyreTemperatureParameters | None = ASSUMED_TYRE_TEMPERATURE,
    reliability_by_id: dict[str, float] | None = None,
    mechanical_hazard_per_lap: float = 0.0,
    contact_risk_multiplier: float = 1.0,
    spin_risk_multiplier: float = 1.0,
    race_control: RaceControlParameters | None = HEURISTIC_RACE_CONTROL,
    standing_start: bool = True,
    width_m: float | None = None,
    width_profile_m: Sequence[float] = (),
    dt_s: float = 0.2,
    pit_parameters: PitLaneParameters = PitLaneParameters(),
    usage_parameters: DynamicUsageParameters = DynamicUsageParameters(),
    pit_planning: SpatialPitPlanningParameters = SpatialPitPlanningParameters(),
    on_progress: Callable[[int, int], None] | None = None,
    on_trajectory_chunk: Callable[[dict], None] | None = None,
    on_meta: Callable[[dict], None] | None = None,
    trajectory_chunk_window_s: float = 30.0,
    check_cancelled: Callable[[], None] | None = None,
) -> dict:
    """Simule a corrida no motor 2D e devolva ``history`` + ``classification``.

    Cada entrante e ``{"driver_id", "name", "grid_position", "attributes",
    "aggression", "compound"}``; ``attributes`` (ou ``None``) deriva o envelope
    fisico por carro, como no ADR 0010.

    Pneu, combustivel e clima entram como penalidades de tempo (os modelos
    existentes) convertidas numa reducao fracionaria da velocidade do carro
    (``speed_scale``), de modo que a volta mais lenta emerge do movimento:

    - ``compounds`` + ``track_params``: exposição por distância e esforço
      determina a penalidade do pneu, separada da idade em voltas;
    - ``fuel``: queima por movimento e marcha lenta; massa custa tempo. O
      proxy de desaceleração reduz a demanda, sem chamar ``fuel_lap``;
    - ``track_states``: agua, temperatura e borracha da volta viram um fator de
      aderencia (``track_condition.py``), e a fisica do proprio carro diz quanto
      tempo ele perde com esse fator -- o mesmo calculo do motor por volta.
    - ``tyre_temperature`` (com pneus ativos e temperatura do asfalto conhecida,
      por ``live_track`` ou ``track_states``): janela de temperatura dos slicks
      e aquecimento do jogo novo montado nos boxes (``tyre_temperature.py``,
      issue #120). O tempo entra na fatia do pneu e sai tambem em separado,
      ``tyre_temperature_ms``/``tyre_temperature_lost_ms`` em
      ``speed_breakdown``. ``None`` desliga.

    Com ``model_parameters`` + ``track_params`` + ``compounds``, cada piloto ganha
    uma ``HeuristicPitStrategy``. Uma estratégia explícita no entrante pode
    substituí-la. A decisão reserva a próxima entrada, o serviço troca pneus
    e a saída devolve o carro à pista. A perda histórica de boxes só informa
    a decisão: não é somada ao tempo efetivamente gasto. O reabastecimento,
    quando habilitado, ocorre simultaneamente à troca. Sem aqueles parâmetros
    não há paradas. Com ``pit_stop_variation``, cada parada sorteia um desvio
    do tempo de serviço (``stop_sigma_ms`` e ``stop_skew`` calibrados nas
    paradas reais), escalado pela execução de box da equipe; ausente, o
    serviço é sempre o nominal.

    Com ``race_control``, o automato de ``race_control`` roda uma vez por volta
    da corrida (lider) e neutraliza o pelotao sob SC/VSC/vermelha, modulando o
    ritmo de todos; a relargada acelera a volta seguinte. Incidentes de contato
    (abandono por toque no integrador) e falhas mecanicas alimentam o automato.

    O grid de largada e escalonado 2x2 (``GRID_ROW_SPACING_M``,
    ``GRID_LATERAL_OFFSET_M``), atras da linha de chegada: a pole mais perto
    dela, cada fileira recuada, os dois
    carros de uma fileira em lados opostos da pista. Com ``standing_start`` (o
    default), o pelotao larga parado e acelera pela propria fisica; ``False``
    mantem a largada de regime do ADR 0010.

    ``on_trajectory_chunk(chunk)``, quando fornecido, recebe fatias da trajetoria
    comprimida em janelas de ``trajectory_chunk_window_s`` de tempo SIMULADO,
    para a borda transmitir o playback enquanto a corrida ainda e calculada. Cada
    ``chunk`` tem o mesmo formato de ``trajectories_2d`` (``{driver_id: [pontos]}``)
    e traz so os pontos novos daquela janela; concatenar os chunks na ordem
    reproduz exatamente ``result["trajectories_2d"]``. O callback e puro: o nucleo
    nao conhece HTTP nem a tela. Sem ele, nada e emitido e o resultado e identico.

    ``on_meta(meta)``, quando fornecido, e chamado UMA vez no inicio (antes do
    laco) com ``{"track_space_2d", "total_laps"}`` -- metadados derivados so da
    geometria, para a tela ao vivo desenhar a faixa 2D desde o primeiro chunk.

    Cada efeito ausente simplesmente nao atua.
    """

    track = (
        build_track_space(geometry, width_profile_m=width_profile_m)
        if width_m is None
        else build_track_space(
            geometry, width_m=width_m, width_profile_m=width_profile_m
        )
    )
    lap_length_m = track.lap_length_m

    # Metadados espaciais da pista: derivados so da geometria, conhecidos ANTES
    # do laco. A borda os emite cedo (``on_meta``) para a tela ao vivo (Opcao A)
    # desenhar a faixa 2D ja no primeiro chunk, em vez de esperar o resultado.
    track_space_2d = {
        "width_m": track.width_m,
        "xy_per_metre": track.xy_per_metre,
        "car_length_m": ASSUMED_CAR_LENGTH_M,
        "car_width_m": ASSUMED_CAR_WIDTH_M,
        "lap_length_m": lap_length_m,
    }
    if track.width_profile_m:
        track_space_2d["width_profile_m"] = list(track.width_profile_m)

    tyre_active = compounds is not None and track_params is not None
    usage_active = tyre_active or fuel is not None
    curvature = curvature_profile(geometry) if usage_active else None
    reference_usage = (
        usage_reference(geometry, curvature, base_physics, usage_parameters)
        if usage_active
        else None
    )
    pit_active = tyre_active and model_parameters is not None
    # Boxes a meia-largura da pista mais a folga declarada em PitLaneParameters.
    pit_lane = (
        build_pit_lane(
            geometry,
            lateral_offset_m=track.width_m / 2 + pit_parameters.lateral_clearance_m,
            lateral_side=pit_parameters.lateral_side,
        )
        if pit_active
        else None
    )
    if pit_lane is not None and lap_length_m > 1000.0:
        # Em circuitos reais, a rampa tangencial de acesso inicia 60m antes da speed limiter line
        # e termina 60m depois na pista principal, garantindo alinhamento físico e visual contínuo:
        ramp_offset = 60.0
        pit_lane = replace(
            pit_lane,
            entry_distance_m=pit_lane.entry_distance_m - ramp_offset,
            exit_distance_m=pit_lane.exit_distance_m + ramp_offset,
        )

    # Metadados espaciais (pista + pit lane) sao derivados so da geometria,
    # conhecidos ANTES do laco. A borda os emite cedo (``on_meta``) para a tela
    # ao vivo (Opcao A) desenhar a faixa 2D e a pit lane ja no primeiro chunk,
    # em vez de esperar o resultado completo. O ``pit_lane_2d`` tem o mesmo
    # formato do campo homonimo do resultado.
    pit_lane_2d = (
        {
            "points": [list(point) for point in pit_lane.points],
            "entry_distance_m": pit_lane.entry_distance_m,
            "exit_distance_m": pit_lane.exit_distance_m,
            "service_distance_m": pit_lane.service_distance_m,
            "length_m": pit_lane.length_m,
            # Lateral (fração de ``usable_m``) em que o carro chega à entrada;
            # o frontend ancora o caminho do carro nos boxes nesse ponto.
            "approach_lateral_fraction": pit_parameters.approach_lateral_fraction,
        }
        if pit_lane is not None
        else None
    )
    # ``on_meta`` e emitido mais abaixo, depois que nomes, grid e compostos de
    # largada dos entrantes forem montados, para a classificacao ao vivo ja ter
    # piloto, equipe, posicao de largada e combustivel/pneu inicial.

    refuel_mode = pit_active and fuel is not None and fuel.parameters.refuelling_allowed
    pit_events: list[dict] = []
    pending_compounds: dict[str, str] = {}
    pending_reasons: dict[str, str] = {}

    # A perda histórica orienta a estratégia; o relógio espacial não a soma.
    pending_refuel: dict[str, dict] = {}

    cars: list[CarSpaceState] = []
    physics_by_id: dict[str, CarPhysics] = {}
    aggression_by_id: dict[str, float] = {}
    names: dict[str, str] = {}
    team_names: dict[str, str] = {}
    grid_by_id: dict[str, int] = {}
    tyre_by_id: dict[str, TyreSet] = {}
    compounds_used: dict[str, tuple[str, ...]] = {}
    management: dict[str, float] = {}
    usage_totals: dict[str, dict[str, float]] = {}
    strategy_by_id: dict[str, TyreStrategy] = {}
    strategy_plans: dict[str, dict] = {}
    stops_made: dict[str, int] = {}
    refuels_made: dict[str, int] = {}
    fuel_saving_laps: dict[str, int] = {}
    start_fuel_kg_by_id: dict[str, float] = {}
    # Eventos de reabastecimento para o bloco ``fuel`` que o frontend consome.
    refuel_events: list[dict] = []
    # Volta de referencia de cada carro (ms), para converter penalidades de tempo
    # em fator de velocidade. E o tempo que o proprio envelope fisico produz.
    ref_ms: dict[str, float] = {}
    grip_laps: dict[str, GripLapTimes] = {}
    # Decomposicao da velocidade por carro e por volta: quanto pneu, combustivel,
    # clima e controle de prova tiram do ritmo fisico de referencia. Registrado
    # em ``_apply_scale`` sem alterar a fisica; alimenta a ferramenta de analise.
    speed_breakdown: dict[str, dict[int, dict]] = {}
    # Temperatura dos pneus (issue #120): distancia (m) em que o jogo atual foi
    # montado nos boxes, para o aquecimento (``None``: jogo da largada, que a
    # volta de apresentacao ja aqueceu), e o tempo (ms) que a temperatura tirou
    # de cada volta, acumulado por passo para ``speed_breakdown``.
    fitted_at_m: dict[str, float | None] = {}
    temperature_lost_ms: dict[str, dict[int, float]] = {}
    # Atributos (DriverAttributes) por carro, para o painel mostra-los como
    # contexto ao lado da decomposicao; ``None`` quando o carro nao os traz.
    attributes_by_id: dict[str, object] = {}
    # Variacao do servico de box por parada (issue #139), em fluxo proprio por
    # piloto: o sorteio de um carro nao desloca o de outro nem os sorteios de
    # contato e de falha mecanica do fluxo principal. Fontes de teste sem
    # ``spawn`` compartilham o fluxo recebido. ``pit_draws`` conta as
    # paradas ja sorteadas e compoe o rotulo do sorteio.
    pit_streams: dict[str, RandomSource] = {}
    pit_duration_streams: dict[str, RandomSource] = {}
    pit_draws: dict[str, int] = {}
    for entry in sorted(entrants, key=lambda e: e["grid_position"]):
        did = entry["driver_id"]
        names[did] = entry["name"]
        # Equipe do piloto: opcional no contrato do entrante para nao quebrar
        # chamadas antigas; o frontend a exibe na classificacao e no grid.
        team_names[did] = entry.get("team_name", "")
        grid_by_id[did] = entry["grid_position"]
        base = (
            base_physics_by_id.get(did, base_physics)
            if base_physics_by_id
            else base_physics
        )
        attrs = entry.get("attributes")
        physics = physics_for(attrs, base)
        attributes_by_id[did] = attrs
        management[did] = detailed_degradation_factor(attrs)
        spawn = getattr(rng, "spawn", None)
        pit_streams[did] = spawn(f"pit-stop:{did}") if spawn else rng
        pit_duration_streams[did] = spawn(f"pit-duration:{did}") if spawn else rng
        pit_draws[did] = 0
        usage_totals[did] = dict(
            fuel_burned_kg=0.0,
            distance_wear_laps=0.0,
            lateral_wear_laps=0.0,
            longitudinal_wear_laps=0.0,
            max_lateral_acceleration_ms2=0.0,
        )
        physics_by_id[did] = physics
        aggression_by_id[did] = float(entry.get("aggression", 1.0))
        compound = entry.get("compound", "MEDIUM")
        tyre_by_id[did] = TyreSet(compound, 0)
        compounds_used[did] = (compound,)
        stops_made[did] = 0
        refuels_made[did] = 0
        fuel_saving_laps[did] = 0
        grip_laps[did] = GripLapTimes(geometry, physics)
        ref_ms[did] = grip_laps[did].lap_ms(1.0)
        speed_breakdown[did] = {}
        fitted_at_m[did] = None
        temperature_lost_ms[did] = {}
        if fuel is not None:
            load = entry.get("start_fuel_kg")
            start_load = (
                float(load) if load is not None else fuel.start_fuel_kg(total_laps)
            )
            fuel.validate_start_fuel(start_load, did)
            start_fuel_kg_by_id[did] = start_load
        if pit_active:
            assert model_parameters is not None and track_params is not None
            target = pit_planning.wear_target(total_laps)
            offset_laps = entry.get("strategy_offset_laps", 0)
            strategy_by_id[did] = entry.get("strategy") or HeuristicPitStrategy(
                model_parameters,
                track_params,
                # A estrategia le o desgaste equivalente (``tyre_wear_laps``),
                # que ``dynamic_usage`` ja escalou por ``management[did]``
                # (ADR 0014: gestao aplicada uma vez, na acumulacao). Passar o
                # fator de novo faria o piloto decidir como se o pneu gastasse
                # mais do que gasta na pista. A gestao entra so como o ritmo
                # com que o desgaste vai avancar nas voltas que a estrategia
                # projeta.
                tyre_management_factor=1.0,
                tyre_wear_rate=management[did],
                offset_laps=offset_laps,
                compulsory_wear_target_laps=target,
                reference_lap_ms=entry.get("reference_lap_ms", 90_000.0),
                weather_switch_bias=entry.get("weather_switch_bias", 1.0),
                weather_reaction_laps=entry.get("weather_reaction_laps", 0),
                weather_hesitation=entry.get("weather_hesitation", 0.0),
                opportunistic_fraction=entry.get("opportunistic_fraction"),
                compound_choice=pit_planning.compound_choice,
            )
            strategy_plans[did] = {
                "mode": "custom" if entry.get("strategy") is not None else "heuristic",
                "offset_laps": offset_laps,
                "compulsory_wear_target_laps": target
                if entry.get("strategy") is None
                else None,
            }
        # Grid atras da linha de chegada (distancia zero, onde cada volta comeca):
        # a pole fica ``GRID_ROW_SPACING_M`` atras da linha e cada posicao recua
        # mais uma folga, com distancia negativa. A posicao na pista usa modulo,
        # e a contagem de voltas so comeca no cruzamento de ``k * lap_length``
        # (k >= 1): o trecho do grid ate a linha entra na primeira volta, como
        # na F1. Lateral alternado so para o visual de grid. Separados
        # longitudinalmente, os carros nao largam emparelhados nem roçam.
        pos = entry["grid_position"]
        side = 1.0 if pos % 2 == 1 else -1.0
        usable = track.bounds_at(-pos * GRID_ROW_SPACING_M).usable_m
        lateral = max(-usable, min(usable, side * GRID_LATERAL_OFFSET_M))
        offset = pos * GRID_ROW_SPACING_M
        cars.append(
            CarSpaceState(
                did,
                distance_m=-offset,
                lateral_m=lateral,
                fuel_kg=start_fuel_kg_by_id.get(did),
                tyre_wear_laps=0.0 if tyre_active else None,
                team_name=team_names.get(did, ""),
                pit_pace=rng.spawn(f"pit-lane-pace:{did}").uniform01(
                    f"pit-lane-pace:{did}"
                ),
            )
        )

    cars_by_id = {car.driver_id: car for car in cars}

    # Metadados da corrida para a tela ao vivo (Opcao A): alem da geometria,
    # os dados de largada que a classificacao parcial precisa (piloto, equipe,
    # posicao de largada, pneu e combustivel iniciais). O ``starting_grid`` tem
    # o mesmo formato do campo homonimo do resultado, para o frontend montar os
    # ``CarTimeline`` ao vivo com nome, grid e composto/combustivel de largada.
    if on_meta is not None:
        # Decomposicao de velocidade ao vivo: o invariante por carro (teto de
        # reta, aceleracao, volta de referencia, atributos) e conhecido antes do
        # laco; as fatias por tick ja viajam na trajetoria. ``laps`` (registro
        # por volta) vai vazio -- o leitor usa a trajetoria enquanto ao vivo. O
        # ``speed_profiles`` (teto fisico por ponto) habilita o painel; o motor
        # o recalcula identico ao final, so que cedo, para o ao vivo.
        def _attrs_echo(did: str) -> dict | None:
            attrs = attributes_by_id.get(did)
            if attrs is None:
                return None
            return {
                "pace_offset_pct": attrs.pace_offset_pct,
                "tyre_management_factor": attrs.tyre_management_factor,
                "aggression": attrs.aggression,
                "composure": attrs.composure,
                "v_max_kmh": getattr(attrs, "v_max_kmh", 338.0) or 338.0,
                "a_max_ms2": getattr(attrs, "a_max_ms2", 14.1) or 14.1,
            }

        meta_speed_profiles = {
            did: [
                {
                    "distance_m": s.distance_m,
                    "speed_ms": s.speed_ms,
                    "time_s": s.time_s,
                }
                for s in steady_lap(geometry, physics_by_id[did])
            ]
            for did in names
        }
        meta_speed_breakdown = {
            "cars": {
                did: {
                    "v_max_kmh": round(physics_by_id[did].v_max_straight_kmh, 2),
                    "a_max_ms2": round(physics_by_id[did].a_max_ms2, 2),
                    "reference_lap_ms": round(ref_ms[did], 3),
                    "attributes": _attrs_echo(did),
                    "laps": {},
                }
                for did in names
            }
        }
        on_meta(
            {
                "track_space_2d": track_space_2d,
                "total_laps": total_laps,
                "pit_lane_2d": pit_lane_2d,
                "starting_grid": [
                    {
                        "position": grid_by_id[did],
                        "driver_id": did,
                        "name": names[did],
                        "team_name": team_names[did],
                        "compound": compounds_used[did][0],
                        **(
                            {"fuel_kg": round(start_fuel_kg_by_id[did], 3)}
                            if fuel is not None and did in start_fuel_kg_by_id
                            else {}
                        ),
                    }
                    for did in sorted(names, key=lambda d: grid_by_id[d])
                ],
                "speed_profiles": meta_speed_profiles,
                "speed_breakdown": meta_speed_breakdown,
            }
        )

    # Retrato do estado de pneu/combustivel/paradas ao fim de cada volta de cada
    # carro, para o history refletir a evolucao e nao apenas o estado final.
    lap_snapshots: dict[str, dict[int, dict]] = {did: {} for did in names}

    # Estado global do controle de prova, avancado uma vez por volta da corrida.
    control_state = RaceControlState()
    control_events: list[dict] = []
    control_by_lap: list[dict] = []
    control_laps_done = 0
    # Instantes em que o estado da pista mudou, para a tela reagir na hora.
    control_timeline: list[dict] = []
    # O primeiro fechamento de volta apos o acionamento nao conta na duracao:
    # ela vale em voltas completas.
    skip_control_advance = False
    safety_car_waits = 0
    safety_car_series: list[list] = []
    announced = {"unlap": False, "in": False}
    yellow_zones = YellowZones(lap_length_m)
    # Historico das zonas para o replay; ``end_ms`` nulo enquanto vigente.
    yellow_zone_log: list[dict] = []
    # Preenchido junto do safety car; so existe com pit lane.
    red_flag: RedFlagProcedure | None = None
    # Volta mais avancada ja completada por qualquer carro, para o progresso.
    # Independe do controle de prova (``control_laps_done`` so avanca com ele).
    progress_lap_done = 0

    def _current_effects() -> LapEffects:
        """Efeitos vigentes agora, iguais para todos os carros.

        Sob safety car o ritmo e o de quem busca a fila; o limite da propria
        fila vem de ``safety_car``.
        """

        if race_control is None:
            return effects(RaceControlState())
        eff = effects(control_state, race_control)
        if control_state.status == SC:
            eff = replace(
                eff, lap_time_factor=ASSUMED_SAFETY_CAR.catch_up_lap_time_factor
            )
        if control_state.status == YELLOW:
            # A perda da amarela vem da zona, nao de um desconto na volta toda.
            eff = replace(eff, lap_time_loss_ms=0.0)
        return eff

    def _neutralized_lap(lap_number: int) -> bool:
        return _current_effects().neutralized

    def _lap_effects(lap_number: int) -> LapEffects:
        return _current_effects()

    def _water(lap_number: int) -> float:
        if live_track is not None:
            live_water = live_track.surface_water
            if track_states and 1 <= lap_number <= len(track_states):
                forecast_water = track_states[lap_number - 1].surface_water
                return max(live_water, forecast_water)
            return live_water
        if not track_states:
            return 0.0
        index = min(max(1, lap_number) - 1, len(track_states) - 1)
        return track_states[index].surface_water

    def _tyre_penalty_ms(did: str, lap_number: int) -> float:
        if not tyre_active:
            return 0.0
        tyre = tyre_by_id[did]
        # Desgaste equivalente do movimento (ADR 0014). Pneu de chuva em
        # pista secando superaquece: so ele tem fator > 1, e o ritmo dele
        # (pace_offset) e zero, entao escalar a parcela inteira equivale a
        # escalar so o desgaste.
        return tyre_penalty_ms(
            tyre,
            compounds[tyre.compound],
            track_params,
            wear_laps=cars_by_id[did].tyre_wear_laps,
        ) * wear_factor(tyre.compound, _water(lap_number))

    def _track_temp_c(lap_number: int) -> float | None:
        """Temperatura do asfalto agora (ao vivo) ou da volta (previsao)."""

        if live_track is not None:
            return live_track.track_temp_c
        if track_states:
            index = min(max(1, lap_number) - 1, len(track_states) - 1)
            return track_states[index].track_temp_c
        return None

    def _tyre_temperature_grip(car: CarSpaceState, lap_number: int) -> float:
        """Aderencia relativa pela janela do composto e pelo aquecimento (#120).

        1,0 quando o efeito esta desligado, sem pneus ativos ou sem temperatura
        do asfalto conhecida: nesses casos o motor se comporta como antes.
        """

        if tyre_temperature is None or not tyre_active:
            return 1.0
        temp_c = _track_temp_c(lap_number)
        if temp_c is None:
            return 1.0
        did = car.driver_id
        factor = window_grip_factor(tyre_by_id[did].compound, temp_c, tyre_temperature)
        fitted = fitted_at_m[did]
        if fitted is not None:
            factor *= warmup_grip_factor(
                car.distance_m - fitted, temp_c, tyre_temperature
            )
        return factor

    def _hot_wear_factor(did: str, lap_number: int) -> float:
        """Desgaste extra do slick acima da janela (1,0 sem efeito)."""

        if tyre_temperature is None or not tyre_active:
            return 1.0
        temp_c = _track_temp_c(lap_number)
        if temp_c is None:
            return 1.0
        return hot_wear_factor(tyre_by_id[did].compound, temp_c, tyre_temperature)

    def _record_breakdown(
        did: str,
        lap_number: int,
        base: float,
        tyre_ms: float,
        fuel_ms: float,
        weather_ms: float,
        eff: LapEffects,
        speed_scale: float,
        grip_factor: float = 1.0,
        tyre_temperature_ms: float = 0.0,
    ) -> dict:
        """Guarde a decomposicao da velocidade da volta, em ms e em fracao perdida.

        A perda de velocidade total e ``1 - speed_scale``. Cada fator recebe a
        fatia dessa perda proporcional ao tempo (ms) que ele acrescentou, de
        modo que as fracoes somam a perda total e espelham o que o motor cobrou.
        O controle de prova nao e um ms somado a ``base``: e o invluctro
        multiplicativo/aditivo da volta, entao a sua fatia e o que sobra.

        ``tyre_temperature_ms`` ja esta contido em ``tyre_ms`` (e a fatia
        ``tyre`` o inclui); sai repetido em campo proprio, com a fracao
        correspondente em ``tyre_temperature_fraction`` (fora de
        ``delta_shares``, para nao contar duas vezes) e o tempo acumulado na
        volta em ``tyre_temperature_lost_ms``, para avaliar o efeito (#120).
        """

        penalty = tyre_ms + fuel_ms + weather_ms
        on_track_ms = base + penalty
        control_ms = on_track_ms * (eff.lap_time_factor - 1.0) + eff.lap_time_loss_ms
        # ``delta_ms`` e o tempo a mais (ou a menos) da volta sobre a referencia.
        # Pode ser negativo: um composto macio novo e mais rapido que a base, e
        # ai ``speed_scale`` passa de 1.0 (ganho, nao perda). A fatia de cada
        # fator e proporcional ao seu ms, com o mesmo sinal, somando a variacao
        # total de velocidade, seja ela perda (positiva) ou ganho (negativa).
        delta_ms = penalty + control_ms
        speed_delta = 1.0 - speed_scale
        unit = 0.0
        if delta_ms != 0.0:
            unit = speed_delta / delta_ms
            shares = {
                "tyre": tyre_ms * unit,
                "fuel": fuel_ms * unit,
                "weather": weather_ms * unit,
                "race_control": control_ms * unit,
            }
        else:
            shares = dict.fromkeys(
                ("tyre", "fuel", "weather", "race_control"), 0.0
            )
        record = {
            "base_ms": round(base, 3),
            "tyre_ms": round(tyre_ms, 3),
            "fuel_ms": round(fuel_ms, 3),
            "weather_ms": round(weather_ms, 3),
            "control_factor": eff.lap_time_factor,
            "control_loss_ms": eff.lap_time_loss_ms,
            "speed_scale": round(speed_scale, 6),
            "speed_delta_fraction": round(speed_delta, 6),
            "delta_shares": {k: round(v, 6) for k, v in shares.items()},
            "grip_factor": round(grip_factor, 4),
            "tyre_temperature_ms": round(tyre_temperature_ms, 3),
            "tyre_temperature_fraction": round(tyre_temperature_ms * unit, 6),
            "tyre_temperature_lost_ms": round(
                temperature_lost_ms[did].get(lap_number, 0.0), 3
            ),
        }
        speed_breakdown[did][lap_number] = record
        return record

    def _apply_scale(car: CarSpaceState, lap_number: int) -> None:
        """Converta as penalidades de tempo da volta em fator de velocidade.

        A referencia fisica do carro e o denominador comum; pneu, combustivel,
        clima e controle de prova entram como ms a mais. Boxes têm movimento
        e serviço próprios; incluí-los aqui cobraria a mesma parada duas vezes.

        Registra cada parcela em ``speed_breakdown`` para a ferramenta de
        decomposição, sem alterar o ``speed_scale`` resultante.
        """

        # Do grid ate a linha a distancia e negativa e a conta de volta da 0.
        # Esse trecho pertence a volta 1: sem o piso, o indice -1 buscava o
        # estado de pista da ULTIMA volta e o pelotao largava sob o clima do
        # fim da corrida (chuva so no final deixava a largada 30% mais lenta).
        lap_number = max(1, lap_number)
        did = car.driver_id
        base = ref_ms[did]
        eff = _lap_effects(lap_number)
        tyre_ms = _tyre_penalty_ms(did, lap_number)
        fuel_ms = 0.0
        if fuel is not None:
            fuel_ms = fuel.ms_per_kg * max(
                0.0, car.fuel_kg - fuel.parameters.finish_reserve_kg
            )
        weather_ms = 0.0
        grip_factor = 1.0
        water = 0.0
        if live_track is not None:
            water = live_track.surface_water
            track_grip = live_track.grip_factor
            rel_grip = relative_grip(tyre_by_id[did].compound, water)
            grip_factor = track_grip * rel_grip
            if grip_factor != 1.0:
                if tyre_active:
                    total_delta = grip_laps[did].delta_ms(grip_factor)
                    track_delta = (
                        grip_laps[did].delta_ms(track_grip)
                        if track_grip != 1.0
                        else 0.0
                    )
                    tyre_grip_delta = max(0.0, total_delta - track_delta)
                    weather_ms = track_delta
                    tyre_ms += tyre_grip_delta
                else:
                    weather_ms = grip_laps[did].delta_ms(grip_factor)
        elif track_states:
            idx = min(lap_number - 1, len(track_states) - 1)
            water = track_states[idx].surface_water
            track_grip = track_states[idx].grip_factor
            rel_grip = relative_grip(tyre_by_id[did].compound, water)
            grip_factor = track_grip * rel_grip
            if grip_factor != 1.0:
                if tyre_active:
                    total_delta = grip_laps[did].delta_ms(grip_factor)
                    track_delta = (
                        grip_laps[did].delta_ms(track_grip)
                        if track_grip != 1.0
                        else 0.0
                    )
                    tyre_grip_delta = max(0.0, total_delta - track_delta)
                    weather_ms = track_delta
                    tyre_ms += tyre_grip_delta
                else:
                    weather_ms = grip_laps[did].delta_ms(grip_factor)
        # Temperatura dos pneus (#120): a janela do composto e o aquecimento do
        # jogo novo reduzem a aderencia sobre o que pista e chuva ja deixaram.
        # O custo e a diferenca de tempo entre os dois fatores, cobrado na
        # fatia do pneu e registrado tambem a parte.
        tyre_temperature_ms = 0.0
        temperature_grip = _tyre_temperature_grip(car, lap_number)
        if temperature_grip != 1.0:
            before = grip_laps[did].delta_ms(grip_factor) if grip_factor != 1.0 else 0.0
            grip_factor *= temperature_grip
            tyre_temperature_ms = max(
                0.0, grip_laps[did].delta_ms(grip_factor) - before
            )
            tyre_ms += tyre_temperature_ms
        # Depois da temperatura: o ajuste vale so para a parcela do clima.
        weather_ms = wet_loss_ms(weather_ms, water, aggression_by_id.get(did, 1.0))
        penalty = tyre_ms + fuel_ms + weather_ms
        on_track_ms = (base + penalty) * eff.lap_time_factor + eff.lap_time_loss_ms
        car.speed_scale = base / on_track_ms if on_track_ms > 0 else 1.0
        record = _record_breakdown(
            did,
            lap_number,
            base,
            tyre_ms,
            fuel_ms,
            weather_ms,
            eff,
            car.speed_scale,
            grip_factor,
            tyre_temperature_ms,
        )
        # Snapshot enxuto do instante, emitido por amostra na trajetoria: os
        # valores que variam por tick (speed_scale, fatias e aderencia).
        # O frontend os usa para decompor a velocidade e mostrar a aderencia por tick.
        car.speed_breakdown = {
            "speed_scale": record["speed_scale"],
            "delta_shares": record["delta_shares"],
            "grip_factor": record["grip_factor"],
        }

    reliability_by_id = reliability_by_id or {}
    mechanical_retired: dict[str, int] = {}
    fuel_retired: dict[str, int] = {}
    weather_retired: dict[str, int] = {}
    # Falhas agendadas (ADR 0017): ``driver_id -> (distancia de corrida em m do
    # ponto da falha, causa MECHANICAL ou "weather")``. Preenchidas pelo sorteio
    # por volta em ``on_lap_complete`` e executadas em ``_on_motion`` quando o
    # carro alcanca o ponto fora da pit lane.
    scheduled_failures: dict[str, tuple[float, str, dict]] = {}
    # Diagnostico de cada abandono sem toque (quebra, chuva, pane seca): onde,
    # a que velocidade e quais numeros decidiram. So relato; nao entra em regra.
    retirement_log: list[dict] = []

    def _log_retirement(car: CarSpaceState, kind: str, speed_ms: float, why: dict) -> None:
        """Registre o ponto do abandono de ``car`` e os numeros que o causaram."""

        laps = car.distance_m / lap_length_m
        retirement_log.append(
            {
                "driver_id": car.driver_id,
                "kind": kind,
                "time_ms": round((car.retired_time_s or 0.0) * 1000.0, 3),
                "lap": max(1, int(laps) + 1),
                "lap_fraction": round(max(0.0, laps) % 1.0, 4),
                "speed_kmh": round(speed_ms * 3.6, 1),
                **why,
            }
        )

    # Timestamp do ultimo avanco do clima (live_track): garante que o estado da
    # pista avanca uma unica vez por tick, independente de quantos carros
    # disparam _on_motion no mesmo passo.
    _last_weather_time_s = -1.0
    # Instante (s) do ultimo movimento integrado; carimba os eventos de controle.
    clock_s = 0.0
    # Distancia (m) percorrida na pista por todos os carros desde o ultimo
    # avanco do clima: deposita a borracha no proximo avanco (issue #119). O
    # atraso de um tick (dt_s) e desprezivel diante da escala da borracha.
    _pending_traffic_m = 0.0
    # Snapshots do estado da pista por volta, para o resultado exportado.
    _live_track_snapshots: list[TrackState] = []
    # Serie temporal do estado da pista (agua, temperatura, borracha, umidade)
    # por tick, para o painel de clima do frontend variar por tick e nao por
    # volta. O estado e global (igual para todos os carros), entao vai numa serie
    # propria, nao por carro: [t_ms, surface_water, track_temp_c, rubber, humidity_pct].
    _live_track_series: list[list[float]] = []

    def _record_control(lap: int) -> None:
        """Registre o estado vigente na volta ``lap`` e a mudanca no tempo."""

        status = control_state.status.value
        # Na volta apos a paralisacao a pista ja esta atras do safety car.
        if red_flag is not None and red_flag.phase in (FORMATION, GRID):
            status = SC.value
        row = {
            "lap": lap,
            "status": status,
            "restart_lap": control_state.restart_lap,
        }
        if control_by_lap and control_by_lap[-1]["lap"] == lap:
            # Uma neutralizacao curta dentro da volta nao some do registro.
            if status != GREEN or row["restart_lap"]:
                control_by_lap[-1] = row
        else:
            control_by_lap.append(row)
        last = control_timeline[-1] if control_timeline else None
        if (
            last is None
            or last["status"] != status
            or last["restart_lap"] != row["restart_lap"]
        ):
            control_timeline.append(
                {
                    "time_ms": round(clock_s * 1000.0, 3),
                    "status": status,
                    "restart_lap": row["restart_lap"],
                }
            )

    def _log_control(lap_events) -> None:
        # Instante simulado em que o controle decidiu: o feed revela a mensagem
        # nele e a ordena junto dos eventos que ja tem instante.
        control_events.extend(
            {**event, "time_ms": round(clock_s * 1000.0, 3)} for event in lap_events
        )

    def _sync_field(previous_status) -> None:
        """Aplique o estado novo a todos os carros no mesmo instante."""

        status = control_state.status
        if status != YELLOW:
            _close_yellow_zones()
        if status == SC:
            safety_car.deploy()
        elif previous_status == SC:
            if control_state.restart_lap:
                safety_car.restart(cars)
            else:
                safety_car.withdraw()
        for car in cars:
            if not car.retired:
                lap_now = int(car.distance_m // lap_length_m) + 1
                _apply_scale(car, lap_now)
        if status in (SC, VSC) and previous_status != status:
            # A estrategia reage na hora, se ainda da tempo de chegar a entrada.
            for car in cars:
                if (
                    car.retired
                    or car.pit_state is not None
                    or car.pit_request is not None
                    or car.distance_m < 0
                    or pit_lane is None
                    or pit_lane.next_entry(car.distance_m) - car.distance_m
                    <= pit_parameters.approach_distance_m
                ):
                    continue
                _request_pit(car, int(car.distance_m // lap_length_m) + 1)

    def _close_yellow_zones() -> None:
        yellow_zones.clear()
        for zone in yellow_zone_log:
            if zone["end_ms"] is None:
                zone["end_ms"] = round(clock_s * 1000.0, 3)

    def _open_yellow_zones(incidents) -> None:
        for incident in incidents:
            for did in incident.driver_ids:
                car = cars_by_id.get(did)
                if car is None:
                    continue
                start = yellow_zones.add(car.distance_m)
                yellow_zone_log.append(
                    {
                        "start_ring_m": round(start, 2),
                        "length_m": yellow_zones.length_m,
                        "start_ms": round(clock_s * 1000.0, 3),
                        "end_ms": None,
                    }
                )

    def _respond_to_incidents() -> None:
        """Responda no passo em que o incidente aconteceu."""

        nonlocal control_state, skip_control_advance, safety_car_waits
        if race_control is None:
            return
        lap = control_laps_done + 1
        incidents = [
            item for key in list(pending_incidents) for item in pending_incidents.pop(key)
        ]
        # Contato: carros que abandonaram por toque viram incidente.
        for other in cars:
            if (
                other.retired
                and other.driver_id not in retired_seen
                and other.driver_id not in mechanical_retired
                and other.driver_id not in fuel_retired
                and other.driver_id not in weather_retired
            ):
                retired_seen.add(other.driver_id)
                incidents.append(Incident(lap, "contact", (other.driver_id,)))
        if not incidents:
            return
        # Com a corrida ja paralisada, nada novo muda o procedimento.
        if red_flag is not None and red_flag.active:
            return
        incidents = [replace(item, lap=lap) for item in incidents]
        previous_status = control_state.status
        new_state, lap_events = respond(
            control_state, incidents, rng, race_control, lap
        )
        _log_control(lap_events)
        # Um incidente novo sob amarela abre a propria zona, mesmo sem mudar o
        # estado; a resposta "sem bandeira" nao abre nenhuma.
        if new_state.status == YELLOW and (
            new_state != control_state or control_state.status == YELLOW
        ):
            _open_yellow_zones(incidents)
        if new_state == control_state:
            return
        control_state = new_state
        skip_control_advance = True
        safety_car_waits = 0
        _record_control(lap)
        _sync_field(previous_status)
        if control_state.status == RED and previous_status != RED:
            _start_red_flag()

    def _start_red_flag() -> None:
        if red_flag is None or not red_flag.start(cars):
            return
        # Paradas marcadas e ainda nao iniciadas sao canceladas.
        for car in cars:
            if car.pit_state is None and car.pit_request is not None:
                car.pit_request = None
                pending_compounds.pop(car.driver_id, None)
                pending_reasons.pop(car.driver_id, None)
                pending_refuel.pop(car.driver_id, None)

    def _red_flag_tyres() -> None:
        """Troca livre de pneus com o carro parado; nao conta como parada."""

        for car in cars:
            if car.retired or not car.red_flag_visit or not pit_active:
                continue
            did = car.driver_id
            lap = max(1, min(total_laps, int(car.distance_m // lap_length_m) + 1))
            decision = strategy_by_id[did].decide(_strategy_state(car, lap))
            if not decision.pit:
                continue
            assert decision.compound is not None
            tyre_by_id[did] = TyreSet(decision.compound, 0)
            car.tyre_wear_laps = 0.0
            fitted_at_m[did] = car.distance_m
            if decision.compound not in compounds_used[did]:
                compounds_used[did] = (*compounds_used[did], decision.compound)
            _apply_scale(car, lap)
            pit_events.append(
                {
                    "driver_id": did,
                    "type": "service_completed",
                    "time_ms": round(clock_s * 1000, 3),
                    "compound": decision.compound,
                    "stops_made": stops_made[did],
                    "reason": "Bandeira vermelha: troca de pneus",
                    "lap": lap,
                }
            )

    def _red_flag_event(name: str) -> None:
        nonlocal control_state, skip_control_advance
        lap = control_laps_done + 1
        if name == "stopped":
            _red_flag_tyres()
        if name == "green":
            control_state = RaceControlState(restart_lap=True, restart_source=RED)
            # A linha logo a frente do grid nao encerra a volta de relargada.
            skip_control_advance = True
            for car in cars:
                if not car.retired:
                    _apply_scale(car, int(car.distance_m // lap_length_m) + 1)
        if name == "grid":
            return
        _log_control(
            [{"lap": lap, "type": f"red_flag_{name}", "status": control_state.status.value}]
        )
        _record_control(lap)

    def _advance_control(lap: int) -> None:
        """Consuma uma volta da neutralizacao quando o lider fecha ``lap``."""

        nonlocal control_state, skip_control_advance, safety_car_waits
        if race_control is None:
            return
        if red_flag is not None and red_flag.active:
            # Quem encerra a vermelha e o procedimento, nao a contagem de voltas.
            _record_control(lap + 1)
            return
        if skip_control_advance:
            skip_control_advance = False
            _record_control(lap + 1)
            return
        previous_status = control_state.status
        if previous_status == SC and control_state.laps_remaining == 1:
            # Antes do verde o safety car precisa voltar aos boxes. O limite de
            # espera evita que uma fila que nunca fecha prenda a corrida.
            if safety_car.on_track:
                if safety_car.ready_to_return() or safety_car_waits >= 3:
                    safety_car.call_in()
                safety_car_waits += 1
                _record_control(lap + 1)
                return
        control_state, lap_events = step(control_state, [], rng, race_control, lap)
        _log_control(lap_events)
        _record_control(lap + 1)
        if control_state.status != previous_status or control_state.status == GREEN:
            _sync_field(previous_status)

    def _retire_at_point(
        car: CarSpaceState,
        motion: MotionIncrement,
        target_m: float,
        kind: str,
        why: dict,
    ) -> MotionIncrement:
        """Tire o carro da prova no ponto ``target_m`` da falha agendada.

        Espelha a pane seca: interpola dentro do passo o instante em que o
        carro alcanca o ponto (fracao 0 se ja o passou, como na saida dos
        boxes), zera a velocidade e recua ``distance_m`` ate ele, de modo que a
        trajetoria termina ali e o carro nao ultrapassa depois de condenado.

        O incidente do controle de prova entra na volta da CORRIDA em
        andamento (a proxima que o lider fechara), nao na volta do carro: a
        volta do carro ja pode ter sido processada pelo controle, e o
        incidente de quem nao lidera se perdia (ADR 0017).

        Devolve o movimento truncado ao trecho realmente andado.
        """

        did = car.driver_id
        travelled = car.distance_m - motion.start_distance_m
        fraction = (
            min(1.0, max(0.0, (target_m - motion.start_distance_m) / travelled))
            if travelled > 1e-12
            else 0.0
        )
        car.retired = True
        car.retired_time_s = motion.time_s - motion.dt_s * (1 - fraction)
        speed_ms = car.speed_ms
        car.speed_ms = 0.0
        car.distance_m = motion.start_distance_m + travelled * fraction
        _log_retirement(
            car, "mechanical" if kind == MECHANICAL else "weather", speed_ms, why
        )
        del scheduled_failures[did]
        car_lap = max(1, int(car.distance_m // lap_length_m) + 1)
        if kind == MECHANICAL:
            mechanical_retired[did] = car_lap
            incident_kind = "mechanical"
        else:
            weather_retired[did] = car_lap
            incident_kind = "solo_crash"
        race_lap = control_laps_done + 1
        pending_incidents.setdefault(race_lap, []).append(
            Incident(race_lap, incident_kind, (did,))
        )
        return replace(
            motion,
            distance_m=motion.distance_m * fraction,
            dt_s=motion.dt_s * fraction,
            time_s=car.retired_time_s,
        )

    def _on_motion(car: CarSpaceState, motion: MotionIncrement) -> None:
        """Integre recursos e atualize o ritmo, antes dos eventos de serviço/volta."""

        nonlocal _last_weather_time_s, _pending_traffic_m, clock_s
        clock_s = motion.time_s
        # Avanca o clima uma unica vez por tick (todos os carros no mesmo passo
        # compartilham o mesmo time_s). O cronograma de chuva segue a volta do
        # lider, nao a do carro que por acaso disparou o tick (um retardatario
        # ou um carro nos boxes atrasaria a chuva para o pelotao inteiro).
        if live_track is not None and motion.time_s > _last_weather_time_s:
            leader_lap = min(
                total_laps,
                max(1, max(int(c.distance_m // lap_length_m) for c in cars) + 1),
            )
            live_track.advance(
                motion.dt_s,
                leader_lap,
                traffic_laps=_pending_traffic_m / lap_length_m,
            )
            _pending_traffic_m = 0.0
            _last_weather_time_s = motion.time_s
            t_ms = motion.time_s * 1000.0
            if not _live_track_series or (
                t_ms - _live_track_series[-1][0] >= TRAJECTORY_SAMPLE_MS - 1e-6
            ):
                _live_track_series.append(
                    [
                        round(t_ms, 1),
                        round(live_track.surface_water, 4),
                        round(live_track.track_temp_c, 2),
                        round(live_track.rubber, 4),
                        round(live_track.humidity_pct, 1),
                    ]
                )
        race_distance_m = total_laps * lap_length_m
        # Falha agendada (ADR 0017): para o carro no ponto sorteado. Dentro da
        # pit lane fica adiada ate o primeiro passo de volta a pista. O resto
        # do passo (borracha, consumo, desgaste) conta so o trecho andado ate a
        # falha; sem trecho andado, nada mais a integrar.
        failure = scheduled_failures.get(car.driver_id)
        if (
            failure is not None
            and not car.retired
            and not motion.in_pit
            and car.distance_m >= failure[0]
        ):
            # Sob SC/VSC o ritmo e reduzido: a rodada sorteada em ritmo pleno
            # so se confirma na mesma fracao do acidente individual. Decidido no
            # ponto da falha, vale tambem para o sorteio anterior a bandeira.
            if (
                race_control is not None
                and control_state.status in (SC, VSC)
                and rng.uniform01(
                    f"{'weather-crash' if failure[1] == 'weather' else 'mechanical'}"
                    f"-neutralized:{car.driver_id}:"
                    f"{int(failure[0] // lap_length_m)}"
                )
                >= (
                    race_control.neutralized_solo_crash_multiplier
                    if failure[1] == "weather"
                    else ASSUMED_NEUTRALIZED_MECHANICAL_SHARE
                )
            ):
                del scheduled_failures[car.driver_id]
            else:
                motion = _retire_at_point(car, motion, *failure)
            if motion.dt_s <= 1e-10:
                return
        if not usage_active:
            # Sem consumo nao ha pane seca: o passo inteiro foi percorrido.
            if live_track is not None:
                _pending_traffic_m += _on_track_distance_m(motion, race_distance_m)
            return
        assert curvature is not None and reference_usage is not None
        did = car.driver_id
        midpoint = motion.start_distance_m + motion.distance_m / 2
        delta = usage_delta(
            distance_m=motion.distance_m,
            dt_s=motion.dt_s,
            speed_ms=motion.speed_ms,
            acceleration_ms2=motion.acceleration_ms2,
            curvature_per_m=curvature.at(midpoint),
            lap_length_m=lap_length_m,
            burn_kg_per_km=fuel.parameters.burn_kg_per_km if fuel else 0.0,
            reference=reference_usage,
            parameters=usage_parameters,
            management_factor=management[did],
            in_pit=motion.in_pit,
        )
        # Abastecimento e marcha lenta ocorrem simultaneamente no serviço.
        # O limite inclui o espaço aberto pela queima neste subpasso; registrar
        # a massa entregue separadamente permite auditar a conservação.
        service = pending_refuel.get(did)
        if (
            fuel is not None
            and service is not None
            and service.get("active")
            and motion.in_pit
            and motion.distance_m == 0
        ):
            assert car.fuel_kg is not None
            added = min(
                max(0.0, service["remaining_kg"]),
                fuel.parameters.refuel_rate_kg_per_s * motion.dt_s,
                max(0.0, fuel.parameters.max_fuel_kg - car.fuel_kg + delta.fuel_kg),
            )
            car.fuel_kg += added
            service["remaining_kg"] -= added
            service["added_kg"] += added
        fraction = 1.0
        burned = 0.0
        if fuel is not None:
            assert car.fuel_kg is not None
            burned = min(delta.fuel_kg, car.fuel_kg)
            if delta.fuel_kg > car.fuel_kg + 1e-12 and not car.retired:
                fraction = car.fuel_kg / delta.fuel_kg
                car.retired = True
                car.retired_time_s = motion.time_s - motion.dt_s * (1 - fraction)
                speed_ms = car.speed_ms
                car.speed_ms = 0.0
                car.distance_m = (
                    motion.start_distance_m
                    + (car.distance_m - motion.start_distance_m) * fraction
                )
                _log_retirement(car, "fuel", speed_ms, {})
                if motion.in_pit and car.pit_state is not None:
                    car.pit_state = replace(
                        car.pit_state,
                        path_distance_m=car.pit_state.path_distance_m
                        - motion.distance_m * (1 - fraction),
                    )
                fuel_retired[did] = max(1, int(car.distance_m // lap_length_m) + 1)
                pending_incidents.setdefault(fuel_retired[did], []).append(
                    Incident(fuel_retired[did], "mechanical", (did,))
                )
            car.fuel_kg = max(0.0, car.fuel_kg - burned)
        if live_track is not None:
            # Depois da pane seca, ``fraction`` diz quanto do passo foi andado.
            _pending_traffic_m += _on_track_distance_m(
                motion, race_distance_m, fraction
            )
        totals = usage_totals[did]
        totals["fuel_burned_kg"] += burned
        if tyre_active:
            assert car.tyre_wear_laps is not None
            # Slick acima da janela de temperatura desgasta mais (#120); 1,0
            # dentro dela, e as tres parcelas escalam juntas para seguirem
            # somando o desgaste total.
            hot = _hot_wear_factor(did, max(1, int(car.distance_m // lap_length_m) + 1))
            car.tyre_wear_laps += delta.wear_laps * fraction * hot
            for name in (
                "distance_wear_laps",
                "lateral_wear_laps",
                "longitudinal_wear_laps",
            ):
                totals[name] += getattr(delta, name) * fraction * hot
        totals["max_lateral_acceleration_ms2"] = max(
            totals["max_lateral_acceleration_ms2"], delta.lateral_acceleration_ms2
        )
        lap_now = int(car.distance_m // lap_length_m) + 1
        _apply_scale(car, lap_now)
        if not motion.in_pit:
            # Tempo que a temperatura tirou neste passo: a fracao da volta
            # percorrida (dt sobre a volta no ritmo atual) vezes o custo por
            # volta. Na pit lane o limitador manda e nada e cobrado.
            record = speed_breakdown[did].get(max(1, lap_now))
            if record is not None and record["tyre_temperature_ms"] > 0:
                lap_on_track_ms = record["base_ms"] / record["speed_scale"]
                lost = temperature_lost_ms[did]
                key = max(1, lap_now)
                lost[key] = lost.get(key, 0.0) + (
                    motion.dt_s
                    * 1000.0
                    * record["tyre_temperature_ms"]
                    * record["control_factor"]
                    / lap_on_track_ms
                )
                record["tyre_temperature_lost_ms"] = round(lost[key], 3)

    def _service_time_s(did: str, execution: float) -> float:
        """Tempo parado desta parada (s): sorteado entre 2.2 e 2.8 s x execucao da equipe.

        ``execution`` e o fator heuristico da equipe (1.0 neutro) e escala a
        duracao: uma equipe melhor para mais rapido e erra menos. Cada parada
        sorteia uma duracao base entre 2,2 s e 2,8 s no fluxo deterministico
        do piloto. Com ``pit_stop_variation``, desvios adicionais calibrados
        (eventuais erros graves no pit) sao somados a esse tempo.
        """

        index = pit_draws[did]
        pit_draws[did] += 1
        u = pit_duration_streams[did].uniform01(f"pit-duration:{did}:duration:{index}")
        base_s = max(1.5, (pit_parameters.service_time_s + (u - 0.5) * 0.6)) * execution

        if pit_stop_variation is None or pit_stop_variation.stop_sigma_ms == 0.0:
            return base_s
        z = pit_streams[did].standard_normal(f"pit-stop:{did}:stop:{index}")
        skew = pit_stop_variation.stop_skew
        side = 1.0 + skew if z > 0 else 1.0 - skew
        deviation_s = z * pit_stop_variation.stop_sigma_ms / 1000.0 * side * execution
        return max(2.2 * execution, base_s + deviation_s)

    def _strategy_state(car: CarSpaceState, lap_number: int) -> StrategyState:
        did = car.driver_id
        eff = _lap_effects(lap_number)
        return StrategyState(
            lap_number=lap_number,
            total_laps=total_laps,
            tyre=tyre_by_id[did],
            stops_made=stops_made[did],
            neutralization=_neutralization_name(lap_number),
            pit_loss_factor=eff.pit_loss_factor,
            compounds_used=compounds_used[did],
            # Historico muda somente na largada ou ao concluir a troca; um
            # pedido pendente nao suspende antecipadamente a regra do pelotao.
            wet_tyres_used_in_race=any(
                wet_compound_used(used) for used in compounds_used.values()
            ),
            free_tyre_change=eff.free_tyre_change,
            fuel=(
                FuelStatus(
                    fuel, car.fuel_kg, fuel.burn_kg_per_lap, track_params.pit_loss_ms
                )
                if refuel_mode
                else None
            ),
            tyre_wear_laps=car.tyre_wear_laps,
            # Radar: a agua prevista para a volta que comeca (como no detalhado).
            surface_water=_water(lap_number)
            if (live_track is not None or track_states)
            else None,
        )

    def _request_pit(car: CarSpaceState, lap_number: int) -> None:
        """Decida no início da volta; o pedido só troca pneus no serviço."""

        if not pit_active or car.pit_request is not None or lap_number > total_laps:
            return
        if red_flag is not None and red_flag.active:
            return
        did = car.driver_id
        strategy = strategy_by_id[did]
        eff = _lap_effects(lap_number)
        decision = strategy.decide(_strategy_state(car, lap_number))
        if not decision.pit:
            return
        assert decision.compound is not None
        if eff.free_tyre_change:
            tyre_by_id[did] = TyreSet(decision.compound, 0)
            car.tyre_wear_laps = 0.0
            fitted_at_m[did] = car.distance_m
            if decision.compound not in compounds_used[did]:
                compounds_used[did] = (*compounds_used[did], decision.compound)
        else:
            # Sem empilhar no box: numa parada adiavel (troca por clima ou
            # oportunidade sob SC/VSC), se o companheiro de equipe ja foi
            # chamado e ainda nao saiu do pit lane, este carro espera e a
            # estrategia decide de novo na proxima volta (o atraso de reacao
            # ja cumprido continua valendo). Paradas por pneu gasto ou regra
            # obrigatoria nao esperam. Heuristica, nao calibrada.
            team = team_names.get(did, "")
            if (
                decision.deferrable
                and team
                and any(
                    other != did and team_names.get(other) == team
                    for other in pending_compounds
                )
            ):
                return
            assert pit_lane is not None
            entry = pit_lane.next_entry(car.distance_m)
            exit_d = pit_lane.race_distance(entry, pit_lane.length_m)
            # Não iniciar uma visita que só termina depois da chegada.
            if exit_d >= total_laps * lap_length_m:
                return
            pending_compounds[did] = decision.compound
            pending_reasons[did] = decision.reason or "Estratégia de box"
            if refuel_mode:
                pending_refuel[did] = {"requested_kg": decision.refuel_kg}
            # Execucao de box da equipe (heuristico): escala o tempo de
            # servico deste carro. Neutro em 1.0 (sem preset de equipe).
            execution = (
                pit_execution_by_id.get(did, 1.0) if pit_execution_by_id else 1.0
            )
            car.pit_request = PitStopRequest(entry, _service_time_s(did, execution))

    def _pit_event(car: CarSpaceState, kind: str, time_s: float) -> None:
        """Aplique a troca ao terminar o serviço, registrando instantes reais."""

        did = car.driver_id
        compound = pending_compounds[did]
        reason = pending_reasons.get(did, "Estratégia de box")
        lap = min(total_laps, int(car.distance_m // lap_length_m) + 1)
        if kind == "service_started" and did in pending_refuel:
            assert fuel is not None and car.fuel_kg is not None
            assert car.pit_request is not None and car.pit_state is not None
            service = pending_refuel[did]
            requested = service["requested_kg"]
            if requested is None:
                laps_left = max(0, total_laps - int(car.distance_m // lap_length_m))
                requested = max(0.0, fuel.refuel_target_kg(laps_left) - car.fuel_kg)
            # Limite a carga ao espaço disponível na chegada; a marcha lenta
            # durante o serviço continua contabilizada separadamente.
            amount = min(requested, fuel.parameters.max_fuel_kg - car.fuel_kg)
            service.update(
                active=True, remaining_kg=amount, added_kg=0.0, before_kg=car.fuel_kg
            )
            duration = max(
                car.pit_request.service_time_s,
                amount / fuel.parameters.refuel_rate_kg_per_s,
            )
            car.pit_state = replace(car.pit_state, service_remaining_s=duration)
        if kind == "service_completed":
            service = pending_refuel.get(did)
            if service is not None:
                service["active"] = False
                if service["added_kg"] > 0:
                    refuels_made[did] += 1
                    refuel_events.append(
                        {
                            "driver_id": did,
                            "lap": lap,
                            "time_ms": round(time_s * 1000, 3),
                            "fuel_before_kg": service["before_kg"],
                            "added_kg": service["added_kg"],
                        }
                    )
            tyre_by_id[did] = TyreSet(compound, 0)
            car.tyre_wear_laps = 0.0
            fitted_at_m[did] = car.distance_m
            stops_made[did] += 1
            if compound not in compounds_used[did]:
                compounds_used[did] = (*compounds_used[did], compound)
            _apply_scale(car, int(car.distance_m // lap_length_m) + 1)
        pit_events.append(
            {
                "driver_id": did,
                "type": kind,
                "time_ms": round(time_s * 1000, 3),
                "compound": compound,
                "stops_made": stops_made[did],
                "reason": reason,
                "lap": lap,
            }
        )
        if kind == "exit":
            pending_compounds.pop(did, None)
            pending_reasons.pop(did, None)
            pending_refuel.pop(did, None)

    def _neutralization_name(lap_number: int) -> str | None:
        if not _current_effects().neutralized:
            return None
        status = control_state.status
        return status if status in ("SC", "VSC") else None

    # Incidentes acumulados por volta da corrida, drenados quando o controle de
    # prova daquela volta e avancado.
    pending_incidents: dict[int, list[Incident]] = {}
    retired_seen: set[str] = set()

    def on_lap_complete(car: CarSpaceState, lap: int) -> None:
        nonlocal control_laps_done, progress_lap_done
        did = car.driver_id
        # Snapshot do estado da pista ao fim da volta (uma vez por volta da
        # corrida, na primeira ocorrencia).
        if live_track is not None and lap > len(_live_track_snapshots):
            _live_track_snapshots.append(live_track.snapshot(lap))
        # Progresso: emite quando a volta mais avancada do pelotao cresce, uma
        # vez por volta da corrida. Callback puro injetado; o nucleo nao conhece
        # HTTP nem a tela (a borda decide o que fazer com o progresso).
        if on_progress is not None and lap > progress_lap_done:
            progress_lap_done = lap
            on_progress(min(lap, total_laps), total_laps)
        # Sorteios de abandono (ADR 0017): no cruzamento da volta ``lap``, com o
        # mesmo rotulo e risco de antes, mas o disparo AGENDA a falha para a
        # volta ``lap + 1`` na fracao ``u / risco`` (uniforme, sem sorteio
        # extra); ``_on_motion`` para o carro quando ele alcanca o ponto. O
        # carro agendado segue correndo normalmente ate la; se voltar a cruzar
        # a linha antes (falha adiada pela pit lane), nao sorteia de novo.
        scheduled = did in scheduled_failures
        # Abandono mecanico: sorteio por volta. Ordem fixa pelo rotulo.
        if not scheduled and mechanical_hazard_per_lap > 0.0 and lap < total_laps:
            hazard = mechanical_hazard_per_lap * reliability_by_id.get(did, 1.0)
            draw = rng.uniform01(f"mechanical:{did}:lap:{lap}")
            if draw < hazard:
                scheduled_failures[did] = (
                    (lap + draw / hazard) * lap_length_m,
                    MECHANICAL,
                    {
                        "draw": draw,
                        "risk": hazard,
                        "reliability": reliability_by_id.get(did, 1.0),
                    },
                )
                scheduled = True
        # Acidente por chuva: o carro roda sozinho. A chance por volta cresce
        # com a agua e dispara com o pneu errado (``crash_multiplier``); a
        # compostura do piloto (habilidade na chuva) a atenua. So atua com pista
        # molhada e so no 2D, como o abandono mecanico. Fluxo de rotulo proprio
        # para nao deslocar os demais sorteios. Vira ``solo_crash`` -> o controle
        # de prova pode acionar o safety car. O risco usa a agua da volta
        # concluida e o pneu montado no instante do sorteio.
        if not scheduled and live_track is not None and lap < total_laps:
            water = _water(lap)
            if water > 0.0:
                attrs = attributes_by_id.get(did)
                wet_skill = getattr(attrs, "composure", 1.0) if attrs else 1.0
                risk = (
                    ASSUMED_WEATHER_CRASH_BASE_PER_LAP
                    * water
                    * crash_multiplier(tyre_by_id[did].compound, water, wet_skill)
                    * spin_risk_multiplier
                )
                draw = rng.uniform01(f"weather-crash:{did}:lap:{lap}")
                if draw < risk:
                    scheduled_failures[did] = (
                        (lap + draw / risk) * lap_length_m,
                        "weather",
                        {
                            "draw": draw,
                            "risk": risk,
                            "water": water,
                            "compound": tyre_by_id[did].compound,
                            "composure": wet_skill,
                        },
                    )
        tyre_by_id[did] = tyre_by_id[did].aged()

        # Retrato do estado ao fim desta volta (pneu ja envelhecido ou resetado
        # pela eventual parada), para o history nao repetir o estado final.
        lap_snapshots[did][lap] = {
            "compound": tyre_by_id[did].compound,
            "tyre_age_laps": tyre_by_id[did].age_laps,
            "tyre_wear_laps": car.tyre_wear_laps,
            "stops_made": stops_made[did],
            "fuel_kg": car.fuel_kg,
            "fuel_saving_laps": fuel_saving_laps[did],
            "refuels_made": refuels_made[did],
        }

        # Controle de prova: a duracao avanca uma vez por volta da corrida, na
        # primeira vez que qualquer carro completa a volta ``lap``.
        if race_control is not None and lap > control_laps_done:
            control_laps_done = lap
            _advance_control(lap)
        # O primeiro carro a cruzar a linha tambem deve receber o estado que
        # acabou de ser definido para a proxima volta. Aplicar antes de avancar
        # o controle deixaria esse carro em verde durante SC/VSC (e vice-versa).
        _apply_scale(car, lap + 1)
        _request_pit(car, lap + 1)

    # Fator inicial da volta 1 (pneu novo, tanque cheio, clima da volta 1).
    for car in cars:
        _apply_scale(car, 1)
        _request_pit(car, 1)

    contact_events: list[dict] = []
    # Trajetoria comprimida, montada AO VIVO: ``integrate_field`` entrega cada
    # retrato por ``on_sample`` assim que o calcula, e o streamer o consome na
    # hora. Quando a borda pede streaming (``on_trajectory_chunk``), cada janela
    # de ``trajectory_chunk_window_s`` de tempo SIMULADO fechada emite um chunk,
    # ENQUANTO a corrida ainda e calculada (playback incremental). O resultado
    # final reusa o mesmo ``series``: os retratos sao processados uma unica vez e
    # os chunks concatenados reproduzem exatamente ``trajectories_2d``.
    reference = physics_by_id[min(physics_by_id)]
    reference_cum, reference_ceiling = speed_ceiling(geometry, reference)
    safety_car = SafetyCar(
        lap_length_m,
        lambda distance: _ceiling_at(reference_cum, reference_ceiling, distance),
        **(
            {
                "entry_ring_m": pit_lane.next_entry(0.0),
                "exit_ring_m": pit_lane.race_distance(
                    pit_lane.next_entry(0.0), pit_lane.length_m
                ),
                "pit_length_m": pit_lane.length_m,
                "pit_service_m": pit_lane.service_distance_m,
                "pit_speed_ms": pit_parameters.speed_limit_kmh / 3.6,
                # Entra e sai dos boxes pela mesma faixa que os pilotos, para o
                # desenho ligar a pista ao caminho dos boxes sem salto.
                "pit_lateral_m": pit_side_lateral_m(
                    track,
                    pit_lane,
                    pit_lane.next_entry(0.0),
                    pit_parameters.approach_lateral_fraction,
                ),
                "pit_approach_m": pit_parameters.approach_distance_m,
                "pit_exit_merge_m": pit_parameters.exit_merge_distance_m,
                "lateral_speed_ms": lane_change_speed_ms,
            }
            if pit_lane is not None and len(pit_lane.points) > 1
            else {}
        ),
    )
    if pit_lane is not None and race_control is not None:
        red_flag = RedFlagProcedure(
            pit_lane,
            pit_parameters.speed_limit_kmh / 3.6,
            sorted((-car.distance_m, car.lateral_m) for car in cars),
            total_laps * lap_length_m,
            _red_flag_event,
        )
    trajectory_streamer = _TrajectoryStreamer(list(names), total_laps * lap_length_m)
    stream_live = on_trajectory_chunk is not None and trajectory_chunk_window_s > 0
    window_state = {"end": trajectory_chunk_window_s, "weather_sent": 0}

    def _attach_reserved(chunk: dict) -> None:
        """Anexe ao chunk as chaves reservadas (paradas, clima, controle).

        Usada no streaming por janela e no chunk FINAL: sem isso, a ultima
        janela da corrida (tipicamente a ultima volta) chegaria sem a parada de
        box, o clima e a bandeira desse trecho -- erros visiveis quando o
        playback ao vivo alcanca o fim antes do usuario abrir os resultados.
        """

        # Paradas de box ja ocorridas (nao colide com driver_id): o frontend as
        # usa para o composto e as paradas corretos na classificacao ao vivo.
        chunk["__pit_events__"] = list(pit_events)
        # Estado da pista (agua, temperatura, borracha, umidade) novo desde o
        # ultimo chunk, para o painel de clima variar ao vivo.
        sent = window_state["weather_sent"]
        if len(_live_track_series) > sent:
            chunk["__track_conditions__"] = [
                list(point) for point in _live_track_series[sent:]
            ]
            window_state["weather_sent"] = len(_live_track_series)
        # Abandonos ja ocorridos, com o INSTANTE real (``retired_time_s``) e a
        # causa. Ao vivo o carro so tem trajetoria (sem ``history``), entao sem
        # isto o frontend nao sabe que ele parou: mantinha-o "em prova",
        # desenhado e na classificacao, ate o resultado completo chegar. O
        # instante vem da fisica (nao da volta), para o carro sair da prova no
        # momento do impacto/pane, nao so ao cruzar a linha.
        retirements = []
        for did, car in cars_by_id.items():
            if not car.retired:
                continue
            if did in mechanical_retired:
                cause = MECHANICAL
            elif did in fuel_retired:
                cause = FUEL
            elif did in weather_retired:
                cause = WEATHER
            else:
                cause = CONTACT
            retirements.append(
                {
                    "driver_id": did,
                    "time_ms": round((car.retired_time_s or 0.0) * 1000.0, 3),
                    "cause": cause,
                }
            )
        # Controle de prova acumulado (bandeiras por volta, eventos do feed e
        # contatos), para os logs e a faixa de bandeira ja aparecerem ao vivo.
        chunk["__race_control__"] = {
            "race_control_by_lap": list(control_by_lap),
            "race_control_events": list(control_events),
            "race_control_timeline": list(control_timeline),
            "safety_car_2d": list(safety_car_series),
            "yellow_zones": [dict(zone) for zone in yellow_zone_log],
            "contact_events_2d": list(contact_events),
            "retirements_2d": retirements,
            "retirement_log": list(retirement_log),
        }

    def _on_sample(sample) -> None:
        nonlocal clock_s
        clock_s = sample.time_s
        _respond_to_incidents()
        for key, happening, kind in (
            ("unlap", safety_car.unlap_authorized, "safety_car_unlapping"),
            ("in", safety_car.phase == RETURNING, "safety_car_in"),
        ):
            if happening and not announced[key]:
                _log_control(
                    [{"lap": control_laps_done + 1, "type": kind, "status": "SC"}]
                )
            announced[key] = happening
        t_ms = round(sample.time_s * 1000.0, 3)
        in_pit = safety_car.pit_distance_m
        if safety_car.on_track or in_pit is not None:
            if not safety_car_series or (
                t_ms - safety_car_series[-1][0] >= TRAJECTORY_SAMPLE_MS - 1e-6
            ):
                # Quarto campo: lateral (m) na pista, para a entrada e a saida
                # dos boxes acompanharem a faixa dos pilotos.
                safety_car_series.append(
                    [t_ms, None, round(in_pit, 2), 0.0]
                    if in_pit is not None
                    else [
                        t_ms,
                        round(safety_car.distance_m % lap_length_m, 2),
                        None,
                        round(safety_car.lateral_m, 2),
                    ]
                )
        elif safety_car_series and safety_car_series[-1][1:3] != [None, None]:
            # Dois ``None`` fecham o trecho: o carro saiu de cena.
            safety_car_series.append([t_ms, None, None, 0.0])
        if stream_live and sample.time_s > window_state["end"]:
            chunk = trajectory_streamer.take_new()
            if any(chunk.values()):
                _attach_reserved(chunk)
                on_trajectory_chunk(chunk)
            # Avanca a janela ate conter o instante atual (lacunas longas entre
            # retratos nao geram janelas vazias nem chunks repetidos).
            while sample.time_s > window_state["end"]:
                window_state["end"] += trajectory_chunk_window_s
        trajectory_streamer.feed(sample)

    samples = integrate_field(
        cars,
        track,
        physics_by_id,
        total_laps=total_laps,
        dt_s=dt_s,
        aggression_by_id=aggression_by_id,
        rng=rng,
        on_lap_complete=on_lap_complete,
        neutralized_lap=_neutralized_lap if race_control is not None else None,
        safety_car=safety_car if race_control is not None else None,
        red_flag=red_flag,
        yellow_zones=yellow_zones,
        standing_start=standing_start,
        driver_lines=True,
        pit_lane=pit_lane,
        pit_parameters=pit_parameters,
        on_pit_event=_pit_event,
        on_motion=_on_motion,
        on_sample=_on_sample,
        check_cancelled=check_cancelled,
        contact_events=contact_events,
        driver_errors=DriverErrors(
            {
                did: attrs.composure
                for did, attrs in attributes_by_id.items()
                if attrs is not None
            },
            aggression_by_id,
        ),
        # Agua na pista: um impacto real tem mais chance de virar abandono
        # (contato x (1 + agua), o mesmo multiplicador do #120).
        contact_risk=lambda: contact_risk_multiplier
        * (
            contact_multiplier(live_track.surface_water)
            if live_track is not None
            else 1.0
        ),
    )

    trajectory_streamer.finish()
    if stream_live:
        # Chunk final: fecha a ultima janela com a trajetoria restante E as
        # chaves reservadas atualizadas (paradas, clima e controle de prova do
        # ultimo trecho). Enviado mesmo sem trajetoria nova, para a ultima
        # parada/bandeira/clima nao se perderem quando a corrida cabe inteira na
        # janela corrente.
        chunk = trajectory_streamer.take_new()
        _attach_reserved(chunk)
        on_trajectory_chunk(chunk)

    per_car: dict[str, list[float]] = {}
    outcome: dict[str, tuple[bool, int | None, float | None]] = {}
    for did in names:
        times, retired, retired_on, retired_at_ms = _lap_crossing_times_ms(
            samples, did, lap_length_m, total_laps
        )
        # Pane seca pode ocorrer antes da primeira linha. Não creditar uma
        # volta fictícia: a trajetória informa o instante e o progresso finais.
        per_car[did] = times
        outcome[did] = (retired, retired_on, retired_at_ms)

    def _snapshot_for(did: str, laps_done: int) -> dict:
        """Estado de pneu/combustivel na volta ``laps_done``, com fallback inicial."""

        snap = lap_snapshots[did].get(laps_done)
        if snap is not None:
            return snap
        # Carro que abandonou no meio da volta nao tem retrato dela: vale o
        # ultimo conhecido (composto e paradas reais), nao o estado da largada.
        earlier = [lap for lap in lap_snapshots[did] if lap <= laps_done]
        if earlier:
            return lap_snapshots[did][max(earlier)]
        return {
            "compound": compounds_used[did][0],
            "tyre_age_laps": max(0, laps_done),
            "tyre_wear_laps": cars_by_id[did].tyre_wear_laps,
            "stops_made": 0,
            "fuel_kg": cars_by_id[did].fuel_kg,
            "fuel_saving_laps": 0,
            "refuels_made": 0,
        }

    history: list[dict] = []
    for lap in range(1, total_laps + 1):
        states: dict[str, dict] = {}
        for did in names:
            times = per_car[did]
            retired, retired_on, retired_ms = outcome[did]
            laps_done = min(lap, len(times))
            total_ms = times[laps_done - 1] if laps_done >= 1 else 0.0
            is_retired = retired and retired_on is not None and lap >= retired_on
            if is_retired and retired_ms is not None:
                total_ms = retired_ms
            cause = None
            if is_retired:
                if did in mechanical_retired:
                    cause = MECHANICAL
                elif did in fuel_retired:
                    cause = FUEL
                elif did in weather_retired:
                    cause = WEATHER
                else:
                    cause = CONTACT
            snap = _snapshot_for(did, laps_done)
            if is_retired:
                snap = {
                    **snap,
                    "fuel_kg": cars_by_id[did].fuel_kg,
                    "tyre_wear_laps": cars_by_id[did].tyre_wear_laps,
                    "compound": tyre_by_id[did].compound,
                    "tyre_age_laps": tyre_by_id[did].age_laps,
                    "stops_made": stops_made[did],
                }
            states[did] = {
                "driver_id": did,
                "name": names[did],
                "team_name": team_names[did],
                "total_time_ms": total_ms,
                "laps_completed": laps_done,
                "status": RETIRED if is_retired else RUNNING,
                "retirement_cause": cause,
                "compound": snap["compound"],
                "tyre_age_laps": snap["tyre_age_laps"],
                "tyre_wear_laps": snap["tyre_wear_laps"],
                "stops_made": snap["stops_made"],
                "fuel_kg": snap["fuel_kg"] if fuel is not None else None,
                "fuel_saving_laps": snap["fuel_saving_laps"],
                "refuels_made": snap["refuels_made"],
            }
        history.append({"lap": lap, "cars": _classification(states)})

    classification = history[-1]["cars"] if history else []
    result = {
        "total_laps": total_laps,
        "circuit_id": geometry.circuit_id,
        "history": history,
        "classification": classification,
        "starting_grid": [
            {
                "position": grid_by_id[did],
                "driver_id": did,
                "team_name": team_names[did],
                "compound": compounds_used[did][0],
                **(
                    {"fuel_kg": round(start_fuel_kg_by_id[did], 3)}
                    if fuel is not None
                    else {}
                ),
            }
            for did in sorted(names, key=lambda d: grid_by_id[d])
        ],
        "race_control_events": control_events,
        "race_control_by_lap": control_by_lap,
        "race_control_timeline": control_timeline,
        "safety_car_2d": safety_car_series,
        "yellow_zones": yellow_zone_log,
        "yellow_zone_model": ASSUMED_YELLOW_ZONE.as_dict(),
        "safety_car_model": ASSUMED_SAFETY_CAR.as_dict(),
        "red_flag_model": ASSUMED_RED_FLAG.as_dict(),
        "pit_stop_events": pit_events,
        "contact_events_2d": contact_events,
        "retirement_log": retirement_log,
        "contact_model": ASSUMED_CONTACT.as_dict(),
        # Trajetoria espacial para o frontend desenhar carros lado a lado com
        # hitbox. ``track_space_2d`` traz a largura e a escala para converter os
        # metros laterais em unidades do desenho normalizado. Reusa a serie ja
        # montada pelo streamer acima (mesma logica de amostragem; chunks
        # concatenados == esta serie), em vez de reprocessar os samples.
        "trajectories_2d": trajectory_streamer.series,
        "track_space_2d": track_space_2d,
        "assumptions": [
            {
                "kind": "engine_2d",
                "origin": "assumed",
                "parameter_version": "motor-2d-v12",
                "rationale": (
                    "ADR 0011: motor 2D de posicao continua. Velocidade, "
                    "ultrapassagem e colisao emergem da fisica espacial; "
                    "desgaste e queima sao integrados por movimento. A massa e "
                    "a exposicao acumulada, o clima e o controle de prova "
                    "modulam a velocidade com parametros assumidos."
                    " Pit stop percorre geometria mockada e serviço de pneus; "
                    "não soma a perda histórica; abastecimento e pneus são simultâneos."
                ),
                "tyre_active": tyre_active,
                "fuel_active": fuel is not None,
                "refuel_active": refuel_mode,
                "pit_active": pit_active,
                "weather_active": (
                    live_track is not None
                    or (
                        bool(track_states)
                        and any(state.surface_water > 0 for state in track_states)
                    )
                ),
                "track_condition_active": live_track is not None or bool(track_states),
                "race_control_active": race_control is not None,
                "mechanical_hazard_per_lap": mechanical_hazard_per_lap,
                "retirement_point": {
                    "origin": "heuristic",
                    "parameter_version": RETIREMENT_POINT_VERSION,
                    "rationale": (
                        "ADR 0017: o abandono mecanico e a batida na chuva "
                        "sorteados ao cruzar a linha da volta n ocorrem na "
                        "volta n+1, na fracao u/risco da volta (uniforme, sem "
                        "sorteio extra). O carro para no ponto, com o instante "
                        "real; dentro da pit lane a falha e adiada ate a "
                        "volta a pista. O incidente vai para a volta da "
                        "corrida em andamento."
                    ),
                },
                "wet_aggression": {
                    "origin": "assumed",
                    "parameter_version": WET_AGGRESSION_VERSION,
                    "gain_per_point": ASSUMED_WET_AGGRESSION_GAIN,
                    "rationale": (
                        "Com agua na pista, a perda de ritmo do clima e "
                        "multiplicada por 1 - ganho * (agressividade - 1)."
                    ),
                },
                "weather_crash": {
                    "origin": "assumed",
                    "parameter_version": WEATHER_CRASH_PARAMETER_VERSION,
                    "base_per_lap": ASSUMED_WEATHER_CRASH_BASE_PER_LAP,
                    "active": live_track is not None,
                    "rationale": (
                        "Acidente por chuva no 2D: chance por volta = base * "
                        "agua * crash_multiplier(composto, agua, compostura). "
                        "Cresce com a agua, dispara com o pneu errado, atenua "
                        "com a compostura; so com pista molhada. Sob SC/VSC so "
                        "se confirma na fracao do acidente individual "
                        "neutralizado. Hipotese "
                        "assumed: a base fica abaixo do acrescimo de batidas "
                        "sozinho das corridas molhadas de 2004-2024 no "
                        "Trotman v128, por escolha de jogo; nao e calibracao."
                    ),
                },
                "tyre_temperature": (
                    {
                        **tyre_temperature.as_dict(),
                        "active": tyre_active
                        and (live_track is not None or bool(track_states)),
                    }
                    if tyre_temperature is not None
                    else {"active": False}
                ),
                "lane_change": {
                    "origin": "assumed",
                    "parameter_version": LANE_CHANGE_VERSION,
                    "speed_ratio": ASSUMED_LANE_CHANGE_SPEED_RATIO,
                    "min_ms": ASSUMED_LANE_CHANGE_MIN_MS,
                    "return_ms": ASSUMED_RETURN_LATERAL_MS,
                    "max_ms": ASSUMED_LANE_CHANGE_MS,
                },
                "driver_lines": {
                    "origin": "assumed",
                    "parameter_version": DRIVER_LINES_VERSION,
                    "start_straight_m": ASSUMED_START_STRAIGHT_M,
                    "start_straight_spread_m": ASSUMED_START_STRAIGHT_SPREAD_M,
                    "amplitude_of_usable": ASSUMED_LINE_AMPLITUDE,
                    "wavelength_m": ASSUMED_LINE_WAVELENGTH_M,
                    "wavelength_spread_m": ASSUMED_LINE_WAVELENGTH_SPREAD_M,
                },
                "opening_pack": {
                    "origin": "assumed",
                    "parameter_version": OPENING_PACK_VERSION,
                    "distance_m": ASSUMED_OPENING_M,
                    "lateral_ms": ASSUMED_OPENING_LATERAL_MS,
                },
                "driver_error": ASSUMED_DRIVER_ERROR.as_dict(),
                "racecraft": {
                    "origin": "assumed",
                    "parameter_version": RACECRAFT_VERSION,
                    "opening_braking_ms2": ASSUMED_OPENING_BRAKING_MS2,
                    "follow_braking_ms2": ASSUMED_FOLLOW_BRAKING_MS2,
                    "follow_gap_m": ASSUMED_FOLLOW_GAP_M,
                    "tow_gain": ASSUMED_TOW_GAIN,
                    "tow_range_m": ASSUMED_TOW_RANGE_M,
                    "vsc_follow_gap_m": ASSUMED_VSC_FOLLOW_GAP_M,
                },
                "weather_reaction": {
                    "origin": "heuristic",
                    "parameter_version": WEATHER_REACTION_VERSION,
                    "reaction_max_laps": WEATHER_REACTION_MAX_LAPS,
                    "hesitation_aggression_span_water": WEATHER_HESITATION_AGGRESSION_SPAN,
                    "hesitation_noise_water": WEATHER_HESITATION_NOISE_WATER,
                },
                "sc_opportunism": {
                    "origin": "heuristic",
                    "parameter_version": OPPORTUNISTIC_FRACTION_VERSION,
                    "remaining_life_fraction_range": list(
                        OPPORTUNISTIC_FRACTION_RANGE
                    ),
                },
                "side_contact": {
                    **ASSUMED_CONTACT.as_dict(),
                    "parameter_version": ASSUMED_CONTACT.version,
                    "detection": "projected_bodies",
                    "risk_basis": "one_consequence_per_physical_episode",
                    "water_risk_active": live_track is not None,
                    "contact_water_gain": ASSUMED_WET_TYRES.contact_water_gain,
                    "rationale": (
                        "Proximidade nao causa abandono. Contato geometrico e "
                        "avaliado uma vez por episodio; toque leve, dano e "
                        "abandono dependem da aproximacao relativa. Com agua na "
                        "pista, a chance de abandono de um impacto real e "
                        "multiplicada por 1 + contact_water_gain * agua "
                        "(issue #120). Limiares assumidos, nao calibrados com "
                        "acidentes reais."
                    ),
                },
                "passing_opportunity": {
                    "origin": "assumed",
                    "parameter_version": PASS_OPPORTUNITY_VERSION,
                    "abort_gap_m": ASSUMED_PASS_ABORT_GAP_M,
                    "rationale": "Encerra ataques cujo alvo escapou ou cuja "
                    "vantagem de ritmo desapareceu antes de emparelhar.",
                },
            }
        ],
    }
    # Snapshots do estado da pista gravados pelo motor ao vivo (por volta);
    # o chamador (run_grid_simulation) os extrai para o resultado exportado.
    if _live_track_snapshots:
        result["_live_track_snapshots"] = list(_live_track_snapshots)
    # Serie temporal da pista (agua, temperatura, borracha, umidade) para o
    # painel de clima por tick: [t_ms, surface_water, track_temp_c, rubber,
    # humidity_pct]. Ausente sem live_track.
    if _live_track_series:
        result["track_conditions_live"] = list(_live_track_series)

    # Decomposicao da velocidade por carro: ritmo fisico de referencia, teto de
    # reta e, por volta, quanto pneu/combustivel/clima/controle tiram do ritmo.
    # A curva e lida ponto a ponto no frontend (teto do ponto vs v_max); aqui
    # fica so o invariante por carro e as penalidades por volta.
    def _attributes_echo(did: str) -> dict | None:
        attrs = attributes_by_id.get(did)
        if attrs is None:
            return None
        return {
            "pace_offset_pct": attrs.pace_offset_pct,
            "tyre_management_factor": attrs.tyre_management_factor,
            "aggression": attrs.aggression,
            "composure": attrs.composure,
            "v_max_kmh": getattr(attrs, "v_max_kmh", 338.0) or 338.0,
            "a_max_ms2": getattr(attrs, "a_max_ms2", 14.1) or 14.1,
        }

    if pit_active and pit_stop_variation is not None:
        result["assumptions"].append(
            {
                "kind": "pit_stop_variation_2d",
                "origin": "heuristic",
                "parameter_version": "pit-stop-variation-2d-v1",
                "stop_sigma_ms": pit_stop_variation.stop_sigma_ms,
                "stop_skew": pit_stop_variation.stop_skew,
                "stop_spread_origin": pit_stop_variation.origin,
                "nominal_service_time_s": pit_parameters.service_time_s,
                "rationale": (
                    "Issue #139: cada parada sorteia um desvio do tempo de "
                    "servico, sigma = stop_sigma_ms * execucao da equipe, com "
                    "a assimetria calibrada e piso de metade do nominal. O "
                    "desvio foi medido na duracao total do pit lane das "
                    "paradas reais; aplica-lo so ao servico e multiplica-lo "
                    "pelo fator ficticio da equipe e hipotese."
                ),
            }
        )

    result["speed_breakdown"] = {
        "cars": {
            did: {
                "v_max_kmh": round(physics_by_id[did].v_max_straight_kmh, 2),
                "a_max_ms2": round(physics_by_id[did].a_max_ms2, 2),
                "reference_lap_ms": round(ref_ms[did], 3),
                "attributes": _attributes_echo(did),
                "laps": {
                    str(lap): data for lap, data in sorted(speed_breakdown[did].items())
                },
            }
            for did in names
        },
    }
    if usage_active:
        reports = {}
        for did, totals in usage_totals.items():
            report = dict(totals)
            if fuel is None:
                report["fuel_burned_kg"] = None
            if not tyre_active:
                for name in (
                    "distance_wear_laps",
                    "lateral_wear_laps",
                    "longitudinal_wear_laps",
                ):
                    report[name] = None
            reports[did] = {
                **report,
                "current_tyre_wear_laps": cars_by_id[did].tyre_wear_laps,
                "management_factor": management[did] if tyre_active else None,
            }
        result["usage_2d"] = {
            "tyre_active": tyre_active,
            "fuel_active": fuel is not None,
            "reference": asdict(reference_usage),
            "curvature": {
                "distance_m": list(curvature.distances_m),
                "curvature_per_m": list(curvature.curvature_per_m),
            },
            "cars": reports,
        }
        result["assumptions"].append(
            {
                "kind": "dynamic_usage_2d",
                **asdict(usage_parameters),
                "reference_physics": asdict(base_physics),
                "rationale": "Carga lateral estimada por v²*curvatura; índices de desgaste e consumo "
                "normalizados pela mesma volta neutra, sem calibrar os pesos nem "
                "somar a idade/queima por volta ou os fatores de consumo SC/VSC. "
                "Gestão aplicada uma vez; agressividade atua pelo movimento. "
                "Frenagem é proxy de coasting, não acelerador medido. Vazão máxima usa 2025.",
                "sources": [
                    "https://press.pirelli.com/an-important-debut-on-one-of-the-toughest-tracks-for-tyres/",
                    "https://simulation.michelin.com/canopy/technical-articles/save-more-fuel-than-lando-norris-how-to-drive-an-f1-car-efficiently",
                    "https://www.fia.com/sites/default/files/fia_2025_formula_1_technical_regulations_-_issue_01_-_2024-12-11_1.pdf",
                ],
            }
        )
    if pit_lane is not None:
        result["pit_planning_2d"] = {
            "parameters": asdict(pit_planning),
            "cars": strategy_plans,
        }
        result["assumptions"].append(
            {
                "kind": "pit_planning_2d",
                **asdict(pit_planning),
                "rationale": "Troca obrigatória planejada pelo desgaste equivalente com preferência "
                "individual semeada; preserva o último prazo comum e não exige "
                "voltas distintas quando as decisões coincidirem.",
            }
        )
        result["pit_lane_2d"] = {
            "points": [list(point) for point in pit_lane.points],
            "entry_distance_m": pit_lane.entry_distance_m,
            "exit_distance_m": pit_lane.exit_distance_m,
            "service_distance_m": pit_lane.service_distance_m,
            "length_m": pit_lane.length_m,
            "approach_lateral_fraction": pit_parameters.approach_lateral_fraction,
        }
        result["assumptions"].append(
            {
                "kind": "pit_lane_2d",
                "origin": pit_parameters.origin,
                "parameter_version": pit_parameters.parameter_version,
                "speed_limit_kmh": pit_parameters.speed_limit_kmh,
                "approach_distance_m": pit_parameters.approach_distance_m,
                "exit_merge_distance_m": pit_parameters.exit_merge_distance_m,
                "approach_lateral_fraction": pit_parameters.approach_lateral_fraction,
                "service_time_s": pit_parameters.service_time_s,
                "merge_gap_m": pit_parameters.merge_gap_m,
                "refuel_rate_kg_per_s": (
                    fuel.parameters.refuel_rate_kg_per_s if refuel_mode else None
                ),
                "rationale": "Comprimento estimado da polilinha mockada pela escala da pista; "
                "não calibrado. Serviço único representativo, fila sem ultrapassagem, "
                "limite aplicado na entrada e espera por folga na saída. "
                "A perda histórica só orienta a estratégia.",
            }
        )
    if fuel is not None:
        # Bloco que o frontend (``race_playback.py``) consome para a escala do
        # medidor (``max_fuel_kg``), a carga de largada e os reabastecimentos.
        result["fuel"] = {
            "burn_kg_per_lap": round(fuel.burn_kg_per_lap, 4),
            "ms_per_kg": round(fuel.ms_per_kg, 2),
            "lap_length_km": round(fuel.lap_length_km, 3),
            "lap_length_source": fuel.lap_length_source,
            "reference_lap_ms": fuel.reference_lap_ms,
            "max_fuel_kg": fuel.parameters.max_fuel_kg,
            "finish_reserve_kg": fuel.parameters.finish_reserve_kg,
            "range_laps_at_max_fuel": round(fuel.range_laps_at_max_fuel, 1),
            "race_exceeds_fuel_range": total_laps > fuel.range_laps_at_max_fuel,
            "refuelling_allowed": fuel.parameters.refuelling_allowed,
            "start_fuel_kg": {
                did: round(load, 3) for did, load in sorted(start_fuel_kg_by_id.items())
            },
            "refuel_stops": refuel_events,
        }
    return result
