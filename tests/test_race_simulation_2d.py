"""Ponta a ponta do motor 2D (``simulate_2d_race``) na geometria real reduzida.

Roda corridas curtas (poucos carros e voltas) no circuito do fixture
``trotman_v128_tracks_2025``, sem rede. As corridas custosas sao simuladas uma
vez em ``setUpClass`` e compartilhadas; os testes so leem os resultados. As
invariantes vivem em ``tests/race_invariants.py`` para os testes de regressao
dos bugs #140 e #141 as reusarem.
"""

import json
import unittest
from unittest.mock import patch

from f1_simulator.domain import race_simulation_2d as engine
from f1_simulator.domain.race_simulation_2d import simulate_2d_race
from f1_simulator.domain.random_source import SeededRandomSource
from f1_simulator.domain.track_condition import LiveTrackCondition
from f1_simulator.domain.weather import RainLevel, WeatherState
from tests.model_support import parameters, track
from tests.race_invariants import (
    assert_classification_invariants,
    assert_effect_moves_only_with_stops,
    assert_fuel_never_increases,
    assert_history_invariants,
    assert_same_race,
    driver_ids,
    entrants,
    fuel_plan,
    real_geometry,
    stop_laps,
)

CARS = 4
PLAIN_LAPS = 5
LONG_LAPS = 12
# Probabilidade alta de falha mecanica por volta para forcar abandonos em
# poucas voltas; so este cenario usa, e a semente e fixa.
HAZARD = 0.25


class RaceSimulation2DTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.geometry = real_geometry()
        cls.entries = entrants(CARS)
        cls.ids = driver_ids(cls.entries)
        cls.model = parameters()
        cls.plain = cls.run_plain(seed=1)
        cls.plain_again = cls.run_plain(seed=1)
        cls.other_seed = cls.run_plain(seed=2)
        cls.retirements = cls.run_plain(seed=3, mechanical_hazard_per_lap=HAZARD)
        cls.retirements_again = cls.run_plain(
            seed=3, mechanical_hazard_per_lap=HAZARD
        )
        cls.progress: list[tuple[int, int]] = []
        cls.long = cls.run_long(on_progress=lambda *a: cls.progress.append(a))
        cls.fuel_only = simulate_2d_race(
            cls.entries,
            cls.geometry,
            total_laps=PLAIN_LAPS,
            rng=SeededRandomSource(1),
            fuel=fuel_plan(cls.geometry),
        )

    @classmethod
    def run_plain(cls, *, seed, **kwargs):
        return simulate_2d_race(
            cls.entries,
            cls.geometry,
            total_laps=PLAIN_LAPS,
            rng=SeededRandomSource(seed),
            **kwargs,
        )

    @classmethod
    def run_long(cls, **kwargs):
        """Pneu, pit stop (heuristico) e combustivel ligados, corrida mais longa."""

        return simulate_2d_race(
            cls.entries,
            cls.geometry,
            total_laps=LONG_LAPS,
            rng=SeededRandomSource(1),
            compounds={c.name: c for c in cls.model.compounds},
            track_params=track(),
            model_parameters=cls.model,
            fuel=fuel_plan(cls.geometry),
            **kwargs,
        )

    def test_contact_rate_is_disclosed_as_assumed_and_versioned(self):
        contact = self.plain["assumptions"][0]["side_contact"]
        self.assertEqual(contact["origin"], "assumed")
        self.assertEqual(contact["parameter_version"], "spatial-contact-severity-assumed-v3")
        self.assertEqual(contact["risk_basis"], "one_consequence_per_physical_episode")
        self.assertEqual(contact["harmless_closing_ms"], 2.0)
        self.assertNotIn("base_rate_per_second", contact)

    # --- reprodutibilidade -------------------------------------------------

    def test_same_seed_and_inputs_give_identical_outputs(self):
        assert_same_race(self, self.plain, self.plain_again)
        assert_same_race(self, self.retirements, self.retirements_again)
        json.dumps(self.plain, allow_nan=False)

    def test_different_seeds_give_different_results(self):
        # Sem aleatoriedade explicita a corrida nao depende da semente; a falha
        # mecanica sorteada por volta e o que a torna observavel.
        other = self.run_plain(seed=4, mechanical_hazard_per_lap=HAZARD)
        self.assertNotEqual(
            (self.retirements["history"], self.retirements["classification"]),
            (other["history"], other["classification"]),
        )

    # --- invariantes -------------------------------------------------------

    def test_classification_and_history_invariants(self):
        for name, result, laps in (
            ("plain", self.plain, PLAIN_LAPS),
            ("other_seed", self.other_seed, PLAIN_LAPS),
            ("retirements", self.retirements, PLAIN_LAPS),
            ("long", self.long, LONG_LAPS),
        ):
            with self.subTest(race=name):
                self.assertEqual(result["total_laps"], laps)
                assert_classification_invariants(self, result, self.ids, laps)
                assert_history_invariants(self, result, self.ids, laps)

    def test_clean_race_has_everybody_finish(self):
        rows = self.plain["classification"]
        self.assertTrue(all(row["status"] == "RUNNING" for row in rows))
        self.assertEqual({row["laps_completed"] for row in rows}, {PLAIN_LAPS})

    def test_retirement_has_cause_and_lap(self):
        retired = [
            row
            for row in self.retirements["classification"]
            if row["status"] == "RETIRED"
        ]
        self.assertTrue(retired, "a semente de teste deve produzir abandonos")
        for row in retired:
            self.assertEqual(row["retirement_cause"], "MECHANICAL")
            self.assertLess(row["laps_completed"], PLAIN_LAPS)
        # O abandono aparece no history a partir de uma volta e nao some.
        for row in retired:
            statuses = [
                next(r for r in e["cars"] if r["driver_id"] == row["driver_id"])[
                    "status"
                ]
                for e in self.retirements["history"]
            ]
            first = statuses.index("RETIRED")
            self.assertEqual(statuses[first:], ["RETIRED"] * (len(statuses) - first))

    # --- instante do abandono (ADR 0017) -------------------------------------

    def assert_stops_inside_the_lap(self, result, cause):
        """Cada abandono de ``cause`` para no meio da volta seguinte a creditada.

        Regressao: o sorteio por volta tirava o carro so ao cruzar a linha, e a
        trajetoria registrava a volta inteira com ele correndo (e ultrapassando).
        """

        lap_length = result["track_space_2d"]["lap_length_m"]
        retired = [
            row
            for row in result["classification"]
            if row["status"] == "RETIRED" and row["retirement_cause"] == cause
        ]
        self.assertTrue(retired, "a semente de teste deve produzir abandonos")
        for row in retired:
            with self.subTest(driver=row["driver_id"]):
                last = result["trajectories_2d"][row["driver_id"]][-1]
                t_ms, distance_m, speed_kmh = last[0], last[1], last[3]
                done = row["laps_completed"]
                # Para depois da ultima linha creditada e antes da proxima.
                self.assertGreater(distance_m, done * lap_length + 1.0)
                self.assertLess(distance_m, (done + 1) * lap_length - 1.0)
                self.assertEqual(speed_kmh, 0.0)
                # O tempo do abandonado e o instante real em que parou.
                self.assertAlmostEqual(row["total_time_ms"], t_ms, delta=0.1)

    def test_mechanical_retirement_stops_the_car_inside_the_lap(self):
        self.assert_stops_inside_the_lap(self.retirements, "MECHANICAL")

    def test_wet_crash_stops_the_car_inside_the_lap(self):
        # Base de risco exagerada so neste teste, para forcar batidas na chuva
        # em poucas voltas com a semente fixa.
        live = LiveTrackCondition(
            [RainLevel.HEAVY] * PLAIN_LAPS,
            initial_weather=WeatherState(90.0, 1.0),
        )
        with patch.object(engine, "ASSUMED_WEATHER_CRASH_BASE_PER_LAP", 0.05):
            result = self.run_plain(seed=3, live_track=live)
        # Rodada na chuva tem causa propria, distinta do contato entre carros.
        self.assert_stops_inside_the_lap(result, "WEATHER")
        assert_classification_invariants(self, result, self.ids, PLAIN_LAPS)
        assert_history_invariants(self, result, self.ids, PLAIN_LAPS)

    def test_retirement_point_rule_is_disclosed_as_heuristic(self):
        rule = self.plain["assumptions"][0]["retirement_point"]
        self.assertEqual(rule["origin"], "heuristic")
        self.assertEqual(rule["parameter_version"], "retirement-point-v1")

    # --- efeitos opcionais -------------------------------------------------

    def test_without_model_track_and_compounds_there_are_no_stops(self):
        for result in (self.plain, self.fuel_only):
            self.assertEqual(result["pit_stop_events"], [])
            self.assertFalse(result["assumptions"][0]["pit_active"])
            self.assertTrue(
                all(row["stops_made"] == 0 for row in result["classification"])
            )
        # Parametros parciais (sem model_parameters) tambem nao abrem boxes.
        partial = simulate_2d_race(
            self.entries[:2],
            self.geometry,
            total_laps=3,
            rng=SeededRandomSource(1),
            compounds={c.name: c for c in self.model.compounds},
            track_params=track(),
        )
        self.assertEqual(partial["pit_stop_events"], [])

    def test_long_race_with_all_parameters_makes_a_stop(self):
        self.assertTrue(self.long["assumptions"][0]["pit_active"])
        self.assertTrue(self.long["pit_stop_events"])
        self.assertTrue(
            any(row["stops_made"] >= 1 for row in self.long["classification"])
        )
        for did in self.ids:
            self.assertTrue(stop_laps(self.long, did), did)

    def test_fuel_mass_only_decreases_without_refuelling(self):
        for result in (self.long, self.fuel_only):
            for did in self.ids:
                assert_fuel_never_increases(self, result, did)
        for result in (self.long, self.fuel_only):
            for did in self.ids:
                rows = [
                    next(r for r in e["cars"] if r["driver_id"] == did)["fuel_kg"]
                    for e in result["history"]
                ]
                self.assertEqual(rows, sorted(rows, reverse=True))
                self.assertLess(rows[-1], rows[0])

    def test_speed_effect_of_fuel_moves_only_one_way_without_stops(self):
        for did in self.ids:
            assert_effect_moves_only_with_stops(
                self, self.long, did, "fuel_ms", direction="nonincreasing"
            )

    def test_fuel_share_decreases_when_other_effects_are_absent(self):
        for did in self.ids:
            laps = self.fuel_only["speed_breakdown"]["cars"][did]["laps"]
            rows = [row for _, row in sorted(laps.items(), key=lambda item: int(item[0]))]
            shares = [row["delta_shares"]["fuel"] for row in rows]
            self.assertGreater(shares[0], shares[-1])
            for before, after in zip(shares, shares[1:]):
                self.assertLessEqual(after, before + 1e-6, did)

    def test_speed_effect_of_tyre_wear_only_grows_between_stops(self):
        for did in self.ids:
            assert_effect_moves_only_with_stops(
                self, self.long, did, "tyre_ms", direction="nondecreasing"
            )

    # --- progresso ---------------------------------------------------------

    def test_on_progress_is_called_once_per_lap_in_order(self):
        self.assertEqual(
            self.progress, [(lap, LONG_LAPS) for lap in range(1, LONG_LAPS + 1)]
        )


class NoLapPaceNoiseTest(unittest.TestCase):
    """O motor 2D nao sorteia mais ruido de ritmo por volta.

    Ate esta versao cada carro sorteava um desvio por volta com o residuo
    calibrado de ``model-v1.json`` (issue #139). Ele foi removido: com os
    mesmos atributos, a volta so muda por pneu, combustivel, clima, controle
    de prova e disputa.
    """

    @classmethod
    def setUpClass(cls):
        entry = entrants(1)[0]
        cls.race = simulate_2d_race(
            [entry],
            real_geometry(),
            total_laps=3,
            rng=SeededRandomSource(5),
            model_parameters=parameters(),
            race_control=None,
        )

    def test_breakdown_has_no_noise_slice(self):
        for data in self.race["speed_breakdown"]["cars"]["d1"]["laps"].values():
            self.assertNotIn("noise_ms", data)
            self.assertNotIn("noise", data["delta_shares"])

    def test_noise_is_not_declared_as_an_assumption(self):
        kinds = {item["kind"] for item in self.race["assumptions"]}
        self.assertNotIn("lap_pace_noise_2d", kinds)

    def test_contact_damage_is_not_reported(self):
        self.assertNotIn("contact_damage_by_driver", self.race)


if __name__ == "__main__":
    unittest.main()
