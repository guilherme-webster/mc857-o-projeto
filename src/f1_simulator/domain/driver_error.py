"""Erros de pilotagem que levam a colisao no motor 2D.

A exclusao espacial faz todo piloto parar na hora exata, entao sem erro quase
nao ha impacto. Aqui um piloto em disputa pode errar a freada: por um instante
freia menos que o carro da frente e deixa de ser contido por ele. O impacto, o
dano e o abandono continuam saindo do detector de contato. Todos os numeros sao
hipoteses assumidas, nao calibradas.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True, slots=True)
class DriverErrorParameters:
    version: str = "driver-error-assumed-v1"
    origin: str = "assumed"
    #: Chance por freada disputada, com agressividade e compostura neutras,
    #: pista seca e slider de contato em 1.
    probability: float = 0.025
    #: Disputa: folga entre os corpos e distancia lateral ao carro da frente.
    trigger_gap_m: float = 12.0
    trigger_lateral_m: float = 4.0
    #: Freada: o teto adiante cai abaixo desta fracao do teto atual.
    braking_lookahead_m: float = 120.0
    braking_drop: float = 0.75
    #: Distancia minima ate o mesmo piloto voltar a ser avaliado.
    recheck_m: float = 400.0
    #: Quanto o carro que errou fica acima do da frente (m/s); o sorteio
    #: quadratico torna os impactos fortes mais raros que os leves.
    min_excess_ms: float = 3.0
    excess_range_ms: float = 12.0
    duration_s: float = 2.5

    def __post_init__(self) -> None:
        if not 0.0 <= self.probability <= 1.0:
            raise ValueError("probability deve estar em [0, 1]")

    def as_dict(self) -> dict:
        return asdict(self)


ASSUMED_DRIVER_ERROR = DriverErrorParameters()


@dataclass(slots=True)
class _Error:
    victim_id: str
    excess_ms: float
    until_s: float


class DriverErrors:
    """Estado dos erros de uma corrida."""

    def __init__(
        self,
        composure_by_id: dict[str, float] | None = None,
        aggression_by_id: dict[str, float] | None = None,
        parameters: DriverErrorParameters = ASSUMED_DRIVER_ERROR,
    ) -> None:
        self.parameters = parameters
        self._composure = composure_by_id or {}
        self._aggression = aggression_by_id or {}
        self._active: dict[str, _Error] = {}
        self._next_check_m: dict[str, float] = {}
        self._draws: dict[str, int] = {}

    def probability(self, driver_id: str, risk_multiplier: float) -> float:
        """Sobe com agressividade e risco da pista; cai com a compostura."""

        aggression = self._aggression.get(driver_id, 1.0)
        composure = max(0.1, self._composure.get(driver_id, 1.0))
        return min(
            1.0,
            self.parameters.probability
            * (aggression / composure) ** 2
            * risk_multiplier,
        )

    def consider(self, car, front, gap_m, rng, risk_multiplier, time_s) -> None:
        """Sorteie um erro numa freada disputada (o chamador confere a freada)."""

        p = self.parameters
        did = car.driver_id
        if (
            did in self._active
            or gap_m > p.trigger_gap_m
            or abs(front.lateral_m - car.lateral_m) > p.trigger_lateral_m
            or car.distance_m < self._next_check_m.get(did, 0.0)
        ):
            return
        self._next_check_m[did] = car.distance_m + p.recheck_m
        draw = self._draws[did] = self._draws.get(did, 0) + 1
        label = f"driver-error:{did}:{draw}"
        if rng.uniform01(label) >= self.probability(did, risk_multiplier):
            return
        excess = p.min_excess_ms + p.excess_range_ms * rng.uniform01(f"{label}:size") ** 2
        self._active[did] = _Error(front.driver_id, excess, time_s + p.duration_s)

    def victim_of(self, driver_id: str) -> str | None:
        error = self._active.get(driver_id)
        return None if error is None else error.victim_id

    def speed_floor_ms(self, driver_id: str, victim_speed_ms: float) -> float:
        """Ritmo que o carro mantem por ter freado tarde."""

        return victim_speed_ms + self._active[driver_id].excess_ms

    def expired(self, driver_id: str, time_s: float) -> bool:
        error = self._active.get(driver_id)
        return error is not None and time_s >= error.until_s

    def finish(self, driver_id: str) -> None:
        self._active.pop(driver_id, None)

    def clear(self) -> None:
        self._active.clear()
