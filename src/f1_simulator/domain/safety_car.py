"""Safety car como carro em pista no motor 2D.

O controle de prova (``race_control``) decide *se* ha safety car; este modulo
decide como o pelotao se comporta enquanto ele esta na pista. O safety car nao
e um competidor: nao entra na classificacao nem na exclusao de corpos, apenas
limita a velocidade de quem vem atras.

Ciclo (``phase``):

``off`` -> ``collecting`` (sai dos boxes devagar; quem esta entre ele e o lider
passa, ate o lider ficar logo atras)
-> ``leading`` (lider encostado; ninguem ultrapassa; com a fila formada, os
carros com volta a menos sao autorizados a se desdobrar) -> ``returning``
(segue ate a entrada dos boxes) -> ``in_pits`` (lider mantem o ritmo ate a
linha) -> ``off``, quando cada carro segura a posicao ate cruzar a linha.

Faixa lateral: como os pilotos que vao parar, o safety car que volta aos boxes
encosta no lado da entrada nos ``pit_approach_m`` metros finais, e ao sair dos
boxes segue desse lado por ``pit_exit_merge_m`` metros antes de voltar ao
centro. A velocidade lateral vem de ``lateral_speed_ms`` (a mesma regra dos
carros). Essa faixa so serve para o desenho: o safety car nao entra na
exclusao de corpos, entao ``lateral_m`` nao muda nenhuma corrida.

Todos os numeros sao hipoteses assumidas, nao calibradas.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass

OFF = "off"
COLLECTING = "collecting"
LEADING = "leading"
RETURNING = "returning"
IN_PITS = "in_pits"


@dataclass(frozen=True, slots=True)
class SafetyCarParameters:
    """Ritmos e distancias do safety car (``assumed``).

    Os fatores multiplicam o tempo de volta (maior e mais lento). Quem esta
    longe da fila anda em ``catch_up_lap_time_factor``, mais rapido que o
    safety car e abaixo do ritmo de corrida, como o tempo minimo da F1.
    """

    version: str = "safety-car-assumed-v4"
    origin: str = "assumed"
    catch_up_lap_time_factor: float = 1.40
    leading_lap_time_factor: float = 2.00
    #: Ritmo enquanto procura o lider: bem lento, para ser alcancado logo.
    collecting_lap_time_factor: float = 4.00
    #: Distancia (m) em que o lider, sem ninguem no meio, passa a ser guiado.
    pickup_distance_m: float = 200.0
    #: Intervalo da fila em segundos: em metros ele encolhe nas curvas junto
    #: com a velocidade, em vez de frear a fila inteira em cada uma.
    queue_gap_s: float = 0.5
    approach_m: float = 120.0
    minimum_gap_m: float = 8.0
    side_by_side_m: float = 5.5
    formed_gap_m: float = 45.0
    unlap_lateral_fraction: float = 0.8
    unlap_pull_out_m: float = 60.0
    #: Quem esta se desdobrando anda acima do ritmo de busca, para passar o
    #: safety car em tempo util.
    unlap_speed_factor: float = 1.25

    def as_dict(self) -> dict:
        return asdict(self)


ASSUMED_SAFETY_CAR = SafetyCarParameters()
#: Frenagem (m/s^2) que o lider consegue usar para ficar atras na captura.
PICKUP_BRAKING_MS2 = 15.0


class SafetyCar:
    """Estado mutavel do safety car numa corrida.

    ``reference_speed(distance_m)`` devolve o teto fisico (m/s) de um carro de
    referencia; ``exit_ring_m``/``entry_ring_m`` sao a saida e a entrada dos
    boxes em metros dentro da volta.
    """

    def __init__(
        self,
        lap_length_m: float,
        reference_speed: Callable[[float], float],
        *,
        exit_ring_m: float = 0.0,
        entry_ring_m: float = 0.0,
        pit_length_m: float = 0.0,
        pit_service_m: float = 0.0,
        pit_speed_ms: float = 80.0 / 3.6,
        pit_lateral_m: float = 0.0,
        pit_approach_m: float = 0.0,
        pit_exit_merge_m: float = 0.0,
        lateral_speed_ms: Callable[[float], float] | None = None,
        parameters: SafetyCarParameters = ASSUMED_SAFETY_CAR,
    ) -> None:
        self.lap_length_m = lap_length_m
        self.parameters = parameters
        self._reference_speed = reference_speed
        self._exit_ring_m = exit_ring_m % lap_length_m
        self._entry_ring_m = entry_ring_m % lap_length_m
        self._pit_length_m = pit_length_m
        self._pit_service_m = pit_service_m
        self._pit_speed_ms = pit_speed_ms
        #: Lateral (m, com sinal) em que os carros entram e saem dos boxes: o
        #: mesmo ``entry_side * usable * approach_lateral_fraction`` do motor.
        self._pit_lateral_m = pit_lateral_m
        self._pit_approach_m = pit_approach_m
        self._pit_exit_merge_m = pit_exit_merge_m
        self._lateral_speed_ms = lateral_speed_ms
        #: Deslocamento lateral atual (m) a partir do eixo da pista.
        self.lateral_m = 0.0
        #: Distancia acumulada ate onde segue do lado dos boxes apos sair deles.
        self._merge_until_m: float | None = None
        #: Posicao no percurso dos boxes (m), ou ``None`` fora deles. Corre a
        #: parte da fase: o verde nao espera o carro estacionar.
        self.pit_distance_m: float | None = None
        self._leaving_pits = False
        self.phase = OFF
        #: Posicao acumulada no anel (m); so o resto por volta tem significado.
        self.distance_m = 0.0
        self.speed_ms = 0.0
        #: Teto imposto de fora (espera pelo lider na relargada pos-vermelha).
        self.speed_limit_ms: float | None = None
        #: Fracao do ritmo seco que pista, chuva e pneu deixam ao lider. Sem
        #: ela o safety car anda no seco, a fila molhada quase nao o alcanca e a
        #: neutralizacao se arrasta.
        self.condition = 1.0
        self.formed = False
        self._unlap_authorized = False
        self._unlapping: set[str] = set()
        # Quem ja encostou na fila. A distancia entre carros estica nas retas
        # e encolhe nas curvas, entao basta ter encostado uma vez.
        self._joined: set[str] = set()
        #: ``driver_id -> distancia de corrida`` ate onde segura a posicao.
        self._hold_until: dict[str, float] = {}

    @property
    def on_track(self) -> bool:
        return self.phase in (COLLECTING, LEADING, RETURNING)

    @property
    def leaving_pits(self) -> bool:
        return self.pit_distance_m is not None and self._leaving_pits

    @property
    def active(self) -> bool:
        return self.phase != OFF

    def deploy(self) -> None:
        """Saia dos boxes; um safety car ja ativo continua onde esta."""

        if self.phase in (COLLECTING, LEADING):
            return
        if self.phase != RETURNING:
            self.distance_m = self._exit_ring_m
            self.speed_ms = 0.0
            self.lateral_m = 0.0
            self._merge_until_m = None
            self.phase = COLLECTING
            if self._pit_length_m > 0:
                # Parte do ponto de servico, o mesmo em que os carros param.
                self.pit_distance_m = self._pit_service_m
                self._leaving_pits = True
        else:
            self.phase = LEADING
        self.formed = False
        self._unlap_authorized = False
        self._unlapping.clear()
        self._joined.clear()
        self._hold_until.clear()

    def lead_from_pits(self) -> None:
        """Saia da frente da fila parada no pit lane (relargada pos-vermelha)."""

        self.withdraw()
        self.distance_m = self._exit_ring_m
        self.speed_ms = 0.0
        self.phase = LEADING
        if self._pit_length_m > 0:
            self.pit_distance_m = self._pit_length_m - 0.5
            self._leaving_pits = True

    def ready_to_return(self) -> bool:
        """Fila formada e retardatarios ja desdobrados."""

        return self.phase == LEADING and self.formed and not self._unlapping

    def call_in(self) -> None:
        if self.phase in (COLLECTING, LEADING):
            self.phase = RETURNING
            self._unlapping.clear()

    def restart(self, cars) -> None:
        """Bandeira verde: cada carro so disputa depois de cruzar a linha."""

        self.phase = OFF
        self._unlapping.clear()
        self._hold_until = {
            car.driver_id: (car.distance_m // self.lap_length_m + 1)
            * self.lap_length_m
            for car in cars
            if not car.retired
        }
        # O lider acabou de cruzar a linha (e o que dispara o verde).
        running = [car for car in cars if not car.retired]
        if running:
            leader = max(running, key=lambda car: car.distance_m)
            self._hold_until.pop(leader.driver_id, None)

    def withdraw(self) -> None:
        """Retire sem relargada (bandeira vermelha ou fim da corrida)."""

        self.pit_distance_m = None
        self.speed_limit_ms = None
        self.lateral_m = 0.0
        self._merge_until_m = None
        self.phase = OFF
        self._unlapping.clear()
        self._hold_until.clear()

    def holds_position(self, car) -> bool:
        limit = self._hold_until.get(car.driver_id)
        if limit is None:
            return False
        if car.distance_m >= limit:
            del self._hold_until[car.driver_id]
            return False
        return True

    @property
    def unlap_authorized(self) -> bool:
        return self._unlap_authorized and bool(self._unlapping)

    def unlapping(self, car) -> bool:
        return car.driver_id in self._unlapping

    def _ahead(self, car, cars, race_distance_m):
        """Carro em pista imediatamente a frente no anel, em qualquer faixa."""

        best, best_gap = None, self.lap_length_m / 2
        for other in cars:
            if (
                other is car
                or other.retired
                or other.pit_state is not None
                or other.distance_m >= race_distance_m
            ):
                continue
            gap = (other.distance_m - car.distance_m) % self.lap_length_m
            # Empate exato: so um dos dois cede, para ambos nao pararem.
            if gap < 1e-9 and other.driver_id > car.driver_id:
                continue
            if gap < best_gap:
                best, best_gap = other, gap
        return best, best_gap

    def _gap_to_safety_car(self, car) -> float:
        return (self.distance_m - car.distance_m) % self.lap_length_m

    def _advance_in_pits(self, dt_s: float) -> None:
        self.speed_ms = self._pit_speed_ms
        self.pit_distance_m += self.speed_ms * dt_s
        if self._leaving_pits:
            if self.pit_distance_m >= self._pit_length_m:
                self.pit_distance_m = None
                self.distance_m = self._exit_ring_m
                # Volta a pista pelo lado dos boxes, como os pilotos.
                self.lateral_m = self._pit_lateral_m
                self._merge_until_m = self.distance_m + self._pit_exit_merge_m
        elif self.pit_distance_m >= self._pit_service_m:
            self.pit_distance_m = None

    def advance(self, cars, dt_s: float, race_distance_m: float) -> None:
        """Mova o safety car um passo e atualize fila e desdobramento."""

        self._advance_along(cars, dt_s, race_distance_m)
        self._advance_lateral(dt_s)

    def _target_lateral_m(self) -> float:
        """Faixa desejada: lado dos boxes na chegada e na saida, senao o eixo."""

        if not self.on_track:
            return self.lateral_m
        if self.phase == RETURNING:
            to_entry = (
                self._entry_ring_m - self.distance_m % self.lap_length_m
            ) % self.lap_length_m
            if to_entry <= self._pit_approach_m:
                return self._pit_lateral_m
        if self._merge_until_m is not None:
            if self.distance_m < self._merge_until_m:
                return self._pit_lateral_m
            self._merge_until_m = None
        return 0.0

    def _advance_lateral(self, dt_s: float) -> None:
        """Leve ``lateral_m`` ao alvo com a velocidade lateral dos carros."""

        target = self._target_lateral_m()
        if self._lateral_speed_ms is None:
            # Sem regra de velocidade lateral (testes, motores sem pit lane),
            # a faixa muda de uma vez.
            self.lateral_m = target
            return
        delta = target - self.lateral_m
        step = self._lateral_speed_ms(self.speed_ms) * dt_s
        self.lateral_m += max(-step, min(step, delta))

    def _advance_along(self, cars, dt_s: float, race_distance_m: float) -> None:
        """Movimento ao longo da pista, fases, fila e desdobramento."""

        if self.pit_distance_m is not None:
            leaving = self._leaving_pits
            self._advance_in_pits(dt_s)
            if leaving:
                return
        if not self.active:
            return
        running = [car for car in cars if not car.retired]
        if not running or max(c.distance_m for c in running) >= race_distance_m:
            self.withdraw()
            return
        if not self.on_track:
            return
        p = self.parameters
        leader = max(running, key=lambda car: car.distance_m)
        factor = (
            p.collecting_lap_time_factor
            if self.phase == COLLECTING
            else p.leading_lap_time_factor
        )
        # O ritmo do lider ja vem reduzido pelo fator de busca; devolve-o para
        # sobrar so o efeito das condicoes.
        self.condition = min(1.0, leader.speed_scale * p.catch_up_lap_time_factor)
        self.speed_ms = (
            self._reference_speed(self.distance_m) * self.condition / factor
        )
        if self.speed_limit_ms is not None:
            self.speed_ms = min(self.speed_ms, self.speed_limit_ms)
        before = self.distance_m % self.lap_length_m
        step = self.speed_ms * dt_s
        self.distance_m += step
        if self.phase == RETURNING:
            if (self._entry_ring_m - before) % self.lap_length_m <= step:
                self.phase = IN_PITS
                if self._pit_length_m > 0:
                    self.pit_distance_m = 0.0
                    self._leaving_pits = False
            return
        if self.phase == COLLECTING:
            gap = self._gap_to_safety_car(leader)
            if (
                leader.pit_state is None
                and gap <= p.pickup_distance_m
                # Um lider que sai da pit lane colado e rapido demais passa do
                # safety car; dar a fila como assumida prenderia os demais.
                and leader.speed_ms**2 - self.speed_ms**2
                <= 2.0 * PICKUP_BRAKING_MS2 * gap
                and not any(
                    car is not leader
                    and car.pit_state is None
                    and 0 < self._gap_to_safety_car(car) < gap
                    for car in running
                )
            ):
                self.phase = LEADING
            return

        # Quem passou o safety car terminou de se desdobrar. O intervalo curto
        # logo a frente dele identifica a passagem.
        for car in running:
            if car.driver_id not in self._unlapping:
                continue
            passed = (car.distance_m - self.distance_m) % self.lap_length_m
            if car.pit_state is not None or p.formed_gap_m < passed < p.approach_m:
                self._unlapping.discard(car.driver_id)
        for car in running:
            if (
                min(
                    self._ahead(car, cars, race_distance_m)[1],
                    self._gap_to_safety_car(car),
                )
                <= p.formed_gap_m
            ):
                self._joined.add(car.driver_id)
        # Retardatarios longe da fila nao a atrasam: eles vao se desdobrar.
        self.formed = all(
            car.driver_id in self._joined
            for car in running
            if car.pit_state is None
            and car.driver_id not in self._unlapping
            and leader.distance_m - car.distance_m < self.lap_length_m
        )
        if self.formed and not self._unlap_authorized:
            self._unlap_authorized = True
            self._unlapping = {
                car.driver_id
                for car in running
                if car.pit_state is None
                and leader.distance_m - car.distance_m >= self.lap_length_m
            }

    def target_speed_ms(self, car, own_target_ms: float, cars, race_distance_m) -> float:
        """Ajuste o teto do carro: limita na fila, libera quem se desdobra."""

        if not self.active:
            return own_target_ms
        p = self.parameters
        if car.driver_id in self._unlapping:
            return own_target_ms * p.unlap_speed_factor
        # Enquanto o lider nao encosta, quem se agrupa segue no ritmo de busca;
        # no ritmo da fila ninguem alcancaria o safety car.
        pace = self._reference_speed(car.distance_m) * self.condition / (
            p.catch_up_lap_time_factor
            if self.phase == COLLECTING
            else p.leading_lap_time_factor
        )
        ahead, gap = self._ahead(car, cars, race_distance_m)
        running = [c for c in cars if not c.retired]
        leader = max(running, key=lambda c: c.distance_m)
        if self.phase == IN_PITS and car is leader:
            return min(own_target_ms, pace)
        # Procurando o lider, so ele obedece ao safety car; os outros passam.
        if (
            self.on_track
            and not self.leaving_pits
            and (self.phase != COLLECTING or car is leader)
        ):
            to_safety_car = self._gap_to_safety_car(car)
            if to_safety_car < gap:
                ahead, gap = self, to_safety_car
        if ahead is None or gap >= p.approach_m:
            return own_target_ms
        desired = max(p.minimum_gap_m, p.queue_gap_s * pace)
        if gap > desired:
            share = (gap - desired) / (p.approach_m - desired)
            target = min(own_target_ms, pace + max(0.0, own_target_ms - pace) * share)
        else:
            target = min(own_target_ms, pace * max(0.7, gap / desired))
        if gap < p.side_by_side_m:
            # Emparelhado: um cede para os dois entrarem em fila.
            target = min(target, max(ahead.speed_ms * 0.9, pace * 0.3))
        return target
