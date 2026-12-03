"""Decomposicao da velocidade de um carro para o grafico da reproducao.

Le a decomposicao da velocidade (``speed_scale`` e as fatias do motor 2D) e
``result["speed_profiles"]`` (teto fisico por ponto) e devolve, para um
instante, as fatias que somam a velocidade maxima de reta do carro. A
decomposicao vem da amostra da trajetoria (por tick) quando a corrida a traz;
corridas salvas antes disso caem no registro por volta de ``speed_breakdown``:

- ``corner``: quanto a curvatura do ponto atual tira do teto de reta;
- ``tyre``/``fuel``/``weather``/``noise``/``race_control``: quanto cada condicao
  tira do que a curva deixou, repartido pelas parcelas que o motor cobrou na
  volta. ``noise`` e o desvio de ritmo do piloto naquela volta, escalado pelo
  ``consistency_factor``; corridas antigas nao o trazem e ele vale zero;
- ``effective``: a velocidade que sobra, o que o carro faz agora.

As fatias sao fracoes de ``v_max`` e somam ~1.0. Fronteira: o modulo so le o
resultado; nao simula nem corrige o motor.

A parcela de combustivel pode oscilar mesmo com massa constante: ela escala
com o teto local da pista, menor nas curvas. Entre voltas, a conversao das
penalidades de tempo em velocidade tambem depende dos demais fatores. Para
acompanhar o efeito isolado da massa, consulte ``fuel_ms`` no resultado.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass

#: Ordem de empilhamento e rotulos das penalidades, do mais proximo da
#: velocidade efetiva para o topo da barra.
PENALTY_FACTORS = ("tyre", "fuel", "weather", "noise", "race_control")

#: Piso da fatia de clima na reta, como fracao do clima medio da volta. A chuva
#: concentra a perda nas curvas (``mu``), mas a reta nao e imune (aquaplanagem,
#: tracao na saida): com 0.15, a reta mostra ~15% do clima medio e as curvas o
#: resto. So afeta a EXIBICAO da decomposicao; a fisica do movimento nao muda.
WEATHER_STRAIGHT_SHARE = 0.15


@dataclass(frozen=True, slots=True)
class SpeedBreakdown:
    """Fatias da velocidade de um carro num instante, em fracao de ``v_max``.

    ``effective + transient + corner + sum(penalties.values())`` vale ~1.0.
    As fatias, do que o carro faz agora ao que falta para o teto de reta:

    - ``effective``: a velocidade real do carro agora;
    - ``transient``: a diferenca para a velocidade de regime do ponto. Positivo
      quando o carro ainda acelera para o alvo (saindo de curva); negativo
      quando esta acima do alvo (freando ou por inercia);
    - ``corner``: o quanto a curvatura do ponto baixa o teto de reta;
    - ``penalties``: pneu, combustivel, clima, variacao de ritmo da volta e
      controle de prova. Negativo e um ganho (pneu macio novo mais rapido que
      a referencia, ou uma volta acima da media do piloto).
    """

    driver_id: str
    v_max_kmh: float
    speed_kmh: float
    effective: float
    transient: float
    corner: float
    penalties: Mapping[str, float]
    ceiling_frac: float  # teto local / v_max; permite exibir penalidades como % do teto
    grip_factor: float | None = None
    a_max_ms2: float | None = None

    @property
    def effective_pct(self) -> float:
        return self.effective * 100.0

    @property
    def corner_pct(self) -> float:
        return self.corner * 100.0


class SpeedBreakdownReader:
    """Constroi ``SpeedBreakdown`` por carro a partir do resultado da corrida."""

    def __init__(self, race: Mapping[str, object]) -> None:
        breakdown = race.get("speed_breakdown") or {}
        self._cars = breakdown.get("cars", {}) if isinstance(breakdown, Mapping) else {}
        self._damage_speed_loss = float((race.get("contact_model") or {}).get("maximum_speed_loss", 0.0))
        self._damage_events: dict[str, list[tuple[float, float]]] = {}
        for event in race.get("contact_events_2d") or ():
            for driver_id, damage in (event.get("damage_by_driver") or {}).items():
                self._damage_events.setdefault(driver_id, []).append((float(event["time_ms"]), float(damage)))
        for events in self._damage_events.values():
            events.sort()
        profiles = race.get("speed_profiles") or {}
        # Teto fisico por ponto, pre-ordenado por distancia para a busca.
        self._ceiling: dict[str, tuple[list[float], list[float]]] = {}
        if isinstance(profiles, Mapping):
            for did, samples in profiles.items():
                if not samples:
                    continue
                dists = [float(s["distance_m"]) for s in samples]
                speeds = [float(s["speed_ms"]) * 3.6 for s in samples]
                self._ceiling[did] = (dists, speeds)

    @property
    def available(self) -> bool:
        """Se a corrida traz a decomposicao; falso em corridas antigas."""

        return bool(self._cars)

    def v_max_kmh(self, driver_id: str) -> float | None:
        """Velocidade base (teto de reta) do carro; ``None`` sem dados."""

        car = self._cars.get(driver_id)
        if not car:
            return None
        value = car.get("v_max_kmh")
        return float(value) if value is not None else None

    def a_max_ms2(self, driver_id: str) -> float | None:
        """Aceleracao base (a_max) do carro; ``None`` sem dados."""

        car = self._cars.get(driver_id)
        if not car:
            return None
        value = car.get("a_max_ms2")
        return float(value) if value is not None else None

    def attributes(self, driver_id: str) -> Mapping[str, object] | None:
        """Atributos do piloto (arquetipo, ritmo, etc.); ``None`` se ausentes."""

        car = self._cars.get(driver_id)
        if not car:
            return None
        return car.get("attributes")

    def _lap_data(self, did: str, lap: int) -> Mapping[str, object] | None:
        car = self._cars.get(did)
        if not car:
            return None
        laps = car.get("laps") or {}
        # O retrato e por volta fechada; antes da volta 1 nao ha penalidade.
        key = str(max(1, lap))
        return laps.get(key) or laps.get(str(len(laps)))

    def _ceiling_kmh(self, did: str, distance_m: float) -> float | None:
        entry = self._ceiling.get(did)
        if entry is None:
            return None
        dists, speeds = entry
        lap_length = dists[-1] if dists else 0.0
        d = distance_m % lap_length if lap_length else 0.0
        i = bisect_right(dists, d)
        if i <= 0:
            return speeds[0]
        if i >= len(dists):
            return speeds[-1]
        a, b = i - 1, i
        span = dists[b] - dists[a]
        f = (d - dists[a]) / span if span > 0 else 0.0
        return speeds[a] + (speeds[b] - speeds[a]) * f

    def at(
        self,
        driver_id: str,
        *,
        distance_m: float,
        speed_kmh: float,
        lap: int,
        t_ms: float = 0.0,
        speed_scale: float | None = None,
        delta_shares: Mapping[str, float] | None = None,
        grip_factor: float | None = None,
    ) -> SpeedBreakdown | None:
        """Fatias da velocidade do carro no ponto e na volta dados.

        ``distance_m`` e ``speed_kmh`` vem da trajetoria exportada; ``lap`` e a
        volta em andamento. ``speed_scale``/``delta_shares``, quando vem da
        amostra (decomposicao por tick), tem precedencia sobre o registro por
        volta; corridas salvas antes disso os deixam nulos e caem no por volta.
        Devolve ``None`` quando a corrida nao traz a decomposicao desse carro.
        """

        car = self._cars.get(driver_id)
        if not car:
            return None
        v_max = float(car.get("v_max_kmh") or 0.0)
        if v_max <= 0.0:
            return None

        ceiling_kmh = self._ceiling_kmh(driver_id, distance_m)
        # Sem perfil de ponto, a curva nao e separavel: tudo que nao e efetivo
        # vira penalidade, e a fatia de curva fica zero.
        corner = 0.0
        ceiling_frac = 1.0
        if ceiling_kmh is not None:
            ceiling_frac = max(0.0, min(1.0, ceiling_kmh / v_max))
            corner = 1.0 - ceiling_frac

        # Decomposicao por tick (da amostra) quando disponivel; senao, o
        # registro por volta (corridas salvas antes da decomposicao por tick).
        if speed_scale is not None and delta_shares is not None:
            shares = dict(delta_shares)
        else:
            data = self._lap_data(driver_id, lap)
            speed_scale = float(data["speed_scale"]) if data else 1.0
            shares = dict(data["delta_shares"]) if data else {}

        if grip_factor is None:
            data = self._lap_data(driver_id, lap)
            if data and "grip_factor" in data and isinstance(data["grip_factor"], (int, float)):
                grip_factor = float(data["grip_factor"])

        # Em fracao de v_max: a curva tira ``corner``; cada parcela do motor ja
        # e uma fracao do que a curva deixou, e juntas somam ``1 - speed_scale``.
        # Nao renormalizar pela soma: ganhos (pneu novo) e perdas (combustivel)
        # podem se cancelar, e a divisao por quase zero explode a barra.
        penalties = {k: ceiling_frac * shares.get(k, 0.0) for k in PENALTY_FACTORS}

        # Clima por ponto: a chuva reduz o ``mu``, que derruba a velocidade de
        # CURVA (depende de ``mu``) e mexe pouco na de RETA (limitada por
        # potencia/arrasto, mas nao imune -- aquaplanagem e tracao na saida
        # ainda custam). O motor entrega so o efeito medio da volta; aqui a
        # fatia de clima e reponderada pela curvatura local.
        #
        # O peso mistura uma parcela UNIFORME (vale na reta tambem) com uma por
        # CURVATURA (``corner / corner_medio``, grande na curva, 0 na reta):
        #   peso = WEATHER_STRAIGHT_SHARE * 1 + (1 - WEATHER_STRAIGHT_SHARE) * curva
        # Ambos os termos tem media 1 na volta, entao qualquer mistura PRESERVA
        # a media (o clima total da volta nao muda). ``WEATHER_STRAIGHT_SHARE``
        # e o piso na reta: com 0.15, a reta sente ~15% do clima medio e a curva
        # leva o resto. A diferenca para a parcela uniforme vai para
        # ``transient``, entao as demais fatias NAO mudam e a soma segue ~1.0.
        weather_uniform = penalties.get("weather", 0.0)
        # O controle de prova fica fora do peso: limitar o ritmo nao muda a chuva.
        curve_term = corner / max(
            1e-6,
            1.0 - speed_scale - shares.get("race_control", 0.0),
            shares.get("weather", 0.0),
        )
        curve_weight = (
            WEATHER_STRAIGHT_SHARE + (1.0 - WEATHER_STRAIGHT_SHARE) * curve_term
        )
        weather_by_point = weather_uniform * curve_weight
        # A chuva nao tira mais do que a curva e as demais parcelas deixaram.
        left = ceiling_frac - sum(
            value for key, value in penalties.items() if key != "weather"
        )
        weather_by_point = min(weather_by_point, max(weather_uniform, left))
        penalties["weather"] = weather_by_point
        weather_shift = weather_by_point - weather_uniform

        # Velocidade de regime do ponto (teto reduzido pelas condicoes) versus a
        # velocidade real agora: o vao e o transitorio de aceleracao/frenagem,
        # o que falta (ou sobra) para o carro atingir o regime naquele ponto.
        # ``weather_shift`` corrige o regime pela redistribuicao do clima acima.
        target = ceiling_frac * speed_scale - weather_shift
        events = self._damage_events.get(driver_id, ())
        damage_index = bisect_right(events, t_ms, key=lambda e: e[0]) - 1
        damage = events[damage_index][1] if damage_index >= 0 else 0.0
        damage_loss = target * self._damage_speed_loss * damage
        penalties["damage"] = damage_loss
        target -= damage_loss
        effective = max(0.0, speed_kmh / v_max)
        transient = target - effective
        return SpeedBreakdown(
            driver_id=driver_id,
            v_max_kmh=v_max,
            speed_kmh=speed_kmh,
            effective=effective,
            transient=transient,
            corner=corner,
            penalties=penalties,
            ceiling_frac=ceiling_frac,
            grip_factor=grip_factor,
            a_max_ms2=self.a_max_ms2(driver_id),
        )
