"""Janela de temperatura e aquecimento dos pneus (issue #120, hipoteses).

O motor nao modela a temperatura da borracha: usa a temperatura do asfalto
(``LiveTrackCondition.track_temp_c``) como indicador do regime do pneu.

- **Janela por composto slick.** Cada slick opera inteiro numa faixa de
  temperatura do asfalto (``windows_c``). Fora dela perde aderencia
  proporcional a distancia ate a faixa (com teto) e, acima dela, desgasta
  mais (superaquecimento). O MEDIUM cobre 25-45 C, que inclui todas as
  temperaturas da tabela de circuitos (27-42 C): a largada padrao (MEDIUM,
  pista seca) nao muda. Intermediario e chuva nao tem janela aqui; o
  superaquecimento deles em pista secando continua em ``wet_tyres``.
- **Aquecimento.** Um jogo novo montado nos boxes sai abaixo da temperatura
  de trabalho: um deficit de aderencia que cai exponencialmente com a
  distancia percorrida e e maior com o asfalto mais frio (a chuva esfria a
  pista, entao a pista molhada aquece pior). A largada nao paga, porque a
  volta de apresentacao aquece os pneus.

Os valores sao escolhidos, nao medidos: o projeto nao tem serie de
temperatura de pneu nem de pista com proveniencia. A analise de pneus de 2024
(``docs/analise-pneus-2024.md``) nao recomendou uma penalidade universal de
aquecimento; o modelo entra para avaliacao, com efeito visivel em separado em
``speed_breakdown`` (``tyre_temperature_ms``), e pode ser desligado passando
``tyre_temperature=None`` ao motor 2D.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, isfinite
from typing import Literal


def _non_negative(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value < 0:
        raise ValueError(f"{name} deve ser finito e nao negativo")


@dataclass(frozen=True, slots=True)
class TyreTemperatureParameters:
    """Hipoteses da janela de temperatura e do aquecimento dos pneus.

    ``windows_c``: (composto, minimo, maximo) da temperatura do asfalto, em C,
    em que o slick tem aderencia plena. Fora dela, cada grau custa
    ``grip_loss_per_degree`` de aderencia relativa, ate ``max_grip_loss``;
    acima do maximo, o desgaste por distancia cresce
    ``hot_wear_per_degree`` por grau, ate ``max_hot_wear_factor``.

    Aquecimento: logo apos a troca o pneu tem ``warmup_grip_deficit`` menos
    aderencia com o asfalto a ``warmup_reference_temp_c``; cada grau abaixo
    disso aumenta o deficit em ``warmup_cold_gain_per_degree`` (fracao do
    deficit base), e o deficit cai como ``exp(-distancia / warmup_distance_m)``.
    """

    windows_c: tuple[tuple[str, float, float], ...] = (
        ("SOFT", 20.0, 38.0),
        ("MEDIUM", 25.0, 45.0),
        ("HARD", 30.0, 55.0),
    )
    grip_loss_per_degree: float = 0.002
    max_grip_loss: float = 0.03
    hot_wear_per_degree: float = 0.03
    max_hot_wear_factor: float = 1.5
    warmup_grip_deficit: float = 0.03
    warmup_distance_m: float = 1500.0
    warmup_reference_temp_c: float = 35.0
    warmup_cold_gain_per_degree: float = 0.03
    source_kind: Literal["assumed"] = "assumed"
    parameter_version: str = "assumed-tyre-temperature-v1"
    rationale: str = (
        "Hipoteses de ordem de grandeza, nao calibradas. Fora da janela um "
        "slick perde ate 3% de aderencia (~2% do tempo de volta) e desgasta "
        "ate 1,5x; o aquecimento apos a troca custa ~0,35-0,4 s com o asfalto "
        "a 27-28 C (medido no motor 2D em Spa e Bahrein) e mais com a pista "
        "fria ou molhada. Sem dados de temperatura com "
        "proveniencia; entra para avaliacao (issue #120)."
    )

    def __post_init__(self) -> None:
        names = [name for name, _, _ in self.windows_c]
        if len(names) != len(set(names)):
            raise ValueError("compostos repetidos em windows_c")
        for name, low, high in self.windows_c:
            if not (isfinite(low) and isfinite(high)) or low >= high:
                raise ValueError(f"janela invalida para {name}")
        for name in (
            "grip_loss_per_degree",
            "max_grip_loss",
            "hot_wear_per_degree",
            "warmup_grip_deficit",
            "warmup_cold_gain_per_degree",
        ):
            _non_negative(name, getattr(self, name))
        if self.max_grip_loss >= 1 or self.warmup_grip_deficit >= 1:
            raise ValueError("perdas de aderencia devem ser menores que 1")
        if not isfinite(self.max_hot_wear_factor) or self.max_hot_wear_factor < 1:
            raise ValueError("max_hot_wear_factor deve ser >= 1")
        if not isfinite(self.warmup_distance_m) or self.warmup_distance_m <= 0:
            raise ValueError("warmup_distance_m deve ser positivo")
        if not isfinite(self.warmup_reference_temp_c):
            raise ValueError("warmup_reference_temp_c deve ser finito")
        if not self.parameter_version.strip() or not self.rationale.strip():
            raise ValueError("parameter_version e rationale sao obrigatorios")

    def window(self, compound: str) -> tuple[float, float] | None:
        """Faixa (minimo, maximo) do composto, ou ``None`` se nao tiver janela."""

        for name, low, high in self.windows_c:
            if name == compound:
                return low, high
        return None

    def as_dict(self) -> dict:
        return {
            "windows_c": {name: [low, high] for name, low, high in self.windows_c},
            "grip_loss_per_degree": self.grip_loss_per_degree,
            "max_grip_loss": self.max_grip_loss,
            "hot_wear_per_degree": self.hot_wear_per_degree,
            "max_hot_wear_factor": self.max_hot_wear_factor,
            "warmup_grip_deficit": self.warmup_grip_deficit,
            "warmup_distance_m": self.warmup_distance_m,
            "warmup_reference_temp_c": self.warmup_reference_temp_c,
            "warmup_cold_gain_per_degree": self.warmup_cold_gain_per_degree,
            "source_kind": self.source_kind,
            "parameter_version": self.parameter_version,
            "rationale": self.rationale,
        }


ASSUMED_TYRE_TEMPERATURE = TyreTemperatureParameters()


def window_grip_factor(
    compound: str,
    track_temp_c: float,
    parameters: TyreTemperatureParameters = ASSUMED_TYRE_TEMPERATURE,
) -> float:
    """Aderencia relativa do composto a esta temperatura (1 dentro da janela)."""

    window = parameters.window(compound)
    if window is None:
        return 1.0
    low, high = window
    outside = max(0.0, low - track_temp_c, track_temp_c - high)
    return 1.0 - min(parameters.max_grip_loss, parameters.grip_loss_per_degree * outside)


def hot_wear_factor(
    compound: str,
    track_temp_c: float,
    parameters: TyreTemperatureParameters = ASSUMED_TYRE_TEMPERATURE,
) -> float:
    """Multiplicador do desgaste por distancia acima da janela (1 dentro dela)."""

    window = parameters.window(compound)
    if window is None:
        return 1.0
    above = max(0.0, track_temp_c - window[1])
    return min(parameters.max_hot_wear_factor, 1.0 + parameters.hot_wear_per_degree * above)


def warmup_grip_factor(
    distance_since_fit_m: float,
    track_temp_c: float,
    parameters: TyreTemperatureParameters = ASSUMED_TYRE_TEMPERATURE,
) -> float:
    """Aderencia relativa de um jogo novo apos ``distance_since_fit_m`` metros.

    O deficit residual abaixo de 1e-5 vira 1,0 exato, para que o motor deixe de
    cobrar (e de registrar) um efeito que ja nao existe.
    """

    cold = max(0.0, parameters.warmup_reference_temp_c - track_temp_c)
    deficit = parameters.warmup_grip_deficit * (
        1.0 + parameters.warmup_cold_gain_per_degree * cold
    )
    remaining = deficit * exp(-max(0.0, distance_since_fit_m) / parameters.warmup_distance_m)
    if remaining < 1e-5:
        return 1.0
    return 1.0 - min(0.5, remaining)
