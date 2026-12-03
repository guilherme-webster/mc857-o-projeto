from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class CatalogEntryResponse(BaseModel):
    driver_id: str
    driver_name: str
    driver_code: str | None
    team_id: str
    team_name: str


class CatalogResponse(BaseModel):
    count: int
    entries: list[CatalogEntryResponse]


class BuildGridRequest(BaseModel):
    """``race`` monta o grid com a largada de ``race_id`` no historico; o
    tamanho vem da propria corrida."""

    size: int | None = Field(default=None, ge=1, le=40)
    mode: Literal["manual", "random", "race"]
    pair_ids: list[str] = Field(default_factory=list)
    race_id: str | None = None
    seed: int | None = Field(default=None, ge=0, le=2**53 - 1)

    @model_validator(mode="after")
    def _validate_scenario(self) -> BuildGridRequest:
        if self.mode in ("random", "race") and self.pair_ids:
            raise ValueError(f"pair_ids are not accepted in {self.mode} mode")
        if self.mode == "race":
            if not self.race_id:
                raise ValueError("race mode requires race_id")
            if self.size is not None:
                raise ValueError("size comes from the race in race mode")
        else:
            if self.race_id is not None:
                raise ValueError("race_id is only accepted in race mode")
            if self.size is None:
                raise ValueError(f"size is required in {self.mode} mode")
        return self


class DriverAttributesResponse(BaseModel):
    archetype: Literal["aggressive", "balanced", "conservative"]
    pace_offset_pct: float
    consistency_factor: float
    tyre_management_factor: float
    aggression: float
    composure: float
    sources: dict[str, Literal["generated", "preset", "manual"]]
    v_max_kmh: float = 338.0
    a_max_ms2: float = 14.1


class DriverProfileResponse(BaseModel):
    """Perfil ficticio nomeado aplicado ao piloto (origem ``preset``)."""

    characterization: str
    parameter_version: str


class GridEntryResponse(BaseModel):
    driver_id: str
    driver_name: str
    team_id: str
    team_name: str
    attributes: DriverAttributesResponse
    profile: DriverProfileResponse | None = None


class BuildGridResponse(BaseModel):
    size: int
    seed: int
    grid: list[GridEntryResponse]
    # Presente quando algum piloto do grid tem perfil ficticio nomeado.
    profiles_disclaimer: str | None = None


class AttributeOverride(BaseModel):
    driver_id: str
    pace_offset_pct: float | None = None
    consistency_factor: float | None = Field(default=None, gt=0)
    tyre_management_factor: float | None = Field(default=None, gt=0)
    aggression: float | None = Field(default=None, gt=0)
    composure: float | None = Field(default=None, gt=0)
    v_max_kmh: float | None = Field(default=None, gt=0)
    a_max_ms2: float | None = Field(default=None, gt=0)


class EditGridAttributesRequest(BaseModel):
    """Edicoes atomicas do grid atual: elenco, ordem e atributos.

    ``remove`` recebe ``driver_id``; ``add`` recebe ``pair_id`` (``piloto@equipe``),
    porque a mesma pessoa pode aparecer com mais de uma equipe no historico.
    Quem entra vai ao fim do grid. Se ``order`` vier junto, deve ser a
    permutacao do elenco resultante. Tudo e validado antes da gravacao.
    """

    overrides: list[AttributeOverride] | None = Field(
        default=None, min_length=1, max_length=40
    )
    order: list[str] | None = Field(default=None, min_length=1, max_length=40)
    add: list[str] | None = Field(default=None, min_length=1, max_length=40)
    remove: list[str] | None = Field(default=None, min_length=1, max_length=40)

    @model_validator(mode="after")
    def _require_change(self) -> EditGridAttributesRequest:
        if all(
            value is None for value in (self.overrides, self.order, self.add, self.remove)
        ):
            raise ValueError(
                "at least one of overrides, order, add or remove is required"
            )
        if self.overrides is not None:
            ids = [item.driver_id for item in self.overrides]
            if len(ids) != len(set(ids)):
                raise ValueError("duplicate driver_id in overrides")
        return self


class WeatherSegmentRequest(BaseModel):
    from_lap: int = Field(ge=1, le=200)
    to_lap: int = Field(ge=1, le=200)
    rain: Literal["dry", "light_rain", "heavy_rain"]


class IncidentMultipliersRequest(BaseModel):
    contact: float = Field(default=1.0, ge=0, le=10)
    spin: float = Field(default=1.0, ge=0, le=10)
    mechanical: float = Field(default=1.0, ge=0, le=10)


class CrashResponseRequest(BaseModel):
    red: float = Field(ge=0, le=100)
    sc: float = Field(ge=0, le=100)
    vsc: float = Field(ge=0, le=100)
    yellow: float = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _sums_to_100(self) -> CrashResponseRequest:
        if abs(self.red + self.sc + self.vsc + self.yellow - 100) > 1e-6:
            raise ValueError("crash_response must add up to 100")
        return self


class MechanicalResponseRequest(BaseModel):
    red: float = Field(ge=0, le=100)
    sc: float = Field(ge=0, le=100)
    vsc: float = Field(ge=0, le=100)
    yellow: float = Field(ge=0, le=100)
    none: float = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _sums_to_100(self) -> MechanicalResponseRequest:
        if abs(self.red + self.sc + self.vsc + self.yellow + self.none - 100) > 1e-6:
            raise ValueError("mechanical_response must add up to 100")
        return self


class RaceSetupRequest(BaseModel):
    total_laps: int = Field(ge=1, le=200)
    track_id: str | None = None
    weather: list[WeatherSegmentRequest] = Field(default_factory=list)
    tournament_seed: int | None = Field(default=None, ge=0, le=2**53 - 1)
    stage_index: int = Field(default=0, ge=0)
    incidents: IncidentMultipliersRequest | None = None
    crash_response: CrashResponseRequest | None = None
    mechanical_response: MechanicalResponseRequest | None = None

    @model_validator(mode="after")
    def _validate_weather(self) -> RaceSetupRequest:
        for segment in self.weather:
            if segment.to_lap < segment.from_lap:
                raise ValueError("weather segment: to_lap must be >= from_lap")
            if segment.to_lap > self.total_laps:
                raise ValueError("weather segment exceeds total_laps")
        return self


class RunGridRequest(BaseModel):
    setup: RaceSetupRequest


class SaveRaceRequest(BaseModel):
    # Sem ``race``, salva a corrida atual do backend; sem ``name``, o backend
    # escolhe o nome (pista e data).
    name: str | None = Field(default=None, min_length=1, max_length=120)
    race: dict | None = None


class SavedRaceMeta(BaseModel):
    id: str
    name: str
    saved_at: str
    seed: int | None = None
    track_id: str | None = None
    track_name: str | None = None
    total_laps: int | None = None
    car_count: int


class SavedRacesResponse(BaseModel):
    count: int
    saved: list[SavedRaceMeta]


class SavedTournamentStageRequest(BaseModel):
    """Uma etapa ja simulada: plano da tela, setup enviado e corrida devolvida.

    ``setup`` e validado com o mesmo schema de ``POST /catalog/grid/run`` para
    que a reexecucao reenvie exatamente um corpo aceito por essa rota.
    """

    name: str = Field(min_length=1, max_length=120)
    circuit_id: str = Field(min_length=1, max_length=40)
    plan: dict
    setup: RaceSetupRequest
    race: dict


class SaveTournamentRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    rules: dict
    tournament_seed: int | None = Field(default=None, ge=0, le=2**53 - 1)
    stages: list[SavedTournamentStageRequest] = Field(min_length=1, max_length=24)


class RenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class SavedTournamentMeta(BaseModel):
    id: str
    name: str
    saved_at: str
    stage_count: int
    circuits: list[str]
    stage_names: list[str] = []
    tournament_seed: int | None = None
    grid_seed: int
    car_count: int


class SavedTournamentsResponse(BaseModel):
    count: int
    saved: list[SavedTournamentMeta]


class HistoryRaceResponse(BaseModel):
    race_id: str
    name: str
    season: int
    round_number: int
    circuit_id: str
    race_date: str
    start_time_utc: str | None


class HistoryRacesResponse(BaseModel):
    count: int
    races: list[HistoryRaceResponse]


class HistoryBuildResponse(BaseModel):
    schema_version: int
    row_counts: dict[str, int]
    canonical_sha256: str


class HistoryBuildErrorResponse(BaseModel):
    reason: str
    message: str
    detail: str | None = None


class ChampionshipStageEntry(BaseModel):
    driver_id: str = Field(min_length=1)
    position: int = Field(ge=1)
    retired: bool = False


class ChampionshipRequest(BaseModel):
    scoring: Literal["f1", "none"] = "f1"
    tiebreak: Literal["best_average", "most_wins"] = "best_average"
    stages: list[list[ChampionshipStageEntry]] = Field(min_length=1, max_length=24)


class ChampionshipRowResponse(BaseModel):
    position: int
    driver_id: str
    points: int
    wins: int
    podiums: int
    average_position: float
    stage_positions: list[int | None]
    stage_retired: list[bool]


class ChampionshipResponse(BaseModel):
    scoring: Literal["f1", "none"]
    tiebreak: Literal["best_average", "most_wins"]
    rows: list[ChampionshipRowResponse]
