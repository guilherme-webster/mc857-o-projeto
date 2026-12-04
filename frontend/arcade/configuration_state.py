"""Presentation state and validation for the race configuration screens."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from random import Random
from secrets import randbelow

PRESET_OPTIONS = ("Corrida livre", "GP de São Paulo 2024")
WEATHER_OPTIONS = ("Seco", "Chuva leve", "Chuva intensa")
MIN_LAPS = 1
MAX_LAPS = 200
MAX_SEED = 2**53 - 1

# Compatibilidade com backends anteriores à issue #107. O catálogo atual é a
# fonte do padrão por pista; 69 só é usado quando ``default_laps`` não existe.
DEFAULT_LAPS_FALLBACK = 69


class ConfigurationFormError(ValueError):
    """Raised when form values cannot create a valid scenario."""


def parse_optional_seed(value: str) -> int | None:
    """Leia uma seed decimal opcional no intervalo exato aceito pela API."""

    text = value.strip()
    if not text:
        return None
    try:
        seed = int(text)
    except ValueError as error:
        raise ConfigurationFormError("a semente deve ser um número inteiro") from error
    if not 0 <= seed <= MAX_SEED:
        raise ConfigurationFormError(f"a semente deve estar entre 0 e {MAX_SEED}")
    return seed


def generate_seed() -> int:
    """Gere na borda uma seed JSON-safe; o núcleo nunca escolhe a própria seed."""

    return randbelow(MAX_SEED + 1)


def automatic_track_order(
    circuit_ids: tuple[str, ...],
    total_stages: int,
    tournament_seed: int,
    *,
    allow_repeats: bool,
) -> tuple[str, ...]:
    """Monte a ordem automática exclusivamente a partir da seed do torneio."""

    ids = tuple(sorted(circuit_ids))
    if not ids:
        raise ConfigurationFormError("não há pistas disponíveis")
    if type(total_stages) is not int or total_stages < 1:
        raise ConfigurationFormError("o torneio deve ter pelo menos uma etapa")
    if not allow_repeats and total_stages > len(ids):
        raise ConfigurationFormError("não há pistas únicas suficientes")
    if type(tournament_seed) is not int or not 0 <= tournament_seed <= MAX_SEED:
        raise ConfigurationFormError(f"a semente deve estar entre 0 e {MAX_SEED}")

    chooser = Random(tournament_seed)
    if allow_repeats:
        return tuple(chooser.choice(ids) for _ in range(total_stages))
    return tuple(chooser.sample(ids, total_stages))


@dataclass(frozen=True, slots=True)
class WeatherRange:
    """A contiguous inclusive range of laps with the same weather condition."""

    start_lap: int
    end_lap: int
    weather: str


@dataclass(frozen=True, slots=True)
class WeatherSchedule:
    """Weather selected for every lap of one configured race."""

    by_lap: tuple[str, ...]

    def __post_init__(self) -> None:
        """Require at least one lap and a known condition for every lap."""

        if not self.by_lap:
            raise ConfigurationFormError("o clima deve cobrir pelo menos uma volta")
        unknown = set(self.by_lap) - set(WEATHER_OPTIONS)
        if unknown:
            raise ConfigurationFormError("condição climática desconhecida")

    @classmethod
    def dry(cls, laps: int) -> WeatherSchedule:
        """Create a schedule with dry weather for all ``laps``."""

        _validate_laps(laps)
        return cls((WEATHER_OPTIONS[0],) * laps)

    @classmethod
    def uniform(cls, laps: int, weather: str) -> WeatherSchedule:
        """Create a schedule with the same condition ``weather`` for all ``laps``."""

        _validate_laps(laps)
        if weather not in WEATHER_OPTIONS:
            raise ConfigurationFormError("condição climática desconhecida")
        return cls((weather,) * laps)

    @property
    def total_laps(self) -> int:
        """Return the number of configured laps."""

        return len(self.by_lap)

    def resize(self, laps: int, weather: str = WEATHER_OPTIONS[0]) -> WeatherSchedule:
        """Preserve existing laps, truncate excess and add new laps as ``weather``.

        Sem ``weather``, as voltas novas são secas (comportamento antigo).
        """

        _validate_laps(laps)
        if weather not in WEATHER_OPTIONS:
            raise ConfigurationFormError("condição climática desconhecida")
        if laps <= self.total_laps:
            return WeatherSchedule(self.by_lap[:laps])
        missing = (weather,) * (laps - self.total_laps)
        return WeatherSchedule(self.by_lap + missing)

    def apply(self, start_lap: int, end_lap: int, weather: str) -> WeatherSchedule:
        """Return a copy with ``weather`` applied to an inclusive lap range."""

        if weather not in WEATHER_OPTIONS:
            raise ConfigurationFormError("condição climática desconhecida")
        if start_lap < 1 or end_lap > self.total_laps:
            raise ConfigurationFormError(
                f"as voltas devem estar entre 1 e {self.total_laps}"
            )
        if start_lap > end_lap:
            raise ConfigurationFormError(
                "a volta inicial não pode ser maior que a volta final"
            )
        updated = list(self.by_lap)
        updated[start_lap - 1 : end_lap] = (weather,) * (end_lap - start_lap + 1)
        return WeatherSchedule(tuple(updated))

    def apply_text(
        self, *, start_lap: str, end_lap: str, weather: str
    ) -> WeatherSchedule:
        """Parse interval text and apply its weather condition."""

        try:
            parsed_start = int(start_lap.strip())
            parsed_end = int(end_lap.strip())
        except ValueError as error:
            raise ConfigurationFormError(
                "as voltas inicial e final devem ser números inteiros"
            ) from error
        return self.apply(parsed_start, parsed_end, weather)

    def ranges(self) -> tuple[WeatherRange, ...]:
        """Compress the per-lap representation into contiguous ranges."""

        ranges: list[WeatherRange] = []
        start = 1
        current = self.by_lap[0]
        for lap, weather in enumerate(self.by_lap[1:], start=2):
            if weather == current:
                continue
            ranges.append(WeatherRange(start, lap - 1, current))
            start = lap
            current = weather
        ranges.append(WeatherRange(start, self.total_laps, current))
        return tuple(ranges)

    def summary(self) -> str:
        """Return one readable line per contiguous weather range."""

        return "\n".join(
            _format_weather_range(weather_range) for weather_range in self.ranges()
        )

    def compact_summary(self, maximum_ranges: int = 3) -> str:
        """Return a short summary suitable for the main configuration card."""

        ranges = self.ranges()
        visible = ranges[:maximum_ranges]
        lines = [_format_weather_range(weather_range) for weather_range in visible]
        if len(ranges) > maximum_ranges:
            lines.append(f"+ {len(ranges) - maximum_ranges} faixa(s)")
        return "\n".join(lines)


def _validate_laps(laps: int) -> None:
    """Validate the supported lap-count range shared by both screens."""

    if not MIN_LAPS <= laps <= MAX_LAPS:
        raise ConfigurationFormError(
            f"o número de voltas deve estar entre {MIN_LAPS} e {MAX_LAPS}"
        )


DEFAULT_WEATHER_SCHEDULE = WeatherSchedule.dry(DEFAULT_LAPS_FALLBACK)

SCORING_OPTIONS = ("F1 oficial", "Sem pontuação")
# Clima padrão do torneio: ao escolher uma condição, todas as voltas de todas as
# pistas da sequência recebem essa condição. Cada etapa continua editável.
# "Aleatório" sorteia um clima de WEATHER_OPTIONS para cada etapa; é o padrão.
WEATHER_MODE_RANDOM = "Aleatório"
WEATHER_MODE_OPTIONS = (WEATHER_MODE_RANDOM, *WEATHER_OPTIONS)
# Valores de torneios salvos antes do clima padrão. Continuam válidos ao carregar;
# o clima de cada etapa é a fonte da verdade, então eles não forçam nada.
LEGACY_WEATHER_MODES = ("Configuração por corrida", "Seco em todas")
TIEBREAK_OPTIONS = ("Melhor posição média", "Mais vitórias")


@dataclass(frozen=True, slots=True)
class TournamentRules:
    """Regras gerais da sequência, independentes dos widgets Arcade."""

    name: str = "Temporada personalizada"
    total_stages: int = 1
    scoring: str = SCORING_OPTIONS[0]
    generation_mode: str = "Manual"
    weather_mode: str = WEATHER_MODE_RANDOM
    allow_repeats: bool = False
    tiebreak: str = TIEBREAK_OPTIONS[0]

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ConfigurationFormError("informe um nome para o torneio")
        if not 1 <= self.total_stages <= 24:
            raise ConfigurationFormError("o torneio deve ter entre 1 e 24 etapas")
        if self.scoring not in SCORING_OPTIONS:
            raise ConfigurationFormError("sistema de pontuação desconhecido")
        if self.generation_mode not in ("Manual", "Automática"):
            raise ConfigurationFormError("modo de geração desconhecido")
        if self.weather_mode not in WEATHER_MODE_OPTIONS + LEGACY_WEATHER_MODES:
            raise ConfigurationFormError("modo de clima desconhecido")
        if self.tiebreak not in TIEBREAK_OPTIONS:
            raise ConfigurationFormError("critério de desempate desconhecido")


@dataclass(frozen=True, slots=True)
class SessionConfiguration:
    """Options of one tournament stage; these do not alter historical facts."""

    first_lap: int
    last_lap: int
    start_mode: str = "Parada"

    def __post_init__(self) -> None:
        if not 1 <= self.first_lap <= self.last_lap <= MAX_LAPS:
            raise ConfigurationFormError("intervalo de voltas da sessão inválido")
        if self.start_mode not in ("Parada", "Lançada"):
            raise ConfigurationFormError("modo de largada desconhecido")


#: Posicoes dos sliders de incidentes (multiplicadores do risco do motor).
INCIDENT_STEPS = (0.0, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0)


@dataclass(frozen=True, slots=True)
class IncidentChances:
    """Multiplicador da chance de cada incidente em uma etapa (1.0 = padrao)."""

    contact: float = 1.0
    spin: float = 1.0
    mechanical: float = 1.0


#: Resposta a um acidente, na ordem em que os sliders aparecem.
CRASH_RESPONSE_KEYS = ("red", "sc", "vsc", "yellow")


@dataclass(frozen=True, slots=True)
class CrashResponseChances:
    """Porcentagem de cada resposta a um acidente; somam 100.

    Os padroes sao os do motor (``heuristic-race-control-v2``) arredondados.
    """

    red: int = 10
    sc: int = 30
    vsc: int = 15
    yellow: int = 45

    def with_value(self, key: str, value: int) -> CrashResponseChances:
        """Fixe ``key`` em ``value`` e reparta o resto na proporcao atual."""

        return _rebalance(self, CRASH_RESPONSE_KEYS, key, value, "yellow")


MECHANICAL_RESPONSE_KEYS = ("red", "sc", "vsc", "yellow", "none")


@dataclass(frozen=True, slots=True)
class MechanicalResponseChances:
    """Porcentagem de cada resposta a uma quebra; somam 100."""

    red: int = 0
    sc: int = 0
    vsc: int = 10
    yellow: int = 25
    none: int = 65

    def with_value(self, key: str, value: int) -> MechanicalResponseChances:
        """Fixe ``key`` em ``value`` e reparta o resto na proporcao atual."""

        return _rebalance(self, MECHANICAL_RESPONSE_KEYS, key, value, "none")


def _rebalance(chances, keys: tuple[str, ...], key: str, value: int, fallback: str):
    """Nova reparticao com ``key`` fixo, mantendo o total em 100."""

    value = min(100, max(0, value))
    others = [k for k in keys if k != key]
    total = sum(getattr(chances, k) for k in others)
    rest = 100 - value
    shares = {
        k: rest * getattr(chances, k) // total if total else 0 for k in others
    }
    # Sobra do arredondamento (ou tudo, se os demais estavam em zero).
    largest = max(others, key=lambda k: (shares[k], k == fallback))
    shares[largest] += rest - sum(shares.values())
    return type(chances)(**{key: value}, **shares)


@dataclass(frozen=True, slots=True)
class PlannedRace:
    """Configuração de uma etapa, independente de corridas históricas."""

    circuit_id: str
    name: str
    configuration: ConfigurationFormData
    session: SessionConfiguration | None = None
    incidents: IncidentChances = IncidentChances()
    crash_response: CrashResponseChances = CrashResponseChances()
    mechanical_response: MechanicalResponseChances = MechanicalResponseChances()


@dataclass(frozen=True, slots=True)
class SimulationPlan:
    """Sequência ordenada de etapas configuradas pelo usuário."""

    races: tuple[PlannedRace, ...]
    rules: TournamentRules = TournamentRules()
    tournament_seed: int | None = None

    def __post_init__(self) -> None:
        """Não permita sequência vazia nem a mesma pista duas vezes."""

        if not self.races:
            raise ConfigurationFormError("selecione pelo menos uma pista")
        ids = [race.circuit_id for race in self.races]
        if any(not race.circuit_id or not race.name for race in self.races):
            raise ConfigurationFormError("pista sem identificação")
        if not self.rules.allow_repeats and len(ids) != len(set(ids)):
            raise ConfigurationFormError("pistas duplicadas na sequência")
        if self.tournament_seed is not None and not (
            type(self.tournament_seed) is int
            and 0 <= self.tournament_seed <= MAX_SEED
        ):
            raise ConfigurationFormError(f"a semente deve estar entre 0 e {MAX_SEED}")


@dataclass(frozen=True, slots=True)
class ConfigurationFormData:
    """Validated values collected by the Arcade configuration flow."""

    preset: str = PRESET_OPTIONS[0]
    laps: int = DEFAULT_LAPS_FALLBACK
    weather_schedule: WeatherSchedule = DEFAULT_WEATHER_SCHEDULE

    def __post_init__(self) -> None:
        """Validate fields without depending on Arcade widgets."""

        if self.preset not in PRESET_OPTIONS:
            raise ConfigurationFormError("simulação pré-definida desconhecida")
        _validate_laps(self.laps)
        if self.weather_schedule.total_laps != self.laps:
            raise ConfigurationFormError(
                "o clima deve possuir uma condição para cada volta"
            )

    @classmethod
    def from_text(
        cls,
        *,
        preset: str,
        laps: str,
        weather_schedule: WeatherSchedule | None = None,
        new_lap_weather: str = WEATHER_OPTIONS[0],
    ) -> ConfigurationFormData:
        """Parse widget text and preserve the configured weather where possible.

        ``new_lap_weather`` é o clima das voltas que forem acrescentadas.
        """

        try:
            parsed_laps = int(laps.strip())
        except ValueError as error:
            raise ConfigurationFormError(
                "o número de voltas deve ser um número inteiro"
            ) from error
        _validate_laps(parsed_laps)
        schedule = weather_schedule or WeatherSchedule.dry(parsed_laps)
        return cls(
            preset=preset,
            laps=parsed_laps,
            weather_schedule=schedule.resize(parsed_laps, new_lap_weather),
        )


def default_laps_from_track(track: Mapping[str, object]) -> int:
    """Leia o padrão da API, mantendo compatibilidade com o contrato antigo."""

    value = track.get("default_laps", DEFAULT_LAPS_FALLBACK)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigurationFormError("número de voltas padrão da pista inválido")
    _validate_laps(value)
    return value


def configuration_for_track(
    track: Mapping[str, object],
    existing: ConfigurationFormData | None = None,
) -> ConfigurationFormData:
    """Crie o formulário de uma pista apenas se o usuário ainda não o editou.

    O clima nasce seco e cobre exatamente o total informado pelo backend. Um
    objeto ``existing`` é devolvido sem alterações, preservando voltas e clima.
    """

    if existing is not None:
        return existing
    laps = default_laps_from_track(track)
    return ConfigurationFormData(laps=laps, weather_schedule=WeatherSchedule.dry(laps))


def _format_weather_range(weather_range: WeatherRange) -> str:
    """Format one inclusive interval without hiding single-lap ranges."""

    if weather_range.start_lap == weather_range.end_lap:
        laps = f"Volta {weather_range.start_lap}"
    else:
        laps = f"Voltas {weather_range.start_lap}–{weather_range.end_lap}"
    return f"{laps}: {weather_range.weather}"
