"""Zona de bandeira amarela no motor 2D.

O controle de prova decide *se* ha amarela; este modulo a limita ao trecho do
incidente: ali os carros reduzem, mantem a faixa e nao ganham posicao. Fora da
zona a corrida segue normal. Todos os numeros sao hipoteses assumidas.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from math import sqrt


@dataclass(frozen=True, slots=True)
class YellowZoneParameters:
    version: str = "yellow-zone-assumed-v1"
    origin: str = "assumed"
    #: Extensao antes e depois do ponto do incidente.
    before_m: float = 250.0
    after_m: float = 100.0
    #: Fracao da velocidade normal dentro da zona.
    speed_factor: float = 0.70
    #: Frenagem usada para chegar a zona ja no ritmo dela.
    braking_ms2: float = 15.0
    #: Abaixo desta folga o carro de tras nao anda mais que o da frente.
    follow_gap_m: float = 12.0

    def as_dict(self) -> dict:
        return asdict(self)


ASSUMED_YELLOW_ZONE = YellowZoneParameters()


class YellowZones:
    """Zonas amarelas vigentes, em metros dentro da volta."""

    def __init__(
        self,
        lap_length_m: float,
        parameters: YellowZoneParameters = ASSUMED_YELLOW_ZONE,
    ) -> None:
        self.lap_length_m = lap_length_m
        self.parameters = parameters
        #: Inicio de cada zona no anel.
        self._starts: list[float] = []
        self.length_m = parameters.before_m + parameters.after_m

    def add(self, incident_distance_m: float) -> float:
        """Abra uma zona em volta do incidente e devolva o inicio no anel."""

        start = (incident_distance_m - self.parameters.before_m) % self.lap_length_m
        self._starts.append(start)
        return start

    def clear(self) -> None:
        self._starts.clear()

    def inside(self, distance_m: float) -> bool:
        return any(
            (distance_m - start) % self.lap_length_m <= self.length_m
            for start in self._starts
        )

    def target_speed_ms(self, car, own_target_ms: float, cars) -> float:
        """Reduza na zona (e na frenagem ate ela) sem passar quem vai a frente."""

        if not self._starts:
            return own_target_ms
        p = self.parameters
        slow = own_target_ms * p.speed_factor
        if not self.inside(car.distance_m):
            to_zone = min(
                (start - car.distance_m) % self.lap_length_m for start in self._starts
            )
            return min(own_target_ms, sqrt(slow**2 + 2.0 * p.braking_ms2 * to_zone))
        target = slow
        for other in cars:
            if other is car or other.retired or other.pit_state is not None:
                continue
            gap = (other.distance_m - car.distance_m) % self.lap_length_m
            # Empate exato: so um dos dois cede, para ambos nao pararem.
            if gap < 1e-9 and other.driver_id > car.driver_id:
                continue
            if gap < p.follow_gap_m:
                target = min(target, max(5.0, 0.98 * other.speed_ms))
        return target
