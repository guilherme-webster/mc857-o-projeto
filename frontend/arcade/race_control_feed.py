"""Estado da pista e mensagens de controle de prova para a TrackView.

Traduz ``race_control_by_lap`` e ``race_control_events`` do motor detalhado em
um rotulo de status por volta e em mensagens curtas em portugues. Nao importa o
Arcade: cores e posicoes na tela ficam com a view.

Convencao temporal do motor (``domain/race_control.py``):

- ``race_control_by_lap[lap]`` e o estado *aplicado durante* a volta ``lap``;
- um evento com ``lap = L`` acontece *ao fim* da volta ``L``: o incidente e
  sorteado depois de contabilizar a volta, e a resposta passa a valer na
  volta ``L + 1``.

Por isso a view consulta o status pela volta em andamento do lider e revela um
evento quando o lider completa a volta do evento. O controle de prova do motor
e global (nao ha setores), e a faixa tambem e: carros que ainda fecham a volta
do incidente ja aparecem sob a nova bandeira.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

STATUS_LABELS = {
    "GREEN": "BANDEIRA VERDE",
    "YELLOW": "BANDEIRA AMARELA",
    "VSC": "VSC",
    "SC": "SAFETY CAR",
    "RED": "BANDEIRA VERMELHA",
}
RESTART_LABEL = "RELARGADA"
#: Tempo em que a faixa verde fica na tela depois de uma neutralizacao.
_GREEN_NOTICE_MS = 10_000.0

_STATUS_NAMES = {
    "YELLOW": "Bandeira amarela",
    "VSC": "VSC",
    "SC": "Safety car",
    "RED": "Bandeira vermelha",
}
_ENDED = {
    "YELLOW": "Fim da bandeira amarela",
    "VSC": "Fim do VSC",
    "SC": "Safety car recolhido",
    "RED": "Fim da bandeira vermelha",
}

# Motivos de troca por clima gerados pelo motor (domain/strategy.py).
_WATER_REASON = re.compile(
    r"(?:Chuva: água atingiu|Pista secando: água caiu para) (\d+)%"
)


@dataclass(frozen=True, slots=True)
class TrackStatus:
    """Estado da pista numa volta; ``restart`` marca a volta de relargada."""

    status: str
    restart: bool

    @property
    def label(self) -> str:
        if self.restart and self.status == "GREEN":
            return RESTART_LABEL
        return STATUS_LABELS.get(self.status, self.status)


@dataclass(frozen=True, slots=True)
class FeedEntry:
    """Mensagem do controle de prova; ``status`` orienta a cor, se houver."""

    lap: int
    text: str
    status: str | None
    time_ms: float | None = None


class RaceControlFeed:
    """Consulta por volta do controle de prova de uma corrida simulada.

    Corridas sem ``race_control_by_lap`` ou ``race_control_events`` (o motor
    detalhado sempre os produz) ficam sem faixa e sem mensagens: a ausencia e
    mostrada como ausencia, nunca como bandeira verde inventada.
    """

    def __init__(self, race: Mapping[str, object], names: Mapping[str, str]) -> None:
        self._names = names
        self._by_lap: dict[int, TrackStatus] = {}
        for item in _sequence(race.get("race_control_by_lap")):
            try:
                lap = int(item["lap"])
                status = str(item["status"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(
                    f"race_control_by_lap malformado: {error!r}"
                ) from error
            self._by_lap[lap] = TrackStatus(status, bool(item.get("restart_lap")))

        self._timeline = [
            (float(item["time_ms"]), str(item["status"]), bool(item.get("restart_lap")))
            for item in _sequence(race.get("race_control_timeline"))
        ]
        self._entries: list[FeedEntry] = []
        # Quem ja tem linha propria no instante do abandono: a linha generica
        # do incidente ("Quebra: X") so sairia depois, repetindo a informacao.
        reported = {
            str(item["driver_id"])
            for item in _sequence(race.get("retirement_log"))
        }
        for event in _sequence(race.get("contact_events_2d")):
            reported.update(map(str, event.get("retired_driver_ids") or ()))
        for event in _sequence(race.get("race_control_events")):
            entry = self._describe(event)
            if event.get("type") == "incident_response":
                cause = event.get("cause")
                drivers = (
                    _sequence(cause.get("driver_ids"))
                    if isinstance(cause, Mapping)
                    else ()
                )
                if drivers and reported.intersection(map(str, drivers)):
                    continue
            # Registros antigos nao tem instante: seguem revelados por volta.
            if event.get("time_ms") is not None:
                entry = replace(entry, time_ms=float(event["time_ms"]))
            self._entries.append(entry)
        # ``damage`` so aparece em corridas salvas antes da v3 do contato, em
        # que o impacto sobrevivido deixava dano; ``impact`` cai em "Contato".
        descriptions = {"damage": "Contato com dano",
                        "retirement": "Abandono por impacto"}
        for event in _sequence(race.get("contact_events_2d")):
            # Toque leve nao muda nada na corrida e so poluiria o registro.
            if event.get("kind") == "touch":
                continue
            label = descriptions.get(event.get("kind"), "Contato")
            drivers = " x ".join(self._names.get(did, did) for did in event["driver_ids"])
            text = f"{label}: {drivers}"
            out = event.get("retired_driver_ids")
            if out:
                gone = ", ".join(self._names.get(did, did) for did in out)
                text += f" | saiu {gone}"
            if event.get("closing_speed_ms") is not None:
                text += f" ({float(event['closing_speed_ms']) * 3.6:.0f} km/h)"
            self._entries.append(FeedEntry(int(event["lap"]), text, None,
                                           float(event["time_ms"])))
        for item in _sequence(race.get("retirement_log")):
            self._entries.append(
                FeedEntry(
                    int(item["lap"]),
                    self._retirement_text(item),
                    None,
                    float(item["time_ms"]),
                )
            )
        for event in _sequence(race.get("pit_stop_events")):
            if event.get("type") == "entry":
                did = str(event.get("driver_id", ""))
                driver_name = self._names.get(did, did)
                compound = str(event.get("compound", ""))
                reason = _short_reason(str(event.get("reason", "Troca de pneus")))
                target_str = f" -> {compound}" if compound else ""
                text = f"Box: {driver_name}{target_str} ({reason})"
                time_ms = (
                    float(event["time_ms"])
                    if event.get("time_ms") is not None
                    else None
                )
                lap = int(event.get("lap") or 1)
                self._entries.append(FeedEntry(lap, text, "PIT", time_ms))
        # Com instante em todas, a ordem e cronologica (a volta de um
        # retardatario e menor que a do lider e o jogaria para tras na lista).
        if all(e.time_ms is not None for e in self._entries):
            self._entries.sort(key=lambda e: e.time_ms)
        else:
            self._entries.sort(
                key=lambda e: (
                    e.lap, e.time_ms if e.time_ms is not None else float("inf")
                )
            )

    def status_on_lap(self, lap: int) -> TrackStatus | None:
        """Estado a destacar na faixa da volta, ou ``None`` em pista normal.

        O motor registra o status de TODAS as voltas, inclusive as verdes. A
        faixa verde so aparece quando sinaliza algo: relargada ou a volta em
        que a pista volta ao verde depois de uma neutralizacao. Nas demais
        voltas verdes nao ha faixa (senao ela ficaria fixa a corrida toda).
        """

        status = self._by_lap.get(lap)
        if status is None or status.status != "GREEN" or status.restart:
            return status
        previous = self._by_lap.get(lap - 1)
        if previous is not None and previous.status != "GREEN":
            return status
        return None

    def status_at(self, lap: int, t_ms: float) -> TrackStatus | None:
        """Estado a destacar no instante ``t_ms``.

        Usa os instantes de mudanca do motor 2D; corridas sem eles (salvas
        antes ou do motor por volta) seguem a consulta por volta.
        """

        if not self._timeline:
            return self.status_on_lap(lap)
        index = -1
        for position, item in enumerate(self._timeline):
            if item[0] > t_ms:
                break
            index = position
        if index < 0:
            return None
        since, status, restart = self._timeline[index]
        if status != "GREEN":
            return TrackStatus(status, restart)
        if index == 0 or self._timeline[index - 1][1] == "GREEN":
            previous_restart = index > 0 and self._timeline[index - 1][2]
            if not previous_restart:
                return None
        if not restart and t_ms - since > _GREEN_NOTICE_MS:
            return None
        return TrackStatus(status, restart)

    def entries_through(self, laps_completed: float, t_ms: float | None = None) -> list[FeedEntry]:
        """Mensagens das voltas ja completadas, em ordem cronologica."""

        return [entry for entry in self._entries
                if ((entry.time_ms <= t_ms if t_ms is not None else False)
                    if entry.time_ms is not None else entry.lap <= laps_completed)]

    def _retirement_text(self, item: Mapping[str, object]) -> str:
        """Resuma um abandono sem toque: quem, por que e onde.

        Os numeros do sorteio ficam so em ``retirement_log``, para a linha
        caber na tela.
        """

        did = str(item["driver_id"])
        name = self._names.get(did, did)
        where = (
            f"{float(item['lap_fraction']):.0%} da volta, "
            f"{float(item['speed_kmh']):.0f} km/h"
        )
        if item["kind"] == "fuel":
            return f"{name} sem combustível ({where})"
        if item["kind"] == "mechanical":
            return f"{name} quebrou: pane aleatória ({where})"
        return (
            f"{name} rodou na chuva, pneu {item['compound']} ({where})"
        )

    def _describe(self, event: object) -> FeedEntry | None:
        if not isinstance(event, Mapping):
            raise ValueError("evento de controle de prova malformado")
        try:
            lap = int(event["lap"])
            kind = str(event["type"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(
                f"evento de controle de prova malformado: {error!r}"
            ) from error

        status = event.get("status")
        status = str(status) if status is not None else None
        name = _STATUS_NAMES.get(status or "", status)
        duration = event.get("duration_laps")
        if kind == "incident_response":
            # A resposta pedida por cada incidente pode ser superada por outra
            # mais grave na mesma volta; a efetiva vem no evento de transicao.
            return FeedEntry(lap, self._incident_text(event.get("cause")), None)
        if kind == "race_control_started":
            return FeedEntry(lap, f"{name}{_laps(duration)}", status)
        if kind == "race_control_escalated":
            return FeedEntry(lap, f"Escalado: {name}{_laps(duration)}", status)
        if kind == "race_control_extended":
            return FeedEntry(lap, f"Prorrogado: {name}{_laps(duration)}", status)
        if kind == "race_control_ended":
            return FeedEntry(lap, _ENDED.get(status or "", f"Fim de {status}"), None)
        if kind == "safety_car_unlapping":
            return FeedEntry(lap, "Retardatários podem se desdobrar", status)
        if kind == "safety_car_in":
            return FeedEntry(lap, "Safety car entra nos boxes", status)
        if kind == "red_flag_stopped":
            return FeedEntry(lap, "Corrida suspensa: carros parados nos boxes", status)
        if kind == "red_flag_unlapping":
            return FeedEntry(lap, "Retardatários recuperam uma volta", status)
        if kind == "red_flag_formation":
            return FeedEntry(lap, "Saída dos boxes atras do safety car", "SC")
        if kind == "red_flag_green":
            return FeedEntry(lap, "Relargada do grid", "GREEN")
        if kind == "restart_scheduled":
            return FeedEntry(lap, f"Relargada na volta {lap + 1}", "GREEN")
        # Tipo novo do motor: mostrar cru e melhor que esconder.
        return FeedEntry(lap, kind, status)

    def _incident_text(self, cause: object) -> str:
        if not isinstance(cause, Mapping):
            return "Incidente"
        drivers = [
            self._names.get(str(driver_id), str(driver_id))
            for driver_id in _sequence(cause.get("driver_ids"))
        ]
        kind = cause.get("kind")
        if kind == "contact":
            return f"Contato: {' x '.join(drivers)}"
        if kind == "solo_crash":
            return f"Batida: {', '.join(drivers)}"
        if kind == "mechanical":
            return f"Quebra: {', '.join(drivers)}"
        return f"Incidente ({kind}): {', '.join(drivers)}"


def safety_car_position(
    series: Sequence, t_ms: float, lap_length_m: float
) -> tuple[float | None, float | None, float] | None:
    """``(distancia na volta, distancia nos boxes, lateral)`` do safety car.

    Das duas distancias (m) so uma vem preenchida; ``None`` no lugar do trio
    significa fora de cena. ``series`` e ``[[t_ms, na_volta, nos_boxes,
    lateral_m], ...]`` em ordem de tempo; o lateral (m) leva o carro para o
    lado dos boxes antes de entrar e depois de sair, como os pilotos. Corridas
    salvas antes dele trazem so tres campos e ficam no eixo (lateral 0).
    """

    index = bisect_right(series, t_ms, key=lambda point: point[0]) - 1
    if index < 0:
        return None
    start_ms, ring, *rest = series[index]
    pit = rest[0] if rest else None
    lateral = float(rest[1]) if len(rest) > 1 and rest[1] is not None else 0.0
    if ring is None and pit is None:
        return None
    if index + 1 < len(series):
        end_ms, end_ring, *end_rest = series[index + 1]
        end_pit = end_rest[0] if end_rest else None
        share = (t_ms - start_ms) / (end_ms - start_ms) if end_ms > start_ms else 0.0
        if ring is not None and end_ring is not None:
            ring = (ring + ((end_ring - ring) % lap_length_m) * share) % lap_length_m
            if len(end_rest) > 1 and end_rest[1] is not None:
                lateral += (float(end_rest[1]) - lateral) * share
        if pit is not None and end_pit is not None:
            pit += (end_pit - pit) * share
    return ring, pit, lateral


def _short_reason(reason: str) -> str:
    """Tire do motivo da parada o prefixo e o detalhe final entre parenteses.

    Nas trocas por clima o feed mostra só a água na pista: o composto ao lado
    já diz se foi chuva ou pista secando.
    """

    short = reason.removeprefix("Estratégia: ").split(" (")[0]
    water = _WATER_REASON.fullmatch(short)
    return f"água: {water.group(1)}%" if water else short


def _sequence(value: object) -> Sequence:
    if value is None:
        return ()
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return value
    raise ValueError("campo de controle de prova deveria ser uma lista")


def _laps(duration: object) -> str:
    if not isinstance(duration, int) or isinstance(duration, bool):
        return ""
    return f" ({duration} volta{'s' if duration != 1 else ''})"
