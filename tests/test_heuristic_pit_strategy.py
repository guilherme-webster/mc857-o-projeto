from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError, replace

from f1_simulator.domain.model_parameters import CompoundParameters
from f1_simulator.domain.strategy import (
    DEFAULT_HEURISTIC_PIT_PARAMETERS,
    HeuristicPitParameters,
    HeuristicPitStrategy,
    NoStopStrategy,
    PlannedStopStrategy,
    SpatialPitPlanningParameters,
    StrategyState,
    TyreLifeStrategy,
)
from f1_simulator.domain.tyres import TyreSet, tyre_penalty_ms
from tests.model_support import parameters, track


def tyre_parameters():
    """Modelo pequeno com contas inteiras para tornar os limiares auditaveis."""

    return parameters(
        compounds=(
            CompoundParameters("SOFT", 0.0, 0.0, 0.0, 5),
            CompoundParameters("MEDIUM", 0.0, 100.0, 0.0, 10),
            CompoundParameters("HARD", 200.0, 20.0, 0.0, 30),
        ),
        reference_compound="MEDIUM",
    )


def heuristics(**overrides) -> HeuristicPitParameters:
    """Altere uma hipotese sem omitir sua origem, versao ou justificativa."""

    return replace(DEFAULT_HEURISTIC_PIT_PARAMETERS, **overrides)


def state(
    *,
    lap_number: int,
    total_laps: int,
    age_laps: int,
    neutralization: str | None = None,
    pit_loss_factor: float = 1.0,
    compounds_used: tuple[str, ...] = ("MEDIUM",),
    free_tyre_change: bool = False,
) -> StrategyState:
    return StrategyState(
        lap_number=lap_number,
        total_laps=total_laps,
        tyre=TyreSet("MEDIUM", age_laps),
        stops_made=0,
        neutralization=neutralization,
        pit_loss_factor=pit_loss_factor,
        compounds_used=compounds_used,
        free_tyre_change=free_tyre_change,
    )


class EconomicRuleTest(unittest.TestCase):
    def test_pits_only_when_known_saving_exceeds_margin(self) -> None:
        model = tyre_parameters()
        circuit = track(pit_loss_ms=500.0, tyre_severity=1.0)
        race_state = state(lap_number=1, total_laps=5, age_laps=4)
        medium = model.compound("MEDIUM")
        soft = model.compound("SOFT")

        # Continuar: 400 + 500 + 600 + 700 + 800 = 3.000 ms.
        continue_cost_ms = sum(
            tyre_penalty_ms(TyreSet("MEDIUM", age), medium, circuit)
            for age in range(4, 9)
        )
        # Parar: volta de entrada (400), boxes (500) e quatro voltas de SOFT
        # sem degradacao neste fixture = 900 ms. Economia exata: 2.100 ms.
        stop_cost_ms = (
            tyre_penalty_ms(TyreSet("MEDIUM", 4), medium, circuit)
            + circuit.pit_loss_ms
            + sum(
                tyre_penalty_ms(TyreSet("SOFT", age), soft, circuit)
                for age in range(4)
            )
        )
        self.assertEqual(continue_cost_ms, 3_000.0)
        self.assertEqual(stop_cost_ms, 900.0)

        below_saving = HeuristicPitStrategy(
            model,
            circuit,
            heuristics(decision_margin_ms=2_099.0),
        )
        equal_to_saving = HeuristicPitStrategy(
            model,
            circuit,
            heuristics(decision_margin_ms=2_100.0),
        )

        self.assertEqual(below_saving.decide(race_state).compound, "SOFT")
        self.assertFalse(equal_to_saving.decide(race_state).pit)

    def test_tyre_management_factor_anticipates_or_delays_stop(self) -> None:
        model = tyre_parameters()
        circuit = track(pit_loss_ms=500.0)
        assumptions = heuristics(decision_margin_ms=700.0)
        race_state = state(lap_number=1, total_laps=5, age_laps=0)

        preserves_tyres = HeuristicPitStrategy(
            model,
            circuit,
            assumptions,
            tyre_management_factor=0.5,
        )
        neutral = HeuristicPitStrategy(model, circuit, assumptions)
        wears_tyres = HeuristicPitStrategy(
            model,
            circuit,
            assumptions,
            tyre_management_factor=2.0,
        )

        self.assertFalse(preserves_tyres.decide(race_state).pit)
        self.assertFalse(neutral.decide(race_state).pit)
        self.assertTrue(wears_tyres.decide(race_state).pit)


class SpecialOpportunityTest(unittest.TestCase):
    def test_low_remaining_life_pits_under_neutralization_not_green(self) -> None:
        model = tyre_parameters()
        circuit = track(pit_loss_ms=20_000.0)
        assumptions = heuristics(decision_margin_ms=100_000.0)
        strategy = HeuristicPitStrategy(model, circuit, assumptions)

        green = state(lap_number=5, total_laps=20, age_laps=8)
        self.assertFalse(strategy.decide(green).pit)

        for neutralization, factor in (("SC", 0.5), ("VSC", 0.7)):
            with self.subTest(neutralization=neutralization):
                neutralized = state(
                    lap_number=5,
                    total_laps=20,
                    age_laps=8,
                    neutralization=neutralization,
                    pit_loss_factor=factor,
                )
                self.assertTrue(strategy.decide(neutralized).pit)

    def test_free_tyre_change_ignores_pit_loss_when_useful(self) -> None:
        model = tyre_parameters()
        circuit = track(pit_loss_ms=20_000.0)
        strategy = HeuristicPitStrategy(
            model,
            circuit,
            heuristics(decision_margin_ms=0.0),
        )
        common = dict(lap_number=10, total_laps=20, age_laps=8)

        self.assertFalse(strategy.decide(state(**common)).pit)
        free = strategy.decide(state(**common, free_tyre_change=True))
        self.assertTrue(free.pit)
        self.assertEqual(free.compound, "HARD")


class RaceRuleTest(unittest.TestCase):
    def test_blocks_final_laps_except_extreme_overlife(self) -> None:
        model = tyre_parameters()
        strategy = HeuristicPitStrategy(
            model,
            track(pit_loss_ms=500.0),
            heuristics(decision_margin_ms=0.0, final_laps_without_pit=3),
        )

        self.assertFalse(
            strategy.decide(
                state(
                    lap_number=18,
                    total_laps=20,
                    age_laps=9,
                    compounds_used=("MEDIUM", "SOFT"),
                )
            ).pit
        )
        self.assertTrue(
            strategy.decide(
                state(
                    lap_number=18,
                    total_laps=20,
                    age_laps=14,
                    compounds_used=("MEDIUM", "SOFT"),
                )
            ).pit
        )
        self.assertFalse(
            strategy.decide(
                state(lap_number=20, total_laps=20, age_laps=30)
            ).pit
        )

    def test_forces_second_compound_before_final_no_pit_window(self) -> None:
        model = tyre_parameters()
        strategy = HeuristicPitStrategy(
            model,
            track(pit_loss_ms=20_000.0),
            heuristics(
                decision_margin_ms=1_000_000.0,
                final_laps_without_pit=3,
            ),
        )

        forced = strategy.decide(
            state(
                lap_number=17,
                total_laps=20,
                age_laps=0,
                compounds_used=(),
            )
        )
        self.assertTrue(forced.pit)
        self.assertEqual(forced.compound, "SOFT")
        self.assertFalse(
            strategy.decide(
                state(
                    lap_number=17,
                    total_laps=20,
                    age_laps=0,
                    compounds_used=("MEDIUM", "SOFT"),
                )
            ).pit
        )

    def test_selects_hard_for_long_horizon_and_soft_for_sprint(self) -> None:
        model = tyre_parameters()
        strategy = HeuristicPitStrategy(
            model,
            track(pit_loss_ms=20_000.0),
            heuristics(decision_margin_ms=0.0),
        )

        long_horizon = strategy.decide(
            state(
                lap_number=5,
                total_laps=30,
                age_laps=8,
                free_tyre_change=True,
            )
        )
        sprint = strategy.decide(
            state(
                lap_number=26,
                total_laps=30,
                age_laps=8,
                free_tyre_change=True,
            )
        )
        self.assertEqual(long_horizon.compound, "HARD")
        self.assertEqual(sprint.compound, "SOFT")


class VariationAndCompatibilityTest(unittest.TestCase):
    def test_heuristic_parameters_are_frozen_slotted_and_traceable(self) -> None:
        assumptions = DEFAULT_HEURISTIC_PIT_PARAMETERS

        self.assertEqual(assumptions.origin, "heuristic")
        self.assertEqual(assumptions.parameter_version, "heuristic-pit-v1")
        self.assertTrue(assumptions.rationale)
        self.assertFalse(hasattr(assumptions, "__dict__"))
        with self.assertRaises(FrozenInstanceError):
            setattr(assumptions, "decision_margin_ms", 0.0)

    def test_offset_is_deterministic_and_moves_decision_window(self) -> None:
        model = tyre_parameters()
        circuit = track(pit_loss_ms=500.0)
        assumptions = heuristics(
            decision_margin_ms=700.0,
            driver_variation_amplitude_laps=1,
        )

        neutral = HeuristicPitStrategy(model, circuit, assumptions)
        anticipates = HeuristicPitStrategy(
            model, circuit, assumptions, offset_laps=-1
        )
        delays = HeuristicPitStrategy(
            model, circuit, assumptions, offset_laps=1
        )

        young = state(lap_number=1, total_laps=5, age_laps=0)
        older = state(lap_number=1, total_laps=5, age_laps=1)
        self.assertFalse(neutral.decide(young).pit)
        self.assertTrue(anticipates.decide(young).pit)
        self.assertTrue(neutral.decide(older).pit)
        self.assertFalse(delays.decide(older).pit)
        self.assertEqual(anticipates.decide(young), anticipates.decide(young))

    def test_offset_must_fit_declared_draw_amplitude(self) -> None:
        with self.assertRaises(ValueError):
            HeuristicPitStrategy(
                tyre_parameters(),
                track(),
                heuristics(driver_variation_amplitude_laps=1),
                offset_laps=2,
            )

    def test_existing_strategies_keep_their_decisions(self) -> None:
        model = tyre_parameters()
        young = state(lap_number=10, total_laps=40, age_laps=5)
        planned_lap = state(lap_number=20, total_laps=40, age_laps=20)
        old = state(lap_number=30, total_laps=40, age_laps=10)

        self.assertFalse(NoStopStrategy().decide(old).pit)
        planned = PlannedStopStrategy(1, ("HARD",))
        self.assertFalse(planned.decide(young).pit)
        self.assertEqual(planned.decide(planned_lap).compound, "HARD")
        tyre_life = TyreLifeStrategy(model, "HARD")
        self.assertFalse(tyre_life.decide(young).pit)
        self.assertTrue(tyre_life.decide(old).pit)


def interlagos_like():
    """Compostos do ``model-v1`` e a pista de Interlagos (perda e severidade).

    Valores reais em vez de contas inteiras: o agrupamento so aparece com a
    vida tipica, o ritmo e a perda de boxes nas proporcoes da corrida.
    """

    model = parameters(
        compounds=(
            CompoundParameters("SOFT", -450.0, 49.345, 0.0, 14),
            CompoundParameters("MEDIUM", 0.0, 30.841, 0.0, 22),
            CompoundParameters("HARD", 450.0, 18.505, 0.0, 37),
        ),
        reference_compound="MEDIUM",
    )
    return model, track(pit_loss_ms=22_346.5, tyre_severity=1.356)


def hard_state(*, lap_number: int, age_laps: int, total_laps: int = 71) -> StrategyState:
    """Segundo stint de HARD, com a regra de dois compostos ja cumprida."""

    return StrategyState(
        lap_number=lap_number,
        total_laps=total_laps,
        tyre=TyreSet("HARD", age_laps),
        stops_made=1,
        neutralization=None,
        pit_loss_factor=1.0,
        compounds_used=("MEDIUM", "HARD"),
        free_tyre_change=False,
    )


class CostCompoundChoiceTest(unittest.TestCase):
    """Abordagem B: o composto da parada sai do custo, nao do degrau da vida."""

    def first_stop(self, choice: str, age_at_lap_30: int) -> tuple[int, str]:
        model, circuit = interlagos_like()
        strategy = HeuristicPitStrategy(model, circuit, compound_choice=choice)
        for lap in range(30, 72):
            decision = strategy.decide(
                hard_state(lap_number=lap, age_laps=age_at_lap_30 + lap - 30)
            )
            if decision.pit:
                return lap, decision.compound
        self.fail(f"{choice}: HARD de {age_at_lap_30} voltas nao parou")

    def test_cost_choice_spreads_stops_that_the_threshold_synchronises(self) -> None:
        ages = range(13, 20)

        # Degrau: com 22 voltas pela frente o MEDIUM passa a cobrir o resto e
        # o ganho de parar salta ~6 s para todos; sete HARD de idades
        # diferentes param juntos na volta 49.
        threshold = [self.first_stop("threshold", age) for age in ages]
        self.assertEqual(threshold, [(49, "MEDIUM")] * 7)

        # Custo: o ganho cresce aos poucos e quem tem o pneu mais velho cruza
        # a margem antes. O MEDIUM ja e escolhido alem da vida tipica (ate 27
        # voltas pela frente), pagando a fracao de parada futura.
        cost = [self.first_stop("cost", age) for age in ages]
        self.assertEqual([lap for lap, _ in cost], [49, 48, 47, 46, 46, 45, 44])
        self.assertEqual({compound for _, compound in cost}, {"MEDIUM"})

    def test_cost_choice_takes_medium_past_its_life_only_when_cheaper(self) -> None:
        model, circuit = interlagos_like()
        threshold = HeuristicPitStrategy(model, circuit)
        cost = HeuristicPitStrategy(model, circuit, compound_choice="cost")

        # 25 voltas pela frente: o degrau exige HARD (o MEDIUM vive 22); pelo
        # custo, 3 voltas alem da vida (3/22 de parada) ainda valem os 0,45 s
        # por volta do MEDIUM.
        at_25 = hard_state(lap_number=46, age_laps=40)
        self.assertEqual(threshold.decide(at_25).compound, "HARD")
        self.assertEqual(cost.decide(at_25).compound, "MEDIUM")

        # 31 voltas pela frente: 9 alem da vida ja custam mais que o ritmo.
        at_31 = hard_state(lap_number=40, age_laps=40)
        self.assertEqual(cost.decide(at_31).compound, "HARD")

    def test_compound_choice_is_validated_and_only_the_2d_uses_cost(self) -> None:
        model, circuit = interlagos_like()
        with self.assertRaises(ValueError):
            HeuristicPitStrategy(model, circuit, compound_choice="step")
        with self.assertRaises(ValueError):
            SpatialPitPlanningParameters(compound_choice="step")

        # O motor por volta constroi a estrategia sem o argumento: degrau.
        default = HeuristicPitStrategy(model, circuit)
        self.assertEqual(
            default.decide(hard_state(lap_number=46, age_laps=40)).compound, "HARD"
        )
        planning = SpatialPitPlanningParameters()
        self.assertEqual(planning.compound_choice, "cost")
        self.assertEqual(planning.parameter_version, "spatial-pit-planning-v3")


def medium_state(*, lap_number: int, wear_rate: float) -> StrategyState:
    """Primeiro stint de MEDIUM num carro que acumula ``wear_rate`` por volta."""

    age_laps = lap_number - 1
    return StrategyState(
        lap_number=lap_number,
        total_laps=71,
        tyre=TyreSet("MEDIUM", age_laps),
        stops_made=0,
        neutralization=None,
        pit_loss_factor=1.0,
        compounds_used=("MEDIUM",),
        free_tyre_change=False,
        tyre_wear_laps=wear_rate * age_laps,
    )


class WearRateTest(unittest.TestCase):
    """A gestao entra uma vez: no desgaste acumulado e no ritmo projetado."""

    def first_stop(self, wear_rate: float, **strategy_kwargs) -> tuple[int, float]:
        model, circuit = interlagos_like()
        strategy = HeuristicPitStrategy(
            model,
            circuit,
            compulsory_wear_target_laps=SpatialPitPlanningParameters().wear_target(71),
            compound_choice="cost",
            **strategy_kwargs,
        )
        for lap in range(1, 72):
            state = medium_state(lap_number=lap, wear_rate=wear_rate)
            if strategy.decide(state).pit:
                return lap, state.tyre_wear_laps
        self.fail(f"carro com ritmo {wear_rate} nao parou")

    def test_each_car_stops_near_the_typical_life_at_its_own_rate(self) -> None:
        # Com o ritmo proprio, o MEDIUM (vida 22) sai com 18 a 22 voltas de
        # desgaste em qualquer carro; a volta da parada segue o ritmo.
        laps = {}
        for rate in (0.8, 1.0, 1.3):
            lap, wear = self.first_stop(rate, tyre_wear_rate=rate)
            laps[rate] = lap
            self.assertGreaterEqual(wear, 18.0)
            self.assertLessEqual(wear, 22.0)
        self.assertEqual(laps, {0.8: 26, 1.0: 19, 1.3: 17})

    def test_reapplying_management_to_accumulated_wear_misjudges_the_tyre(self) -> None:
        # Regressao (14d525c): com a gestao de novo na degradacao, quem gasta
        # pneu parava com o MEDIUM pela metade e quem poupa o esticava alem
        # da vida tipica.
        aggressive_lap, aggressive_wear = self.first_stop(1.3, tyre_management_factor=1.3)
        gentle_lap, gentle_wear = self.first_stop(0.8, tyre_management_factor=0.8)
        self.assertEqual((aggressive_lap, gentle_lap), (11, 32))
        self.assertLess(aggressive_wear, 14.0)
        self.assertGreater(gentle_wear, 24.0)

    def test_wear_rate_is_validated(self) -> None:
        model, circuit = interlagos_like()
        for rate in (0, -1.0, float("nan"), True):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                HeuristicPitStrategy(model, circuit, tyre_wear_rate=rate)


if __name__ == "__main__":
    unittest.main()
