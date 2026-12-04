"""Procedimento de bandeira vermelha no motor 2D.

O controle de prova (``race_control``) decide *se* ha bandeira vermelha; este
modulo conduz o pelotao enquanto ela dura, sem mudar a ordem da corrida:

``off`` -> ``pitting`` (todos vem devagar e param em fila no pit lane, o lider
na frente) -> ``stopped`` (corrida suspensa; troca de pneus livre) ->
``unlapping`` (so se houver retardatarios: dao uma volta sozinhos e voltam a
fila, recuperando uma volta) -> ``formation`` (saem na mesma ordem e dao uma volta atras do safety car) ->
``grid`` (param nas posicoes do grid) -> ``off`` com largada parada.

Cada carro mira a entrada dos boxes e o lugar no grid descontando as voltas de
atraso que ja tinha, e nada e teleportado: a volta recuperada e percorrida.
Quem estava duas ou mais voltas atras recupera so uma.
Todos os numeros sao hipoteses assumidas, nao calibradas.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from math import ceil, sqrt

from f1_simulator.domain.pit_lane import (
    PitLanePath,
    PitLaneState,
    PitStopRequest,
    pit_transit_speed_ms,
)

OFF = "off"
PITTING = "pitting"
STOPPED = "stopped"
UNLAPPING = "unlapping"
FORMATION = "formation"
GRID = "grid"


@dataclass(frozen=True, slots=True)
class RedFlagParameters:
    """Duracoes e ritmos do procedimento (``assumed``)."""

    version: str = "red-flag-assumed-v4"
    origin: str = "assumed"
    #: Tempo parado nos boxes. Numa corrida real costuma ser bem maior.
    suspension_s: float = 60.0
    #: Espera no grid, ja parados, antes da largada.
    grid_hold_s: float = 5.0
    #: Limite para quem nao conseguir parar exatamente na posicao.
    grid_timeout_s: float = 90.0
    #: Multiplicadores do tempo de volta (maior e mais lento).
    return_lap_time_factor: float = 1.60
    formation_catch_up_factor: float = 1.60
    queue_spacing_m: float = 7.0
    follow_gap_m: float = 14.0
    grid_braking_ms2: float = 6.0
    pit_acceleration_ms2: float = 6.0
    #: Trecho final em que o carro freia para parar na vaga da fila.
    pit_braking_m: float = 35.0
    grid_lineup_m: float = 200.0
    #: Distancia a partir da qual o safety car reduz para esperar o lider
    #: (cerca de dez comprimentos de carro).
    safety_car_max_gap_m: float = 50.0

    def as_dict(self) -> dict:
        return asdict(self)


ASSUMED_RED_FLAG = RedFlagParameters()


class RedFlagProcedure:
    """Estado mutavel da paralisacao numa corrida.

    No pit lane a velocidade varia como numa visita normal
    (``pit_transit_speed_ms``), limitada por ``pit_speed_ms``.

    ``grid_slots`` sao pares ``(recuo_m, lateral_m)`` do grid de largada, da
    pole para o ultimo. ``on_event(nome)`` recebe ``"stopped"``, ``"unlapping"``,
    ``"formation"``,
    ``"grid"`` e ``"green"`` no instante de cada transicao.
    """

    def __init__(
        self,
        path: PitLanePath,
        pit_speed_ms: float,
        grid_slots: list[tuple[float, float]],
        race_distance_m: float,
        on_event=None,
        parameters: RedFlagParameters = ASSUMED_RED_FLAG,
    ) -> None:
        self.path = path
        self.parameters = parameters
        self._pit_speed_ms = pit_speed_ms
        self._grid_slots = grid_slots
        self._race_distance_m = race_distance_m
        self._on_event = on_event
        self.phase = OFF
        self._order: list = []
        self._entry: dict[str, float] = {}
        self._grid_target: dict[str, float] = {}
        self._grid_lateral: dict[str, float] = {}
        self._timer_s = 0.0
        self._spacing_m = parameters.queue_spacing_m
        self._lapped: list = []
        #: Retardatarios que ainda nao sairam para a volta extra.
        self._to_leave: set[str] = set()

    @property
    def active(self) -> bool:
        return self.phase != OFF

    def start(self, cars) -> bool:
        """Inicie a paralisacao; ``False`` se a corrida acabaria antes da volta."""

        lap = self.path.lap_length_m
        running = sorted(
            (c for c in cars if not c.retired and c.distance_m < self._race_distance_m),
            key=lambda c: (-c.distance_m, c.driver_id),
        )
        if self.active or not running:
            return False
        leader = running[0]
        entry = self.path.next_entry(leader.distance_m)
        exit_m = self.path.race_distance(entry, self.path.length_m)
        line = ceil((exit_m + 0.8 * lap) / lap) * lap
        if line > self._race_distance_m - 0.5 * lap:
            return False
        self._order = running
        self._spacing_m = min(
            self.parameters.queue_spacing_m,
            max(0.0, self.path.length_m - 5.0) / len(running),
        )
        self._lapped = []
        self._to_leave = set()
        for rank, car in enumerate(running):
            laps_down = int((leader.distance_m - car.distance_m) // lap)
            offset, lateral = self._grid_slots[rank]
            self._entry[car.driver_id] = entry - laps_down * lap
            self._grid_target[car.driver_id] = line - laps_down * lap - offset
            self._grid_lateral[car.driver_id] = lateral
            if laps_down:
                self._lapped.append(car)
        self.phase = PITTING
        return True

    def _running(self) -> list:
        return [c for c in self._order if not c.retired]

    def _slot_m(self, car) -> float:
        rank = self._running().index(car)
        return self.path.length_m - 3.0 - rank * self._spacing_m

    def _change(self, phase: str, name: str) -> None:
        self.phase = phase
        self._timer_s = 0.0
        if self._on_event is not None:
            self._on_event(name)

    def _queued(self, car) -> bool:
        return (
            car.red_flag_visit
            and car.pit_state.path_distance_m >= self._slot_m(car) - 0.5
        )

    def _resume(self, safety_car) -> None:
        if safety_car is not None:
            safety_car.lead_from_pits()
        self._change(FORMATION, "formation")

    def advance(self, dt_s: float, safety_car=None) -> None:
        """Avance as transicoes; chamado uma vez por passo, antes dos carros."""

        if not self.active:
            return
        p = self.parameters
        running = self._running()
        if (
            safety_car is not None
            and running
            and self.phase in (FORMATION, GRID)
        ):
            lap = self.path.lap_length_m
            gap = (safety_car.distance_m - running[0].distance_m) % lap
            safety_car.speed_limit_ms = (
                0.7 * running[0].speed_ms
                if p.safety_car_max_gap_m < gap < 0.75 * lap
                else None
            )
        if self.phase == PITTING:
            if all(self._queued(c) for c in running):
                self._change(STOPPED, "stopped")
        elif self.phase == STOPPED:
            self._timer_s += dt_s
            if self._timer_s >= p.suspension_s:
                self._to_leave = {c.driver_id for c in self._lapped if not c.retired}
                if self._to_leave:
                    self._change(UNLAPPING, "unlapping")
                else:
                    self._resume(safety_car)
        elif self.phase == UNLAPPING:
            if not self._to_leave & {c.driver_id for c in running} and all(
                self._queued(c) for c in running
            ):
                self._resume(safety_car)
        elif self.phase == FORMATION:
            if safety_car is not None and not safety_car.leaving_pits:
                safety_car.call_in()
            if running and all(
                not c.red_flag_visit
                and self._grid_target[c.driver_id] - c.distance_m < p.grid_lineup_m
                for c in running[:1]
            ):
                self._change(GRID, "grid")
        elif self.phase == GRID:
            parked = all(self._parked(c) for c in running)
            if parked or self._timer_s > 0.0:
                self._timer_s += dt_s
            # Sem todos parados, o relogio so corre depois que o lider para.
            elif running and self._parked(running[0]):
                self._timer_s = dt_s
            limit = p.grid_hold_s if parked else p.grid_timeout_s
            if self._timer_s >= limit or not running:
                for car in running:
                    car.start_line_m = (
                        self._grid_target[car.driver_id]
                        + self._grid_slots[self._order.index(car)][0]
                    )
                    car.speed_ms = 0.0
                if safety_car is not None:
                    safety_car.withdraw()
                self._change(OFF, "green")

    def _parked(self, car) -> bool:
        return (
            not car.red_flag_visit
            and self._grid_target[car.driver_id] - car.distance_m < 1.0
            and car.speed_ms < 0.5
        )

    def request_entry(self, car) -> None:
        """Mantenha reservada a entrada de quem ainda precisa vir aos boxes."""

        returning = self.phase == UNLAPPING and car.driver_id not in self._to_leave
        if (
            (self.phase == PITTING or (returning and car in self._lapped))
            and car.pit_state is None
            and car.driver_id in self._entry
        ):
            entry = self._entry[car.driver_id]
            if entry <= car.distance_m:
                entry = self.path.next_entry(car.distance_m)
            car.pit_request = PitStopRequest(entry, 1.0)

    def enter(self, car) -> None:
        """O carro acabou de entrar no pit lane por causa da vermelha."""

        car.red_flag_visit = True
        car.pit_state = PitLaneState()
        car.overtaking = None

    def move_in_pit(self, car, dt_s: float) -> None:
        """Leve o carro ao lugar na fila ou, na saida, de volta a pista."""

        assert car.pit_state is not None and car.pit_request is not None
        position = car.pit_state.path_distance_m
        leaving = self.phase == UNLAPPING and car.driver_id in self._to_leave
        if leaving:
            target = self.path.length_m
            # Saem na ordem da fila, um afastado do outro; passam pelos parados.
            index = self._lapped.index(car)
            ahead = next(
                (c for c in reversed(self._lapped[:index]) if not c.retired), None
            )
            if ahead is not None and (
                ahead.driver_id in self._to_leave or not self._clear_of_exit(ahead, car)
            ):
                position_limit = self.path.length_m - 0.5
                if ahead.driver_id in self._to_leave:
                    position_limit = min(
                        position_limit,
                        ahead.pit_state.path_distance_m - self._spacing_m,
                    )
                target = position_limit
        elif self.phase in (PITTING, STOPPED, UNLAPPING):
            target = self._slot_m(car)
        else:
            target = self.path.length_m
            running = self._running()
            rank = running.index(car)
            if rank:
                ahead = running[rank - 1]
                if ahead.red_flag_visit:
                    target = min(
                        target, ahead.pit_state.path_distance_m - self._spacing_m
                    )
                else:
                    # So volta a pista com o da frente ja afastado da saida,
                    # senao surgiria sobre ele e trocaria a ordem da fila.
                    if not self._clear_of_exit(ahead, car):
                        target = min(target, self.path.length_m - 0.5)
        speed = self._pit_lane_speed_ms(car, position, target, dt_s)
        # Colado em quem vai a frente na fila: alivia aos poucos, sem parar
        # de repente.
        if self.phase == PITTING:
            running = self._running()
            rank = running.index(car)
            if rank and running[rank - 1].red_flag_visit:
                ahead = running[rank - 1]
                gap = ahead.pit_state.path_distance_m - position
                if 0.0 <= gap < self._spacing_m and ahead.speed_ms > 0.0:
                    speed = min(
                        speed,
                        max(
                            0.8 * ahead.speed_ms,
                            car.speed_ms - self.parameters.pit_acceleration_ms2 * dt_s,
                        ),
                    )
        step = max(0.0, min(target - position, speed * dt_s))
        position += step
        car.pit_state = PitLaneState(position)
        car.speed_ms = step / dt_s
        car.distance_m = self.path.race_distance(
            car.pit_request.entry_distance_m, position
        )
        if (
            leaving or self.phase in (FORMATION, GRID)
        ) and position >= self.path.length_m - 1e-9:
            if leaving:
                # A volta extra termina na proxima entrada: uma volta a menos
                # de atraso na fila e no grid.
                self._to_leave.discard(car.driver_id)
                self._entry[car.driver_id] += self.path.lap_length_m
                self._grid_target[car.driver_id] += self.path.lap_length_m
            car.red_flag_visit = False
            car.pit_state = None
            car.pit_request = None
            car.target_lateral_m = car.lateral_m

    def _pit_lane_speed_ms(
        self, car, position_m: float, target_m: float, dt_s: float
    ) -> float:
        p = self.parameters
        speed = min(
            self._pit_speed_ms,
            pit_transit_speed_ms(car.pit_pace, position_m, self.path.length_m),
        )
        remaining = target_m - position_m
        # So freia para parar; na saida o alvo e o fim do pit lane.
        if target_m < self.path.length_m - 1.0 and remaining < p.pit_braking_m:
            speed = max(1.0, speed * (max(0.0, remaining) / p.pit_braking_m) ** 0.6)
        return min(speed, car.speed_ms + p.pit_acceleration_ms2 * dt_s)

    def _clear_of_exit(self, ahead, car) -> bool:
        """``ahead`` ja se afastou do ponto em que ``car`` volta a pista."""

        exit_m = self.path.race_distance(
            car.pit_request.entry_distance_m, self.path.length_m
        )
        lap = self.path.lap_length_m
        gap = (ahead.distance_m - exit_m) % lap
        return self.parameters.follow_gap_m <= gap < lap / 2

    def lateral_target_m(self, car, usable_m: float) -> float:
        """Centro da pista; perto do grid, o lado da propria posicao."""

        target = self._grid_target.get(car.driver_id)
        if (
            self.phase in (FORMATION, GRID)
            and target is not None
            and target - car.distance_m < self.parameters.grid_lineup_m
        ):
            return max(-usable_m, min(usable_m, self._grid_lateral[car.driver_id]))
        return 0.0

    def target_speed_ms(self, car, own_target_ms: float, safety_car=None) -> float:
        p = self.parameters
        if self.phase in (PITTING, UNLAPPING):
            return own_target_ms / p.return_lap_time_factor
        if self.phase == STOPPED:
            return 0.0
        running = self._running()
        rank = running.index(car)
        target = own_target_ms / p.formation_catch_up_factor
        remaining = self._grid_target[car.driver_id] - car.distance_m
        if rank:
            # No grid as vagas ficam mais juntas que a fila: perto delas vale
            # so a frenagem ate a propria posicao.
            ahead = running[rank - 1]
            gap = (ahead.distance_m - car.distance_m) % self.path.lap_length_m
            if gap < p.follow_gap_m and remaining > p.grid_lineup_m:
                target = min(target, ahead.speed_ms)
        elif safety_car is not None and safety_car.on_track:
            gap = (safety_car.distance_m - car.distance_m) % self.path.lap_length_m
            if gap < 2 * p.follow_gap_m:
                target = min(target, safety_car.speed_ms)
        return min(target, sqrt(max(0.0, 2.0 * p.grid_braking_ms2 * remaining)))

    def limit_distance_m(self, car, proposed_m: float) -> float:
        """Ninguem passa da propria posicao no grid antes da largada."""

        if self.phase in (FORMATION, GRID):
            return min(proposed_m, max(car.distance_m, self._grid_target[car.driver_id]))
        return proposed_m
