"""Bandeira amarela: reducao e sem ultrapassagem so no trecho do incidente."""

import unittest
from dataclasses import replace

from f1_simulator.domain.race_control import HEURISTIC_RACE_CONTROL
from f1_simulator.domain.race_simulation_2d import simulate_2d_race
from f1_simulator.domain.random_source import SeededRandomSource
from f1_simulator.domain.speed_dynamics import CarPhysics
from f1_simulator.domain.track_space import (
    CarSpaceState,
    build_track_space,
    integrate_field,
)
from f1_simulator.domain.yellow_flag import YellowZones
from tests.race_invariants import entrants, real_geometry


class YellowZoneTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        geometry = real_geometry()
        cls.space = build_track_space(geometry)
        cls.lap = cls.space.lap_length_m

    def _run(self, zones, breakdown=None):
        # "b" larga logo atras e e bem mais rapido que "a".
        cars = [
            CarSpaceState("a", distance_m=1000.0, speed_scale=0.7),
            CarSpaceState("b", distance_m=985.0, lateral_m=2.0),
        ]
        for car in cars:
            car.speed_breakdown = breakdown
        samples = integrate_field(
            cars,
            self.space,
            {"a": CarPhysics(), "b": CarPhysics()},
            total_laps=1,
            dt_s=0.2,
            yellow_zones=zones,
        )
        return [{c.driver_id: c for c in s.cars} for s in samples]

    def test_slower_inside_and_no_pass(self):
        zones = YellowZones(self.lap)
        # Zona de 1100 m a 1450 m.
        zones.add(1350.0)
        free = self._run(None)
        yellow = self._run(zones)

        def top(samples):
            return max(
                s["b"].speed_ms for s in samples if 1200 <= s["b"].distance_m <= 1400
            )

        self.assertLess(top(yellow), 0.8 * top(free))
        entry = next(s for s in yellow if s["a"].distance_m >= 1100)
        for s in yellow:
            if 1100 <= s["a"].distance_m <= 1450:
                self.assertEqual(
                    s["a"].distance_m > s["b"].distance_m,
                    entry["a"].distance_m > entry["b"].distance_m,
                )

    def test_zone_loss_is_reported_as_race_control(self):
        zones = YellowZones(self.lap)
        zones.add(1350.0)
        breakdown = {"speed_scale": 1.0, "delta_shares": {"race_control": 0.0}}
        samples = self._run(zones, breakdown)
        car = next(s["b"] for s in samples if 1200 <= s["b"].distance_m <= 1400)

        self.assertLessEqual(car.speed_breakdown["speed_scale"], 0.7)
        self.assertGreaterEqual(
            car.speed_breakdown["delta_shares"]["race_control"], 0.3
        )

    def test_zone_wraps_around_the_line(self):
        zones = YellowZones(1000.0)
        zones.add(50.0)
        self.assertTrue(zones.inside(900.0))
        self.assertTrue(zones.inside(1120.0))
        self.assertFalse(zones.inside(500.0))
        zones.clear()
        self.assertFalse(zones.inside(900.0))


class YellowRaceTest(unittest.TestCase):
    def test_race_publishes_the_zone_while_the_flag_is_out(self):
        only_yellow = replace(
            HEURISTIC_RACE_CONTROL,
            crash_red_probability=0.0,
            crash_sc_probability=0.0,
            crash_vsc_probability=0.0,
            crash_yellow_probability=1.0,
            mechanical_no_intervention_probability=0.0,
            mechanical_yellow_probability=1.0,
            mechanical_vsc_probability=0.0,
        )
        result = simulate_2d_race(
            entrants(6),
            real_geometry(),
            total_laps=8,
            rng=SeededRandomSource(1),
            mechanical_hazard_per_lap=0.05,
            race_control=only_yellow,
        )

        zone = result["yellow_zones"][0]
        self.assertEqual(zone["length_m"], 350.0)
        self.assertGreater(zone["end_ms"], zone["start_ms"])


if __name__ == "__main__":
    unittest.main()
