"""Consequências de um encontro físico; proximidade não é uma colisão.

Os limiares são hipóteses educacionais versionadas. A velocidade relevante é
a de aproximação entre os corpos, não a velocidade de um carro na pista.

Um impacto pode tirar um carro da corrida ou não ter efeito algum: até a v2
um impacto sobrevivido também deixava dano acumulado, que cortava até 15% da
velocidade máxima do carro; esse dano foi removido na v3.
Detecção geométrica e controle da trajetória pertencem ao integrador.
"""

from dataclasses import asdict, dataclass, field
from math import isfinite

from f1_simulator.domain.random_source import RandomSource


@dataclass(frozen=True, slots=True)
class ContactParameters:
    version: str = "spatial-contact-severity-assumed-v3"
    origin: str = "assumed"
    harmless_closing_ms: float = 2.0
    severe_closing_ms: float = 12.0
    max_retirement_probability: float = 0.8
    episode_clearance_m: float = 0.5

    def __post_init__(self) -> None:
        for name in ("harmless_closing_ms", "severe_closing_ms",
                     "max_retirement_probability", "episode_clearance_m"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isfinite(value) or value < 0:
                raise ValueError(f"{name} deve ser nao negativo e finito")
        if self.severe_closing_ms <= self.harmless_closing_ms:
            raise ValueError("impacto severo deve exceder o limite de toque leve")
        if self.max_retirement_probability > 1:
            raise ValueError("probabilidade de abandono deve estar em [0, 1]")

    def as_dict(self) -> dict:
        return asdict(self)


ASSUMED_CONTACT = ContactParameters()


@dataclass(slots=True)
class ContactTracker:
    """Memória por corrida: um impacto é avaliado uma vez até os corpos separarem."""

    active: set[tuple[str, str]] = field(default_factory=set)
    counts: dict[tuple[str, str], int] = field(default_factory=dict)

    def enter(self, pair: tuple[str, str]) -> int | None:
        if pair in self.active:
            return None
        self.active.add(pair)
        self.counts[pair] = self.counts.get(pair, 0) + 1
        return self.counts[pair]

    def retain(self, nearby: set[tuple[str, str]]) -> None:
        self.active.intersection_update(nearby)


@dataclass(frozen=True, slots=True)
class ContactConsequence:
    """``kind``: ``touch`` (toque leve), ``impact`` (impacto sem abandono) ou
    ``retirement`` (um dos carros sai). Ate a v2 o impacto sobrevivido se
    chamava ``damage``; corridas salvas antes da v3 ainda trazem esse nome."""

    kind: str
    retirement_probability: float
    retires: bool


def contact_consequence(
    closing_speed_ms: float,
    aggression: float,
    rng: RandomSource | None,
    label: str,
    parameters: ContactParameters = ASSUMED_CONTACT,
    *,
    risk_multiplier: float = 1.0,
) -> ContactConsequence:
    """Uma avaliação por episódio; toque leve nunca retira um carro.

    A agressividade modula a gravidade probabilística dentro de limites, sem
    transformar proximidade ou contato estacionário em abandono inevitável.
    A ausência de RNG permite executar a geometria sem acidentes sorteados.

    ``risk_multiplier`` escala a chance de um impacto real virar abandono
    (limitada a 1): o motor 2D passa ``wet_tyres.contact_multiplier(agua)``,
    o mesmo "contato x (1 + agua)" do #120. O toque leve nao muda; com 1,0
    (padrao) a regra e a de sempre.
    """
    if not isfinite(closing_speed_ms) or closing_speed_ms < 0:
        raise ValueError("velocidade de aproximacao invalida")
    if not isfinite(aggression) or aggression < 0:
        raise ValueError("agressividade invalida")
    if isinstance(risk_multiplier, bool) or not isfinite(risk_multiplier) or risk_multiplier < 0:
        raise ValueError("multiplicador de risco invalido")
    excess = max(0.0, closing_speed_ms - parameters.harmless_closing_ms)
    if excess == 0:
        return ContactConsequence("touch", 0.0, False)
    severity = min(1.0, excess / (parameters.severe_closing_ms - parameters.harmless_closing_ms))
    probability = min(parameters.max_retirement_probability,
                      parameters.max_retirement_probability * severity**2 * min(2.0, aggression))
    probability = min(1.0, probability * risk_multiplier)
    retires = rng is not None and rng.uniform01(label) < probability
    return ContactConsequence("retirement" if retires else "impact", probability, retires)
