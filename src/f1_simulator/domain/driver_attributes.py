"""Atributos ficticios e versionados que modulam o comportamento dos pilotos."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from typing import Literal

FieldSource = Literal["generated", "preset", "manual"]

PARAMETER_VERSION = "assumed-driver-attributes-v4"

_RATIONALE = (
    "Atributos assumidos e nao calibrados. A versao v2 acrescentou agressividade "
    "e firmeza sob pressao para modular disputas; a v3 deu a todos a mesma faixa "
    "de ritmo; a v4 removeu o arquetipo e o fator de consistencia e sorteia cada "
    "atributo de forma independente numa faixa unica. As faixas e os valores sao "
    "heuristicos e ficticios, nunca medicoes de pessoas reais."
)

_RANGES_RATIONALE = (
    "Faixas heuristicamente escolhidas, uniao das faixas dos antigos arquetipos "
    "(v3); 1.0 e neutro nos fatores multiplicativos."
)

ATTRIBUTE_FIELDS = (
    "pace_offset_pct",
    "tyre_management_factor",
    "aggression",
    "composure",
)

CAR_ATTRIBUTE_FIELDS = (
    "v_max_kmh",
    "a_max_ms2",
)

#: Faixas de desempenho base de motor/carro (min, max)
V_MAX_RANGE_KMH: tuple[float, float] = (334.0, 342.0)
A_MAX_RANGE_MS2: tuple[float, float] = (13.7, 14.5)

#: Tabela de referência de pacotes de desempenho base (v_max_kmh, a_max_ms2)
BASE_CAR_PERFORMANCE_TABLE: tuple[tuple[float, float], ...] = (
    (342.0, 14.5),  # Alto
    (338.0, 14.1),  # Médio (-1.2% / -2.8%)
    (334.0, 13.7),  # Base (-2.3% / -5.5%)
)


@dataclass(frozen=True, slots=True)
class AttributeRanges:
    """Faixas versionadas, ``(min, max)``, de onde cada atributo e sorteado.

    Cada campo e sorteado de forma uniforme e independente dos demais: nao ha
    perfil (arquetipo) que acople, por exemplo, agressividade alta a pneu pior.
    ``aggression`` multiplica a pressao e o risco de contato do atacante;
    ``composure`` atua na velocidade de curva, nos erros e na chuva. Ambos sao
    fatores adimensionais estritamente positivos e usam 1.0 como valor neutro.
    """

    pace_offset_pct: tuple[float, float]
    tyre_management_factor: tuple[float, float]
    aggression: tuple[float, float]
    composure: tuple[float, float]
    source_kind: Literal["heuristic"] = "heuristic"
    parameter_version: str = PARAMETER_VERSION
    rationale: str = _RANGES_RATIONALE

    def __post_init__(self) -> None:
        for field in ATTRIBUTE_FIELDS:
            low, high = getattr(self, field)
            if any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                for value in (low, high)
            ):
                raise ValueError(f"{field} range must be finite numbers")
            if low > high:
                raise ValueError(f"{field} range low must not exceed high")
        for field in ("tyre_management_factor", "aggression", "composure"):
            low, _ = getattr(self, field)
            if low <= 0:
                raise ValueError(f"{field} must stay positive")
        if self.source_kind != "heuristic":
            raise ValueError("source_kind deve ser 'heuristic'")
        if (
            not isinstance(self.parameter_version, str)
            or not self.parameter_version.strip()
        ):
            raise ValueError("parameter_version deve ser texto nao vazio")
        if not isinstance(self.rationale, str) or not self.rationale.strip():
            raise ValueError("rationale deve ser texto nao vazio")


@dataclass(frozen=True, slots=True)
class DriverAttributes:
    """Atributos assumidos de um piloto, com origem auditavel por campo.

    Os valores nao descrevem pessoas reais. ``sources`` distingue sorteio,
    preset ficticio nomeado e edicao manual, nesta ordem de precedencia.
    """

    driver_id: str
    pace_offset_pct: float
    tyre_management_factor: float
    aggression: float
    composure: float
    sources: Mapping[str, FieldSource]
    source_kind: Literal["assumed"] = "assumed"
    parameter_version: str = PARAMETER_VERSION
    rationale: str = _RATIONALE
    v_max_kmh: float | None = None
    a_max_ms2: float | None = None

    def __post_init__(self) -> None:
        if not self.driver_id:
            raise ValueError("driver_id is required")
        for field in ATTRIBUTE_FIELDS:
            value = getattr(self, field)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
            ):
                raise ValueError(f"{field} must be a finite number")
        if any(
            getattr(self, field) <= 0
            for field in ("tyre_management_factor", "aggression", "composure")
        ):
            raise ValueError("factors must be strictly positive")
        for field in ("v_max_kmh", "a_max_ms2"):
            value = getattr(self, field)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{field} must be a positive finite number")
        if not set(ATTRIBUTE_FIELDS).issubset(self.sources):
            raise ValueError("sources must cover every attribute field")
        if any(
            origin not in ("generated", "preset", "manual")
            for origin in self.sources.values()
        ):
            raise ValueError("source deve ser 'generated', 'preset' ou 'manual'")
        if self.source_kind != "assumed":
            raise ValueError("source_kind deve ser 'assumed'")
        if (
            not isinstance(self.parameter_version, str)
            or not self.parameter_version.strip()
        ):
            raise ValueError("parameter_version deve ser texto nao vazio")
        if not isinstance(self.rationale, str) or not self.rationale.strip():
            raise ValueError("rationale deve ser texto nao vazio")


#: Faixas unicas da v4. Ate a v3 cada arquetipo (agressivo, equilibrado,
#: conservador) tinha faixas proprias que acoplavam os atributos: o agressivo
#: freava mais tarde, mas gastava mais pneu e errava mais. Como o rotulo em si
#: quase nao tinha efeito (so +/-1 volta na parada) e o fator de consistencia
#: so espalhava o ruido de media zero (cerca de 1-3 s numa corrida inteira),
#: ambos foram removidos. Cada faixa abaixo e a uniao das tres faixas da v3,
#: de modo que os perfis nomeados de ``configs/drivers/perfis-ficticios.json``
#: continuam validos. Sem o acoplamento, o balanceamento muda: um piloto pode
#: sortear agressividade alta e boa gestao de pneu ao mesmo tempo.
ASSUMED_ATTRIBUTE_RANGES = AttributeRanges(
    pace_offset_pct=(-0.60, 0.40),
    tyre_management_factor=(0.65, 1.45),
    aggression=(0.60, 1.50),
    composure=(0.85, 1.30),
)
