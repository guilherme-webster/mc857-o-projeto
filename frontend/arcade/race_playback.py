"""Reproducao volta a volta de uma corrida ja simulada, sem depender do Arcade.

O motor detalhado devolve, em ``history``, um retrato da classificacao ao fim
de cada volta. Este modulo transforma esses retratos numa linha do tempo por
carro e responde, para qualquer instante do relogio da corrida, quantas voltas
cada carro ja percorreu, quem abandonou e qual e a classificacao ao vivo.

Fronteiras:

- o modulo apenas *le* o resultado; ele nao simula, nao sorteia e nao corrige
  nada do motor. A fonte de verdade continua sendo o JSON do backend;
- o relogio ``t_ms`` e o tempo de corrida em milissegundos, a mesma unidade de
  ``total_time_ms``. Converter tempo de tela em tempo de corrida (velocidade,
  pausa, retrocesso) e responsabilidade da ``TrackView``;
- o progresso e medido em **voltas** (fracionarias). Converter voltas em metros
  e em pontos da pista e responsabilidade de quem conhece a geometria.

No motor 2D, posições vêm da trajetória exportada, inclusive durante o serviço
parado na pit lane. Eventos de serviço atualizam o composto no instante da
troca. Os pontos HTTP antigos (quatro campos) continuam legíveis.

Hipoteses da reprodução por volta, quando não há trajetória 2D:

- todos os carros partem da linha no instante zero; a penalidade de largada por
  posicao ja esta embutida no tempo da primeira volta;
- dentro de uma volta a velocidade e constante, isto e, a posicao e
  interpolada linearmente entre dois fins de volta. Uma parada nos boxes ou um
  SC aparecem como uma volta inteira mais lenta, nao como um ponto da pista;
- o carro que abandona completa a volta registrada e some da pista no fim
  dela, porque o motor decide o abandono depois de contabilizar a volta;
- o pneu mostrado e o do ultimo retrato do proprio carro: o motor troca o jogo
  ao fim da volta da parada, entao o composto novo aparece quando o carro
  fecha essa volta. Durante a volta da parada a tabela mostra ``in_pit``;
- o combustivel, quando a corrida traz o modelo de massa, cai em linha reta
  entre dois fins de volta, como a posicao. A economia (lift-and-coast) e
  decidida pelo motor para a volta inteira e aparece na volta inteira;
- numa volta de reabastecimento o medidor desce ate a massa de chegada aos
  boxes (``fuel.refuel_stops[].fuel_before_kg``) e sobe de uma vez no fim da
  volta, quando o motor aplica o reabastecimento. A volta inteira e marcada
  como ``in_pit``, como uma parada de pneus.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from math import floor

from frontend.arcade.speed_breakdown import SpeedBreakdown, SpeedBreakdownReader

RETIRED = "RETIRED"


@dataclass(frozen=True, slots=True)
class SpatialPosition:
    """Amostra interpolada do motor; pit_distance_m é nulo na pista principal."""

    distance_m: float
    lateral_m: float
    speed_kmh: float
    pit_distance_m: float | None
    fuel_kg: float | None = None
    tyre_wear_laps: float | None = None
    #: Decomposicao da velocidade no instante (campos 7/8 da trajetoria):
    #: ``speed_scale`` e a reparticao das fatias. ``None`` em corridas salvas
    #: antes da decomposicao por tick; o leitor cai no registro por volta.
    speed_scale: float | None = None
    delta_shares: Mapping[str, float] | None = None
    grip_factor: float | None = None


@dataclass(frozen=True, slots=True)
class TyreState:
    """Pneu e paradas de um carro num retrato; ``None`` quando desconhecido.

    O estado inicial vem de ``starting_grid``. Corridas salvas antes desse
    campo nao informam o pneu da largada, e ele fica ``None`` em vez de ser
    adivinhado a partir do primeiro retrato.
    """

    compound: str | None
    age_laps: int | None
    stops: int


@dataclass(frozen=True, slots=True)
class FuelState:
    """Combustivel de um carro num retrato.

    ``kg`` e a massa a bordo; ``saving_laps`` conta as voltas ja fechadas em
    lift-and-coast (``fuel_saving_laps`` do motor). O estado da largada vem de
    ``starting_grid[].fuel_kg`` e comeca com zero voltas de economia.
    """

    kg: float
    saving_laps: int
    #: Paradas de reabastecimento ja feitas (``refuels_made`` do motor).
    refuels: int = 0
    #: Massa ao chegar aos boxes, antes de reabastecer, quando esta volta
    #: termina num reabastecimento; ``None`` nas demais.
    before_refuel_kg: float | None = None


@dataclass(frozen=True, slots=True)
class CarTimeline:
    """Instantes em que um carro terminou cada volta.

    ``lap_end_times_ms[k - 1]`` e o tempo de corrida ao fim da volta ``k``.
    A sequencia e nao decrescente. Ela pode ter degraus de duracao zero: a
    compressao do SC reescreve o tempo acumulado como ``tempo_do_lider +
    k * intervalo_minimo`` e, para um carro que estava mais de uma volta atras,
    isso coloca o fim da volta antes do fim da volta anterior. O motor nao tem
    distancia fisica e chama isso de desdobramento implicito; aqui o fim da
    volta e elevado ao instante anterior, de modo que o carro avanca a volta
    instantaneamente em vez de andar para tras.
    """

    driver_id: str
    name: str
    lap_end_times_ms: tuple[float, ...]
    retired: bool
    # Equipe do piloto; vazia em corridas salvas antes de a equipe ser exposta.
    team_name: str = ""
    # ``tyre_states[k]`` e o estado depois da volta ``k``; ``[0]`` e a largada.
    tyre_states: tuple[TyreState, ...] = ()
    retirement_cause: str | None = None
    grid_position: int | None = None
    # ``fuel_states[k]`` e o combustivel depois da volta ``k``; ``[0]`` e a
    # largada. Vazio quando a corrida nao traz o modelo de massa.
    fuel_states: tuple[FuelState, ...] = ()
    trajectory: tuple[Sequence, ...] = ()
    lap_length_m: float | None = None
    pit_events: tuple[Mapping, ...] = ()
    #: Modo AO VIVO: o carro so tem trajetoria, sem tempos de volta nem history.
    #: Progresso, pneu e intervalo saem da trajetoria. ``False`` no resultado
    #: completo, onde ``lap_end_times_ms`` vazio significa abandono na volta 0
    #: (e NAO modo ao vivo) -- distingui-los evita tratar esse abandono como um
    #: carro ao vivo, o que lhe daria intervalo e tiraria o teto de ``laps_at``.
    live: bool = False

    def spatial_at(self, t_ms: float) -> SpatialPosition | None:
        """Leia os pontos HTTP 2D de 4, 5 ou 7 campos, sem reconstruir a física.

        O quinto campo opcional é o progresso nos boxes. Transições entre
        caminhos são discretas; dentro de um caminho a interpolação é linear.
        Os campos 6/7 trazem combustível e desgaste produzidos pelo motor; os
        campos 8/9 (opcionais) trazem a decomposicao da velocidade no instante
        (``speed_scale`` e ``delta_shares`` interpolados juntos).
        """

        series = self.trajectory
        if not series:
            return None
        index = bisect_right(series, t_ms, key=lambda p: p[0])
        a = series[max(0, index - 1)]
        b = series[min(index, len(series) - 1)]
        span = b[0] - a[0]
        f = max(0.0, min(1.0, (t_ms - a[0]) / span)) if span else 0.0
        pa = a[4] if len(a) > 4 else None
        pb = b[4] if len(b) > 4 else None
        pit = pa + (pb - pa) * f if pa is not None and pb is not None else pa

        # Distancia por Hermite cubica: respeita a velocidade (campo 3, km/h ->
        # m/s) como derivada nos dois extremos. A interpolacao linear da
        # distancia assume velocidade constante no segmento; na reta, onde a
        # velocidade cresce, isso faz a velocidade visual saltar entre segmentos
        # de duracoes diferentes (efeito sanfona). A Hermite reconstroi a curva
        # com a aceleracao e remove o solavanco. Fora dos boxes (campo pit nulo).
        def _distance() -> float:
            if span <= 0 or pa is not None or pb is not None:
                return a[1] + (b[1] - a[1]) * f
            h_s = span / 1000.0
            va = max(0.0, a[3] / 3.6)
            vb = max(0.0, b[3] / 3.6)
            # A exclusao pode limitar o deslocamento sem que as velocidades
            # nas pontas descrevam a velocidade media desse intervalo. Uma
            # cubica com tangentes grandes demais pode voltar ou ultrapassar o
            # proximo ponto. Limitar sua soma a 3 vezes a secante garante uma
            # curva monotona, inclusive para distancia constante (arredondada).
            mean_speed = max(0.0, (b[1] - a[1]) / h_s)
            if va + vb > 3.0 * mean_speed:
                scale = 3.0 * mean_speed / (va + vb)
                va *= scale
                vb *= scale
            h00 = 2 * f**3 - 3 * f**2 + 1
            h10 = f**3 - 2 * f**2 + f
            h01 = -2 * f**3 + 3 * f**2
            h11 = f**3 - f**2
            return h00 * a[1] + h10 * h_s * va + h01 * b[1] + h11 * h_s * vb

        def resource(index: int) -> float | None:
            if (
                len(a) <= index
                or len(b) <= index
                or a[index] is None
                or b[index] is None
            ):
                return None
            # Uma queda descontínua do desgaste marca um jogo novo; o valor
            # não deve diminuir gradualmente antes de o serviço terminar.
            if index == 6 and b[index] < a[index]:
                return a[index]
            return a[index] + (b[index] - a[index]) * f

        # As fatias (campo 8) somam ``1 - speed_scale`` (campo 7): interpolar so
        # a escala quebra essa soma quando o ritmo muda de repente (entrada na
        # zona amarela) e o painel divide por quase zero.
        shares = a[8] if len(a) > 8 else None
        later = b[8] if len(b) > 8 else None
        if shares is not None and later is not None:
            shares = {
                key: value + (later.get(key, value) - value) * f
                for key, value in shares.items()
            }
        return SpatialPosition(
            _distance(),
            *(a[i] + (b[i] - a[i]) * f for i in (2, 3)),
            pit,
            resource(5),
            resource(6),
            resource(7),
            shares,
            resource(9),
        )

    @property
    def laps_completed(self) -> int:
        return len(self.lap_end_times_ms)

    @property
    def finish_time_ms(self) -> float:
        """Instante em que o carro termina a corrida ou abandona."""

        # Abandono: o fim e o instante real da parada, que a trajetoria registra
        # no seu ultimo ponto (pode ser no meio de uma volta, depois do ultimo
        # cruzamento). Tem prioridade sobre os tempos de volta.
        if self.retired and self.trajectory:
            return self.trajectory[-1][0]
        if self.lap_end_times_ms:
            return self.lap_end_times_ms[-1]
        # Sem tempos de volta (modo ao vivo): o fim e o ultimo instante conhecido
        # da trajetoria.
        if self.trajectory:
            return self.trajectory[-1][0]
        return 0.0

    def laps_at(self, t_ms: float) -> float:
        """Progresso no instante; no 2D inclui a fração anterior ao abandono."""

        times = self.lap_end_times_ms
        # O history arredonda instantes para 0,1 ms; a trajetória arredonda
        # distâncias separadamente. Na chegada vale o fim oficial da volta,
        # sem deixar o carro em 3,99999 voltas por erro de arredondamento.
        if (
            times
            and not (self.retired and self.trajectory and self.lap_length_m)
            and t_ms >= times[-1]
        ):
            return float(len(times))
        spatial = self.spatial_at(t_ms)
        if spatial is not None and self.lap_length_m:
            progress = spatial.distance_m / self.lap_length_m
            # Resultado completo: o progresso nao passa das voltas registradas
            # (mais a fracao do abandono), evitando extrapolar alem da chegada
            # por arredondamento. Isso vale inclusive para quem abandona na
            # volta 0 (``times`` vazio, mas ``live`` False): ali o teto e a
            # propria volta do abandono. So no modo AO VIVO o teto fica solto,
            # porque nao ha tempos de volta e o progresso vem da distancia.
            if not self.live:
                progress = min(float(len(times) + int(self.retired)), progress)
            return max(0.0, progress)
        if not times or t_ms <= 0.0:
            return 0.0
        # bisect_right escolhe o ultimo de varios fins de volta iguais, o que
        # aplica o degrau do desdobramento no proprio instante do empate.
        lap_index = bisect_right(times, t_ms)
        start = times[lap_index - 1] if lap_index else 0.0
        end = times[lap_index]
        return lap_index + (t_ms - start) / (end - start)

    def time_at_laps(self, laps: float) -> float | None:
        """Instante em que o carro atinge ``laps`` voltas; ``None`` se nunca."""

        times = self.lap_end_times_ms
        if laps <= 0.0:
            return 0.0
        # No modo AO VIVO nao ha tempos de volta: o instante de atingir ``laps``
        # voltas e lido direto da trajetoria (distancia -> tempo). Isso precisa
        # vir ANTES das guardas que dependem de ``times`` (sem elas, ``len==0``
        # faria qualquer progresso virar ``None`` e zerar os intervalos). So o
        # modo ao vivo entra aqui: um abandono na volta 0 no resultado completo
        # (``times`` vazio, ``live`` False) continua sem intervalo, como antes.
        if self.live and self.trajectory and self.lap_length_m:
            distance = laps * self.lap_length_m
            index = bisect_left(self.trajectory, distance, key=lambda p: p[1])
            if index == 0:
                return self.trajectory[0][0]
            if index == len(self.trajectory):
                # Na chegada, a distancia final da trajetoria pode ficar uma
                # fracao de metro abaixo de ``voltas * volta`` (arredondamento):
                # vale o ultimo ponto, senao todos os intervalos virariam "-".
                last = self.trajectory[-1]
                if distance - last[1] <= _ARRIVAL_TOLERANCE_M:
                    return last[0]
                return None
            a, b = self.trajectory[index - 1], self.trajectory[index]
            f = (distance - a[1]) / (b[1] - a[1]) if b[1] > a[1] else 0.0
            return a[0] + f * (b[0] - a[0])
        # Quem abandona anda parte de uma volta alem da ultima completada. Esse
        # trecho esta na trajetoria (lida abaixo); sem isto o carro ficava sem
        # intervalo na volta do abandono, antecipando que ia sair.
        partial_lap = self.retired and self.trajectory and self.lap_length_m
        if laps > len(times) and not partial_lap:
            return None
        if laps == len(times):
            return times[-1]
        if self.trajectory and self.lap_length_m:
            distance = laps * self.lap_length_m
            index = bisect_left(self.trajectory, distance, key=lambda p: p[1])
            if index == 0:
                return self.trajectory[0][0]
            if index == len(self.trajectory):
                return None
            a, b = self.trajectory[index - 1], self.trajectory[index]
            f = (distance - a[1]) / (b[1] - a[1]) if b[1] > a[1] else 0.0
            return a[0] + f * (b[0] - a[0])
        lap_index = int(laps)
        if lap_index == laps:
            return times[lap_index - 1]
        start = times[lap_index - 1] if lap_index else 0.0
        end = times[lap_index]
        return start + (laps - lap_index) * (end - start)

    def is_retired_at(self, t_ms: float) -> bool:
        return self.retired and t_ms >= self.finish_time_ms

    def tyre_at(self, t_ms: float) -> TyreState | None:
        """Pneu em uso no instante: o do ultimo retrato do proprio carro."""

        if not self.tyre_states:
            return None
        if self.live:
            # Modo AO VIVO: so ha o pneu de largada e as paradas; a idade do
            # jogo e contada pelas voltas completas desde a ultima troca (ou
            # desde a largada), lidas da trajetoria. Sem isso a coluna VOL
            # ficaria parada em 0 ate o resultado completo.
            laps_done = floor(self.laps_at(t_ms))
            services = [
                event
                for event in self.pit_events
                if event["type"] == "service_completed" and event["time_ms"] <= t_ms
            ]
            if services:
                event = services[-1]
                age = laps_done - floor(self.laps_at(event["time_ms"]))
                return TyreState(event["compound"], max(0, age), event["stops_made"])
            start = self.tyre_states[0]
            return replace(start, age_laps=(start.age_laps or 0) + laps_done)
        completed = min(floor(self.laps_at(t_ms)), len(self.tyre_states) - 1)
        boundary = self.lap_end_times_ms[completed - 1] if completed else 0.0
        changes = [
            event
            for event in self.pit_events
            if event["type"] == "service_completed"
            and boundary < event["time_ms"] <= t_ms
        ]
        if changes:
            event = changes[-1]
            return TyreState(event["compound"], 0, event["stops_made"])
        return self.tyre_states[completed]

    def in_pit_lap_at(self, t_ms: float) -> bool:
        """Se o carro está nos boxes, ou na volta de parada no formato legado.

        Trajetórias novas informam o caminho efetivo. No motor por volta, a
        perda está diluída na volta inteira, então a volta inteira é marcada.
        """

        if self.trajectory and len(self.trajectory[0]) > 4:
            return self.spatial_at(t_ms).pit_distance_m is not None
        laps = self.laps_at(t_ms)
        completed = floor(laps)
        if completed >= self.laps_completed or completed + 1 >= len(self.tyre_states):
            return False
        before = self.tyre_states[completed]
        after = self.tyre_states[completed + 1]
        if after.stops > before.stops:
            return True
        fuel = self.fuel_states
        return (
            completed + 1 < len(fuel)
            and fuel[completed + 1].refuels > fuel[completed].refuels
        )

    def fuel_at(self, t_ms: float) -> float | None:
        """Combustivel a bordo (kg) no instante ``t_ms``; ``None`` sem dados.

        Com recursos na trajetória 2D, lê e interpola as amostras do motor,
        inclusive marcha lenta nos boxes. Nos resultados antigos, segue a
        aproximação por volta abaixo.
        Interpola linearmente na fracao da volta entre dois fins de volta,
        como ``laps_at`` faz com a posicao. Nao e uma aproximacao a mais: o
        motor queima uma massa unica por volta, e a exibicao ja supoe
        velocidade constante dentro da volta, entao a massa cai em linha reta
        com a distancia que o carro desenhado percorreu. Depois da chegada ou
        do abandono, vale o ultimo retrato.
        """

        states = self.fuel_states
        spatial = self.spatial_at(t_ms)
        if spatial is not None and spatial.fuel_kg is not None:
            return spatial.fuel_kg
        if not states:
            return None
        laps = self.laps_at(t_ms)
        completed = floor(laps)
        if completed >= len(states) - 1:
            return states[-1].kg
        start = states[completed].kg
        following = states[completed + 1]
        end = (
            following.kg
            if following.before_refuel_kg is None
            else following.before_refuel_kg
        )
        return start + (laps - completed) * (end - start)

    def lift_and_coast_at(self, t_ms: float) -> bool:
        """Se a volta em andamento e feita economizando combustivel.

        O motor decide a economia no inicio da volta e soma uma volta a
        ``fuel_saving_laps`` ao fecha-la; como em ``in_pit_lap_at``, a volta
        inteira e marcada.
        """

        states = self.fuel_states
        completed = floor(self.laps_at(t_ms))
        if completed >= self.laps_completed or completed + 1 >= len(states):
            return False
        return states[completed + 1].saving_laps > states[completed].saving_laps


@dataclass(frozen=True, slots=True)
class StandingRow:
    """Linha da classificacao ao vivo.

    ``gap_ms`` e o intervalo para o lider, medido como na transmissao: quanto
    tempo depois do lider o carro passa pelo ponto onde o lider esta agora.
    E ``None`` para o lider, para carros fora da prova e quando o carro nao
    chegara aquele ponto antes de abandonar.
    """

    position: int
    driver_id: str
    name: str
    lap: int
    retired: bool
    gap_ms: float | None
    tyre: TyreState | None = None
    in_pit: bool = False
    retirement_cause: str | None = None
    # Equipe do piloto; vazia em corridas salvas antes de a equipe ser exposta.
    team_name: str = ""
    # Largada menos posicao atual: positivo quando ganhou posicoes.
    positions_gained: int | None = None
    # Combustivel a bordo e volta de lift-and-coast; ``None`` e ``False`` em
    # corridas sem o modelo de massa.
    fuel_kg: float | None = None
    lift_and_coast: bool = False


class RacePlayback:
    """Linha do tempo de uma corrida construida a partir de ``history``.

    Tambem suporta um modo AO VIVO (playback incremental, Opcao A): construido
    sem ``history`` (``live=True``) a partir so da trajetoria ja calculada, ele
    toca o que chegou; ``extend_live`` anexa novas fatias conforme o backend as
    produz e ``live_edge_ms`` marca a borda do que foi calculado (a view para o
    relogio ali). Quando a corrida termina, ``build_full_cars`` monta as linhas
    do tempo completas (``history``) reusando a trajetoria viva, e
    ``apply_full_cars`` as troca NO MESMO objeto, para a view (que guarda a
    referencia) ganhar classificacao, pneu e combustivel sem ser recriada.
    """

    def __init__(self, race: Mapping[str, object], *, live: bool = False) -> None:
        total_laps = race.get("total_laps")
        if isinstance(total_laps, bool) or not isinstance(total_laps, int):
            raise ValueError("corrida sem total_laps inteiro")
        if total_laps < 1:
            raise ValueError("total_laps deve ser positivo")
        self.total_laps = total_laps
        self._live = live
        self._load(race, live=live)

    def _load(self, race: Mapping[str, object], *, live: bool) -> None:
        """Monte (ou remonte) as linhas do tempo a partir do dict ``race``.

        Com ``live``, nao exige ``history``: cada carro nasce so com a
        trajetoria ja calculada (sem tempos de volta, pneu ou combustivel por
        volta), e os paineis que dependem do ``history`` ficam vazios ate o
        resultado completo chegar por ``build_full_cars``/``apply_full_cars``.
        """

        trajectories = race.get("trajectories_2d") or {}
        space = race.get("track_space_2d") or {}
        pit_events = race.get("pit_stop_events") or []
        history = race.get("history")
        if live and (not isinstance(history, Sequence) or not history):
            # Sem history: um CarTimeline por carro presente na trajetoria. Os
            # tempos de volta (gap) e a evolucao do pneu vem vazios, mas o grid
            # de largada (``starting_grid`` no meta) da piloto, equipe, posicao,
            # composto e combustivel iniciais -- o bastante para a classificacao
            # ao vivo mostrar nome, posicao ganha/perdida, pneu e combustivel.
            # Progresso e velocidade vem da trajetoria (``laps_at``/``spatial_at``).
            grid = _starting_grid(race.get("starting_grid"))
            info = _live_driver_info(race.get("starting_grid"))
            base = tuple(
                CarTimeline(
                    driver_id,
                    info.get(driver_id, (driver_id, ""))[0],
                    (),
                    False,
                    team_name=info.get(driver_id, (driver_id, ""))[1],
                    tyre_states=(
                        (TyreState(grid[driver_id][1], 0, 0),)
                        if driver_id in grid
                        else ()
                    ),
                    grid_position=grid[driver_id][0] if driver_id in grid else None,
                    live=True,
                )
                for driver_id in trajectories
                if driver_id not in self._RESERVED_KEYS
            )
        else:
            if not isinstance(history, Sequence) or not history:
                raise ValueError(
                    "corrida sem history volta a volta; rode-a de novo no motor atual"
                )
            base = _build_timelines(
                history,
                self.total_laps,
                _starting_grid(race.get("starting_grid")),
                _refuel_levels(race.get("fuel")),
                zero_lap_retirement_ids=frozenset(trajectories.keys()),
            )
        self._cars = tuple(
            replace(
                car,
                trajectory=tuple(trajectories.get(car.driver_id, ())),
                lap_length_m=space.get("lap_length_m"),
                pit_events=tuple(
                    e for e in pit_events if e["driver_id"] == car.driver_id
                ),
            )
            for car in base
        )
        self._by_id = {car.driver_id: car for car in self._cars}
        self.duration_ms = max(
            (car.finish_time_ms for car in self._cars), default=0.0
        )
        # Teto regulamentar do bloco ``fuel`` (kg), escala natural do medidor.
        self.max_fuel_kg = _max_fuel_kg(race.get("fuel"))
        # Decomposicao da velocidade (pneu/combustivel/clima/curva) por carro.
        self._speed_breakdown = SpeedBreakdownReader(race)

    @property
    def is_live(self) -> bool:
        """Se ainda esta no modo ao vivo (sem o resultado completo)."""

        return self._live

    @property
    def live_edge_ms(self) -> float:
        """Instante ate onde a trajetoria ja foi calculada (borda do playback).

        E o MAIOR ultimo-instante entre os carros: todos recebem pontos na mesma
        janela de tempo do backend, entao a borda do calculo e o instante mais
        avancado conhecido. Um carro que abandonou ou terminou cedo fica com o
        ultimo-t menor e nao deve travar a borda (``spatial_at`` ja o congela no
        seu ultimo ponto); por isso ``max``, nao ``min``. Sem trajetoria, 0.
        """

        last_points = [car.trajectory[-1][0] for car in self._cars if car.trajectory]
        return max(last_points) if last_points else 0.0

    #: Chaves reservadas do chunk ao vivo (nao sao ``driver_id``): paradas de
    #: box acumuladas e estado da pista por tick, enviados junto da trajetoria
    #: para a classificacao e o painel de clima ao vivo. ``extend_live`` usa a de
    #: paradas e ignora a de clima (tratada pela view, dona do dict ``race``).
    _PIT_EVENTS_KEY = "__pit_events__"
    _TRACK_CONDITIONS_KEY = "__track_conditions__"
    _RACE_CONTROL_KEY = "__race_control__"
    _RESERVED_KEYS = frozenset(
        {_PIT_EVENTS_KEY, _TRACK_CONDITIONS_KEY, _RACE_CONTROL_KEY}
    )

    def extend_live(self, chunk: Mapping[str, Sequence]) -> None:
        """Anexe uma fatia de trajetoria (``{driver_id: [pontos]}``) ao vivo.

        Reconstroi os ``CarTimeline`` afetados (a trajetoria e uma tupla imutavel
        num dataclass congelado) e recalcula a borda. Carros novos no chunk, que
        ainda nao existiam, sao criados; isso mantem o modo ao vivo tolerante a
        um primeiro chunk que nao traga todos os pilotos. A chave reservada
        ``__pit_events__`` traz as paradas acumuladas, aplicadas a cada carro
        para o composto e as paradas aparecerem na classificacao ao vivo.
        """

        if not chunk:
            return
        pit_events = chunk.get(self._PIT_EVENTS_KEY) or []
        pit_by_driver: dict[str, tuple] = {}
        for event in pit_events:
            did = event.get("driver_id")
            if did is not None:
                pit_by_driver.setdefault(str(did), ())
                pit_by_driver[str(did)] = (*pit_by_driver[str(did)], event)
        by_id = dict(self._by_id)
        for driver_id, points in chunk.items():
            if driver_id in self._RESERVED_KEYS or not points:
                continue
            car = by_id.get(driver_id)
            if car is None:
                car = CarTimeline(driver_id, driver_id, (), False, live=True)
            by_id[driver_id] = replace(car, trajectory=car.trajectory + tuple(points))
        # Paradas acumuladas (lista completa a cada chunk): substitui a de cada
        # carro afetado, sem depender de ter chegado ponto de trajetoria dele.
        for driver_id, events in pit_by_driver.items():
            car = by_id.get(driver_id)
            if car is not None:
                by_id[driver_id] = replace(car, pit_events=events)
        # Abandonos acumulados (``retirements_2d`` no controle de prova): marca o
        # carro como retirado JA no modo ao vivo, com a causa. Sem isto, o carro
        # ficava "em prova" (desenhado e na classificacao) ate o resultado
        # completo chegar. ``is_retired_at`` usa ``finish_time_ms`` (o ultimo
        # ponto da trajetoria, que o motor fecha no instante do abandono), entao
        # o carro sai da prova no momento real, nao so ao cruzar a linha.
        race_control = chunk.get(self._RACE_CONTROL_KEY) or {}
        for item in race_control.get("retirements_2d", ()):
            driver_id = str(item["driver_id"])
            car = by_id.get(driver_id)
            if car is not None and not car.retired:
                by_id[driver_id] = replace(
                    car, retired=True, retirement_cause=item.get("cause")
                )
        self._cars = tuple(by_id.values())
        self._by_id = by_id
        self.duration_ms = max(
            (car.finish_time_ms for car in self._cars), default=0.0
        )

    def build_full_cars(
        self,
        race: Mapping[str, object],
    ) -> tuple[CarTimeline, ...]:
        """Monte as linhas do tempo COMPLETAS (history) reusando a trajetoria viva.

        O custo esta no ``_build_timelines`` do ``history``, nao em reprocessar
        a trajetoria -- esta ja foi acumulada ao vivo em ``self._by_id`` e e
        reaproveitada por ``driver_id``, evitando reler o ``trajectories_2d``
        inteiro. Nao muta o playback; devolve a tupla pronta para
        ``apply_full_cars``.
        """

        space = race.get("track_space_2d") or {}
        pit_events = race.get("pit_stop_events") or []
        base = _build_timelines(
            race.get("history") or (),
            self.total_laps,
            _starting_grid(race.get("starting_grid")),
            _refuel_levels(race.get("fuel")),
            zero_lap_retirement_ids=frozenset(
                car.driver_id for car in self._cars if car.trajectory
            ),
        )
        lap_length_m = space.get("lap_length_m")
        return tuple(
            replace(
                car,
                trajectory=self._by_id[car.driver_id].trajectory
                if car.driver_id in self._by_id
                else (),
                lap_length_m=lap_length_m,
                pit_events=tuple(
                    e for e in pit_events if e["driver_id"] == car.driver_id
                ),
            )
            for car in base
        )

    def apply_full_cars(
        self, cars: tuple[CarTimeline, ...], race: Mapping[str, object]
    ) -> None:
        """Troque os CarTimelines ao vivo pelos completos; encerra o modo ao vivo.

        Passo leve (so troca referencias e recalcula invariantes baratos), para
        a thread do Arcade nao travar na transicao. ``cars`` vem de
        ``build_full_cars`` (rodado antes, possivelmente em outra thread).
        """

        previous_duration = self.duration_ms
        self._cars = cars
        self._by_id = {car.driver_id: car for car in cars}
        # A duracao nao pode RECUAR na troca (senao o relogio, limitado por ela,
        # daria um salto para tras): mantem o maior entre a duracao ao vivo e a
        # do resultado completo. Com a mesma trajetoria, elas coincidem; o
        # ``max`` so protege contra diferenca de arredondamento.
        self.duration_ms = max(
            previous_duration,
            max((car.finish_time_ms for car in self._cars), default=0.0),
        )
        self.max_fuel_kg = _max_fuel_kg(race.get("fuel"))
        self._speed_breakdown = SpeedBreakdownReader(race)
        self._live = False

    @property
    def cars(self) -> tuple[CarTimeline, ...]:
        return self._cars

    @property
    def has_fuel(self) -> bool:
        """Se algum carro tem combustivel; falso em corridas sem o modelo."""

        return any(car.fuel_states for car in self._cars)

    def car(self, driver_id: str) -> CarTimeline:
        return self._by_id[driver_id]

    @property
    def has_speed_breakdown(self) -> bool:
        """Se a corrida traz a decomposicao de velocidade; falso nas antigas."""

        return self._speed_breakdown.available

    def speed_breakdown_at(
        self, driver_id: str, t_ms: float
    ) -> SpeedBreakdown | None:
        """Fatias da velocidade do carro no instante ``t_ms``.

        Le a posicao e a velocidade da trajetoria e a volta em andamento, e
        delega ao leitor da decomposicao. ``None`` quando o carro abandonou,
        nao tem trajetoria ou a corrida nao traz a decomposicao.
        """

        car = self._by_id.get(driver_id)
        if car is None or car.is_retired_at(t_ms):
            return None
        spatial = car.spatial_at(t_ms)
        if spatial is None:
            return None
        lap = _lap_in_progress(car.laps_at(t_ms), self.total_laps)
        return self._speed_breakdown.at(
            driver_id,
            distance_m=spatial.distance_m,
            speed_kmh=spatial.speed_kmh,
            lap=lap,
            t_ms=t_ms,
            speed_scale=spatial.speed_scale,
            delta_shares=spatial.delta_shares,
            grip_factor=spatial.grip_factor,
        )

    def driver_v_max_kmh(self, driver_id: str) -> float | None:
        """Velocidade base (teto de reta) do piloto; ``None`` sem dados."""

        return self._speed_breakdown.v_max_kmh(driver_id)

    def driver_a_max_ms2(self, driver_id: str) -> float | None:
        """Aceleração base (a_max) do piloto/carro; ``None`` sem dados."""

        return self._speed_breakdown.a_max_ms2(driver_id)

    def driver_attributes(self, driver_id: str) -> Mapping[str, object] | None:
        """Atributos do piloto para o painel; ``None`` se a corrida nao os traz."""

        return self._speed_breakdown.attributes(driver_id)

    def on_track(self, t_ms: float) -> list[tuple[str, float]]:
        """``(driver_id, voltas)`` dos carros que ainda estao na pista."""

        return [
            (car.driver_id, car.laps_at(t_ms))
            for car in self._cars
            if not car.is_retired_at(t_ms)
        ]

    def leader_laps(self, t_ms: float) -> float:
        """Voltas percorridas pelo lider entre os carros ainda na pista."""

        return max(
            (laps for _, laps in self.on_track(t_ms)),
            default=max(car.laps_completed for car in self._cars),
        )

    def lap_start_ms(self, lap: int) -> float:
        """Instante em que a corrida entra na volta ``lap`` (1 = largada).

        E o primeiro carro a fechar a volta anterior. A simulacao sempre parte
        da largada; a volta inicial escolhida pelo usuario so define de onde a
        reproducao comeca, sem alterar o estado da corrida.
        """

        if isinstance(lap, bool) or not isinstance(lap, int):
            raise ValueError("lap deve ser um inteiro")
        if not 1 <= lap <= self.total_laps:
            raise ValueError(f"volta {lap} fora de 1..{self.total_laps}")
        if lap == 1:
            return 0.0
        finished = [
            time
            for time in (car.time_at_laps(lap - 1) for car in self._cars)
            if time is not None
        ]
        return min(finished) if finished else 0.0

    def current_lap(self, t_ms: float) -> int:
        """Volta em andamento do lider, entre 1 e ``total_laps``."""

        return _lap_in_progress(self.leader_laps(t_ms), self.total_laps)

    def standings(self, t_ms: float) -> list[StandingRow]:
        """Classificacao ao vivo no instante ``t_ms``.

        Carros em pista vem primeiro, por voltas percorridas; quem abandonou
        vem depois, por voltas completadas e instante do abandono. E a regra
        de ``_detailed_classification`` do motor aplicada ao progresso
        interpolado, para que a tabela concorde com os carros desenhados. No
        fim da corrida ela coincide com a classificacao final.
        """

        running = []
        retired = []
        for car in self._cars:
            if car.is_retired_at(t_ms):
                retired.append(car)
            else:
                running.append((car, car.laps_at(t_ms)))

        # Empate exato so ocorre com zero voltas (largada) ou com todos ja na
        # chegada. Na largada (ninguem completou volta) a ordem e o grid, para a
        # tabela refletir a posicao de partida e nao a chegada projetada da
        # volta 1; passado o inicio, desempata quem fecha antes a volta atual.
        def _rank(item):
            car, laps = item
            if laps <= 0.0 and car.grid_position is not None:
                return (-laps, float(car.grid_position), car.driver_id)
            return (-laps, _next_lap_end(car, laps), car.driver_id)

        running.sort(key=_rank)
        retired.sort(
            key=lambda car: (-car.laps_completed, car.finish_time_ms, car.driver_id)
        )

        rows: list[StandingRow] = []
        leader_time: float | None = None
        # O intervalo e medido no ponto do lider, limitado a linha de chegada:
        # ao vivo, a trajetoria pode passar um pouco da distancia total, e um
        # alvo alem da chegada deixaria sem tempo quem parou exatamente nela.
        leader_laps = min(running[0][1], float(self.total_laps)) if running else 0.0
        if running:
            leader_time = running[0][0].time_at_laps(leader_laps)
        for car, laps in running:
            gap_ms: float | None = None
            if rows:
                reach_time = car.time_at_laps(leader_laps)
                if reach_time is not None and leader_time is not None:
                    gap_ms = reach_time - leader_time
                elif car.retired:
                    # Vai abandonar antes de chegar ao ponto do lider: mede no
                    # ponto onde o carro esta agora (ha quanto tempo o lider
                    # passou ali), sem antecipar o abandono com um "-".
                    passed = running[0][0].time_at_laps(laps)
                    if passed is not None:
                        gap_ms = t_ms - passed
            position = len(rows) + 1
            rows.append(
                StandingRow(
                    position=position,
                    driver_id=car.driver_id,
                    name=car.name,
                    lap=_lap_in_progress(laps, self.total_laps),
                    retired=False,
                    gap_ms=gap_ms,
                    team_name=car.team_name,
                    tyre=car.tyre_at(t_ms),
                    in_pit=car.in_pit_lap_at(t_ms),
                    positions_gained=(
                        car.grid_position - position
                        if car.grid_position is not None
                        else None
                    ),
                    fuel_kg=car.fuel_at(t_ms),
                    lift_and_coast=car.lift_and_coast_at(t_ms),
                )
            )
        for car in retired:
            rows.append(
                StandingRow(
                    position=len(rows) + 1,
                    driver_id=car.driver_id,
                    name=car.name,
                    lap=car.laps_completed,
                    retired=True,
                    gap_ms=None,
                    team_name=car.team_name,
                    tyre=car.tyre_at(t_ms),
                    retirement_cause=car.retirement_cause,
                    fuel_kg=car.fuel_at(t_ms),
                )
            )
        return rows


#: Folga (m) para considerar que a trajetoria ao vivo atingiu a distancia
#: pedida em ``time_at_laps``: cobre o arredondamento da distancia final na
#: chegada, muito menor que um carro, sem aceitar quem ainda esta na pista.
_ARRIVAL_TOLERANCE_M = 1.0


def _starting_grid(value: object) -> dict[str, tuple[int, str, float | None]]:
    """``driver_id -> (posicao, composto, combustivel)`` de ``starting_grid``.

    O combustivel e ``None`` quando a largada nao traz ``fuel_kg``: corridas
    salvas antes do modelo de massa ou um backend sem ``fuel-v1.json``.
    """

    if value is None:
        return {}
    if not isinstance(value, Sequence):
        raise ValueError("starting_grid deveria ser uma lista")
    grid: dict[str, tuple[int, str, float | None]] = {}
    for entry in value:
        try:
            fuel = entry.get("fuel_kg")
            grid[str(entry["driver_id"])] = (
                int(entry["position"]),
                str(entry["compound"]),
                float(fuel) if fuel is not None else None,
            )
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise ValueError(f"starting_grid malformado: {error!r}") from error
    return grid


def _live_driver_info(value: object) -> dict[str, tuple[str, str]]:
    """``driver_id -> (nome, equipe)`` do ``starting_grid`` do meta ao vivo.

    O resultado final traz nome/equipe no ``history``; no modo ao vivo eles vem
    do ``starting_grid`` enriquecido que a borda emite no ``meta``. Ausentes,
    cada carro cai no proprio ``driver_id`` (sem quebrar).
    """

    if not isinstance(value, Sequence):
        return {}
    info: dict[str, tuple[str, str]] = {}
    for entry in value:
        if not isinstance(entry, Mapping) or "driver_id" not in entry:
            continue
        did = str(entry["driver_id"])
        info[did] = (
            str(entry.get("name", did)),
            str(entry.get("team_name", "")),
        )
    return info


def _refuel_levels(value: object) -> dict[tuple[str, int], float]:
    """``(driver_id, volta) -> massa antes de reabastecer`` do bloco ``fuel``.

    Corridas sem reabastecimento, ou salvas antes dele, nao trazem a lista;
    o resultado e vazio e o medidor interpola entre fins de volta como antes.
    """

    if not isinstance(value, Mapping):
        return {}
    events = value.get("refuel_stops")
    if events is None:
        return {}
    if not isinstance(events, Sequence):
        raise ValueError("fuel.refuel_stops deveria ser uma lista")
    levels = {}
    for event in events:
        try:
            levels[(str(event["driver_id"]), int(event["lap"]))] = float(
                event["fuel_before_kg"]
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"fuel.refuel_stops malformado: {error!r}") from error
    return levels


def _max_fuel_kg(value: object) -> float | None:
    """``max_fuel_kg`` do bloco ``fuel``; ``None`` se a corrida nao o traz."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError("bloco fuel deveria ser um objeto")
    max_fuel = value.get("max_fuel_kg")
    if max_fuel is None:
        return None
    try:
        max_fuel = float(max_fuel)
    except (TypeError, ValueError) as error:
        raise ValueError(f"fuel.max_fuel_kg malformado: {error!r}") from error
    if not max_fuel > 0.0:
        raise ValueError("fuel.max_fuel_kg deve ser positivo")
    return max_fuel


def _tyre_state(car: Mapping[str, object]) -> TyreState:
    compound = car.get("compound")
    age = car.get("tyre_age_laps")
    return TyreState(
        compound=str(compound) if compound is not None else None,
        age_laps=int(age) if age is not None else None,
        stops=int(car.get("stops_made") or 0),
    )


def _fuel_state(
    car: Mapping[str, object], before_refuel_kg: float | None = None
) -> FuelState | None:
    fuel = car.get("fuel_kg")
    if fuel is None:
        return None
    return FuelState(
        kg=float(fuel),
        saving_laps=int(car.get("fuel_saving_laps") or 0),
        refuels=int(car.get("refuels_made") or 0),
        before_refuel_kg=before_refuel_kg,
    )


def _build_timelines(
    history: Sequence[object],
    total_laps: int,
    starting_grid: Mapping[str, tuple[int, str, float | None]],
    refuel_levels: Mapping[tuple[str, int], float] | None = None,
    *,
    zero_lap_retirement_ids: frozenset[str] = frozenset(),
) -> tuple[CarTimeline, ...]:
    """Monte as linhas do tempo validando o contrato do ``history``.

    Cada retrato deve listar os carros com ``laps_completed`` e
    ``total_time_ms``. Um carro em pista avanca exatamente uma volta por
    retrato; um carro que abandonou repete o ultimo valor. Qualquer outra
    coisa indica um JSON de outra versao do motor, e o erro e explicito em vez
    de virar uma animacao plausivel e errada.

    O combustivel e opcional e vale por carro, tudo ou nada: sem a carga da
    largada ou sem ``fuel_kg`` em alguma volta nao ha de onde interpolar, e o
    carro fica sem combustivel em vez de ter um trecho adivinhado.
    """

    order: list[str] = []
    names: dict[str, str] = {}
    team_names: dict[str, str] = {}
    times: dict[str, list[float]] = {}
    statuses: dict[str, str] = {}
    tyres: dict[str, list[TyreState]] = {}
    # ``None`` assim que falta um retrato de combustivel do carro.
    fuels: dict[str, list[FuelState] | None] = {}
    causes: dict[str, str | None] = {}
    for snapshot in history:
        cars = snapshot.get("cars") if isinstance(snapshot, Mapping) else None
        if not isinstance(cars, Sequence):
            raise ValueError("retrato do history sem lista de carros")
        for car in cars:
            try:
                driver_id = str(car["driver_id"])
                laps = int(car["laps_completed"])
                total_ms = float(car["total_time_ms"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(f"carro malformado no history: {error!r}") from error
            if driver_id not in times:
                order.append(driver_id)
                names[driver_id] = str(car.get("name", driver_id))
                team_names[driver_id] = str(car.get("team_name", ""))
                times[driver_id] = []
                start = starting_grid.get(driver_id)
                tyres[driver_id] = [
                    TyreState(start[1], 0, 0) if start else TyreState(None, None, 0)
                ]
                start_fuel = start[2] if start else None
                fuels[driver_id] = (
                    [FuelState(start_fuel, 0)] if start_fuel is not None else None
                )
            lap_times = times[driver_id]
            if laps == len(lap_times) + 1:
                previous = lap_times[-1] if lap_times else 0.0
                lap_times.append(max(total_ms, previous))
                try:
                    tyres[driver_id].append(_tyre_state(car))
                except (TypeError, ValueError) as error:
                    raise ValueError(
                        f"{driver_id}: pneu malformado no history: {error!r}"
                    ) from error
                fuel_states = fuels[driver_id]
                if fuel_states is not None:
                    try:
                        fuel = _fuel_state(
                            car, (refuel_levels or {}).get((driver_id, laps))
                        )
                    except (TypeError, ValueError) as error:
                        raise ValueError(
                            f"{driver_id}: combustivel malformado no history: {error!r}"
                        ) from error
                    if fuel is None:
                        fuels[driver_id] = None
                    else:
                        fuel_states.append(fuel)
            elif laps != len(lap_times):
                raise ValueError(
                    f"{driver_id}: laps_completed salta de {len(lap_times)} para {laps}"
                )
            statuses[driver_id] = str(car.get("status", ""))
            cause = car.get("retirement_cause")
            causes[driver_id] = str(cause) if cause is not None else None

    timelines = []
    for driver_id in order:
        lap_times = times[driver_id]
        retired = statuses[driver_id] == RETIRED
        if len(lap_times) > total_laps:
            raise ValueError(f"{driver_id}: mais voltas que total_laps")
        if not retired and len(lap_times) != total_laps:
            raise ValueError(
                f"{driver_id}: em prova com {len(lap_times)} de {total_laps} voltas"
            )
        if not lap_times and not (retired and driver_id in zero_lap_retirement_ids):
            raise ValueError(f"{driver_id}: sem nenhuma volta registrada")
        start = starting_grid.get(driver_id)
        timelines.append(
            CarTimeline(
                driver_id,
                names[driver_id],
                tuple(lap_times),
                retired,
                team_name=team_names[driver_id],
                tyre_states=tuple(tyres[driver_id]),
                retirement_cause=causes[driver_id] if retired else None,
                grid_position=start[0] if start else None,
                fuel_states=tuple(fuels[driver_id] or ()),
            )
        )
    if not timelines:
        raise ValueError("history sem carros")
    return tuple(timelines)


def _lap_in_progress(laps: float, total_laps: int) -> int:
    return max(1, min(floor(laps) + 1, total_laps))


def _next_lap_end(car: CarTimeline, laps: float) -> float:
    times = car.lap_end_times_ms
    if not times:
        return car.finish_time_ms
    return times[min(floor(laps), len(times) - 1)]


def track_condition_label(race: Mapping, lap: int, t_ms: float | None = None) -> str | None:
    """Agua, temperatura do asfalto, umidade e borracha, para o painel de clima.

    Prefere ``track_conditions_live`` (serie temporal por tick: ``[t_ms,
    surface_water, track_temp_c, rubber, humidity_pct]``) quando a corrida a traz e
    ``t_ms`` e dado, interpolando linearmente no tempo -- e assim que o painel varia por
    tick, e nao em degraus de volta. Sem a serie (corridas salvas antes dela), cai em
    ``track_conditions`` por volta (ADR 0015). Corridas antigas sem nenhum dos
    dois devolvem ``None`` e o painel mostra so a chuva. A agua e a borracha
    saem em porcentagem do indice 0-1.
    """

    water: float | None = None
    temp: float | None = None
    rubber: float | None = None
    humidity: float | None = None
    live = race.get("track_conditions_live") if isinstance(race, Mapping) else None
    if isinstance(live, Sequence) and live and t_ms is not None:
        water, temp, rubber, humidity = _interpolate_track_condition(live, t_ms)
    else:
        rows = race.get("track_conditions") if isinstance(race, Mapping) else None
        if not isinstance(rows, Sequence) or not rows:
            return None
        row = rows[min(max(lap, 1), len(rows)) - 1]
        if not isinstance(row, Mapping):
            return None
        water = row.get("surface_water")
        temp = row.get("track_temp_c")
        rubber = row.get("rubber")
        humidity = row.get("humidity_pct")
    parts = []
    if isinstance(water, (int, float)):
        # Pista seca aparece como 0%, em vez de a agua sumir do painel.
        parts.append(f"agua {round(max(0.0, water) * 100)}%")
    if isinstance(temp, (int, float)):
        parts.append(f"pista {temp:.0f} °C")
    if isinstance(humidity, (int, float)):
        parts.append(f"umidade {round(humidity)}%")
    if isinstance(rubber, (int, float)):
        parts.append(f"borracha {round(rubber * 100)}%")
    return " · ".join(parts) or None


def _interpolate_track_condition(
    series: Sequence, t_ms: float
) -> tuple[float | None, float | None, float | None, float | None]:
    """Agua, temperatura, borracha e umidade interpoladas na serie temporal."""

    index = bisect_right(series, t_ms, key=lambda p: p[0])
    a = series[max(0, index - 1)]
    b = series[min(index, len(series) - 1)]
    span = b[0] - a[0]
    f = max(0.0, min(1.0, (t_ms - a[0]) / span)) if span else 0.0
    water = a[1] + (b[1] - a[1]) * f
    temp = a[2] + (b[2] - a[2]) * f
    rubber = None
    if (
        len(a) > 3
        and len(b) > 3
        and isinstance(a[3], (int, float))
        and isinstance(b[3], (int, float))
    ):
        rubber = a[3] + (b[3] - a[3]) * f
    humidity = None
    if (
        len(a) > 4
        and len(b) > 4
        and isinstance(a[4], (int, float))
        and isinstance(b[4], (int, float))
    ):
        humidity = a[4] + (b[4] - a[4]) * f
    return water, temp, rubber, humidity
