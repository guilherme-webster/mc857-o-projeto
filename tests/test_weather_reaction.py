"""Nem todos trocam por chuva na mesma volta."""

import unittest

from f1_simulator.domain.random_source import SeededRandomSource
from f1_simulator.domain.strategy import (
    OPPORTUNISTIC_FRACTION_RANGE,
    WEATHER_HESITATION_AGGRESSION_SPAN,
    WEATHER_HESITATION_NOISE_WATER,
    WEATHER_REACTION_MAX_LAPS,
    HeuristicPitStrategy,
    StrategyState,
    aggression_position,
    draw_opportunistic_fraction,
    draw_weather_hesitation,
    draw_weather_reaction_laps,
)
from f1_simulator.domain.tyres import TyreSet
from f1_simulator.domain.wet_tyres import INTERMEDIATE, WET
from tests.model_support import parameters, track
from tests.test_wet_tyres import _state


class WeatherReactionTest(unittest.TestCase):
    def test_position_maps_the_aggression_range_to_zero_one(self):
        self.assertEqual(aggression_position(0.60), 0.0)
        self.assertAlmostEqual(aggression_position(1.05), 0.5)
        self.assertEqual(aggression_position(1.50), 1.0)
        self.assertEqual(aggression_position(0.1), 0.0)
        self.assertEqual(aggression_position(3.0), 1.0)
        with self.assertRaises(ValueError):
            aggression_position(-0.1)

    def test_delay_follows_aggression(self):
        # O mais cauteloso nunca espera; o mais agressivo espera o maximo; o
        # do meio fica entre as duas voltas inteiras mais proximas.
        rng = SeededRandomSource(3)

        def drawn(aggression):
            return {
                draw_weather_reaction_laps(aggression, rng, f"{aggression}:{i}")
                for i in range(60)
            }

        self.assertEqual(drawn(0.60), {0})
        self.assertEqual(drawn(1.50), {WEATHER_REACTION_MAX_LAPS})
        self.assertEqual(drawn(1.05), {1, 2})

    def test_driver_waits_before_stopping_for_rain(self):
        strategy = HeuristicPitStrategy(parameters(), track(), weather_reaction_laps=2)

        decisions = [
            strategy.decide(_state("MEDIUM", 0.8, lap=lap)).pit for lap in (20, 21, 22)
        ]

        self.assertEqual(decisions, [False, False, True])



class WeatherHesitationTest(unittest.TestCase):
    """Cada piloto troca num ponto diferente da subida (ou queda) da agua."""

    def test_aggression_dominates_the_draw(self):
        # O mais cauteloso nunca hesita mais que o mais agressivo: as faixas
        # (0 a 0,08 e 0,20 a 0,28) nao se sobrepoem.
        rng = SeededRandomSource(4)
        calm = [draw_weather_hesitation(0.6, rng, f"c:{i}") for i in range(200)]
        bold = [draw_weather_hesitation(1.5, rng, f"b:{i}") for i in range(200)]
        noise = WEATHER_HESITATION_NOISE_WATER
        span = WEATHER_HESITATION_AGGRESSION_SPAN
        self.assertTrue(all(0.0 <= v <= noise for v in calm))
        self.assertTrue(all(span <= v <= span + noise for v in bold))
        self.assertLess(max(calm), min(bold))
        # Valores editados fora da faixa de sorteio ficam nas pontas.
        self.assertLessEqual(draw_weather_hesitation(3.0, rng, "x"), span + noise)
        self.assertLessEqual(draw_weather_hesitation(0.1, rng, "y"), noise)
        with self.assertRaises(ValueError):
            draw_weather_hesitation(float("nan"), rng, "z")

    def test_hesitant_driver_keeps_slicks_a_little_longer(self):
        # Com 25% de agua o melhor e o intermediario; vista 0,20 abaixo
        # (5%), o slick ainda serve.
        eager = HeuristicPitStrategy(parameters(), track())
        hesitant = HeuristicPitStrategy(parameters(), track(), weather_hesitation=0.2)

        self.assertTrue(eager.decide(_state("MEDIUM", 0.25)).pit)
        self.assertFalse(hesitant.decide(_state("MEDIUM", 0.25)).pit)
        later = hesitant.decide(_state("MEDIUM", 0.6, lap=21))
        self.assertTrue(later.pit)
        self.assertEqual(later.compound, WET)

    def test_hesitation_also_delays_going_back_to_slicks(self):
        # Pista secando: 5% de agua ja pede slick, mas vista 0,20 acima
        # (25%) o intermediario ainda e o melhor.
        hesitant = HeuristicPitStrategy(parameters(), track(), weather_hesitation=0.2)
        self.assertFalse(hesitant.decide(_state(INTERMEDIATE, 0.05)).pit)

    def test_hesitation_also_delays_the_cost_threshold(self):
        # Intermediario com 55% de agua: o pneu de chuva ja e o melhor e a
        # perda paga a parada. Vista 0,15 abaixo (40%), o pneu de chuva ainda e
        # o melhor, mas por tao pouco que a troca nao compensa ainda.
        eager = HeuristicPitStrategy(parameters(), track())
        hesitant = HeuristicPitStrategy(parameters(), track(), weather_hesitation=0.15)
        self.assertTrue(eager.decide(_state(INTERMEDIATE, 0.55)).pit)
        self.assertFalse(hesitant.decide(_state(INTERMEDIATE, 0.55)).pit)
        self.assertTrue(hesitant.decide(_state(INTERMEDIATE, 0.75, lap=21)).pit)

    def test_most_hesitant_driver_still_switches_on_a_saturated_track(self):
        hesitant = HeuristicPitStrategy(
            parameters(),
            track(),
            weather_hesitation=WEATHER_HESITATION_AGGRESSION_SPAN
            + WEATHER_HESITATION_NOISE_WATER,
            weather_switch_bias=2.0,
        )
        self.assertTrue(hesitant.decide(_state(INTERMEDIATE, 1.0)).pit)

    def test_free_change_ignores_hesitation(self):
        hesitant = HeuristicPitStrategy(parameters(), track(), weather_hesitation=0.4)
        self.assertTrue(hesitant.decide(_state("MEDIUM", 0.25, free=True)).pit)

    def test_weather_stops_are_flagged_for_the_engine(self):
        decision = HeuristicPitStrategy(parameters(), track()).decide(
            _state("MEDIUM", 0.8)
        )
        self.assertTrue(decision.pit)
        self.assertTrue(decision.deferrable)

    def test_invalid_hesitation_is_rejected(self):
        for invalid in (-0.1, 1.5, float("nan"), True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                HeuristicPitStrategy(parameters(), track(), weather_hesitation=invalid)



class SafetyCarOpportunismTest(unittest.TestCase):
    """Cada piloto decide se aproveita o box mais barato sob SC/VSC."""

    @staticmethod
    def _vsc_state(age):
        return StrategyState(
            lap_number=20,
            total_laps=50,
            tyre=TyreSet("MEDIUM", age),
            stops_made=0,
            compounds_used=("MEDIUM",),
            neutralization="VSC",
            pit_loss_factor=0.5,
        )

    def test_draw_covers_the_range(self):
        rng = SeededRandomSource(9)
        low, high = OPPORTUNISTIC_FRACTION_RANGE
        values = [draw_opportunistic_fraction(rng, f"o:{i}") for i in range(300)]
        self.assertTrue(all(low <= v <= high for v in values))
        self.assertLess(min(values), low + 0.05)
        self.assertGreater(max(values), high - 0.05)

    def test_willing_driver_takes_the_vsc_and_reluctant_one_stays_out(self):
        # MEDIUM vive 22 voltas no modelo de teste; com 13 voltas restam 9
        # (41% da vida): aceita quem tolera 0,45, nao quem tolera 0,10. Com 15
        # voltas a regra de degradacao ja pararia os dois.
        willing = HeuristicPitStrategy(parameters(), track(), opportunistic_fraction=0.45)
        reluctant = HeuristicPitStrategy(parameters(), track(), opportunistic_fraction=0.10)
        decision = willing.decide(self._vsc_state(13))
        self.assertTrue(decision.pit)
        self.assertTrue(decision.deferrable)
        self.assertIn("Oportunidade", decision.reason)
        self.assertFalse(reluctant.decide(self._vsc_state(13)).pit)

    def test_invalid_fraction_is_rejected(self):
        for invalid in (-0.1, 1.5, float("nan"), True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                HeuristicPitStrategy(parameters(), track(), opportunistic_fraction=invalid)


if __name__ == "__main__":
    unittest.main()
