"""Safety car em pista: acionamento imediato, fila e relargada."""

import unittest
from unittest.mock import patch

from f1_simulator.domain import race_simulation_2d
from f1_simulator.domain.race_control import (
    GREEN,
    HEURISTIC_RACE_CONTROL,
    SC,
    Incident,
    RaceControlState,
    respond,
)
from f1_simulator.domain.random_source import SeededRandomSource
from f1_simulator.domain.safety_car import COLLECTING, LEADING, SafetyCar
from f1_simulator.domain.track_space import CarSpaceState
from frontend.arcade.race_control_feed import RaceControlFeed, safety_car_position
from tests.geometry_support import fixture_geometry
from tests.race_invariants import entrants


class ImmediateResponseTest(unittest.TestCase):
    def test_weaker_incident_does_not_consume_the_active_neutralization(self):
        active = RaceControlState(
            status=SC, laps_remaining=3, cause=Incident(1, "contact", ("a",))
        )
        state, _ = respond(
            active,
            [Incident(2, "mechanical", ("b",))],
            SeededRandomSource(1),
            HEURISTIC_RACE_CONTROL,
            2,
        )
        self.assertEqual(state, active)


class SafetyCarQueueTest(unittest.TestCase):
    def test_cars_between_it_and_the_leader_are_waved_by(self):
        safety_car = SafetyCar(1000.0, lambda distance: 80.0, exit_ring_m=500.0)
        safety_car.deploy()
        leader = CarSpaceState("a", distance_m=1350.0)
        backmarker = CarSpaceState("b", distance_m=450.0)
        cars = [leader, backmarker]
        safety_car.advance(cars, 0.1, 5000.0)
        self.assertGreater(safety_car.distance_m, 500.0)
        self.assertEqual(safety_car.phase, COLLECTING)
        self.assertEqual(
            safety_car.target_speed_ms(backmarker, 60.0, cars, 5000.0), 60.0
        )
        # Passado o retardatario, o lider fica logo atras e e guiado.
        backmarker.distance_m = 560.0
        leader.distance_m = 1450.0
        safety_car.advance(cars, 0.1, 5000.0)
        self.assertEqual(safety_car.phase, LEADING)

    def test_it_drives_the_pit_lane_before_joining_the_track(self):
        safety_car = SafetyCar(
            1000.0,
            lambda distance: 80.0,
            exit_ring_m=500.0,
            pit_length_m=100.0,
            pit_service_m=40.0,
            pit_speed_ms=20.0,
        )
        safety_car.deploy()
        car = CarSpaceState("a", distance_m=100.0)
        self.assertEqual(safety_car.pit_distance_m, 40.0)
        for _ in range(31):
            safety_car.advance([car], 0.1, 5000.0)
        self.assertIsNone(safety_car.pit_distance_m)
        # O ultimo passo ja pode andar um pouco na pista.
        self.assertAlmostEqual(safety_car.distance_m, 500.0, delta=3.0)

    def test_position_interpolates_across_the_line_and_in_the_pits(self):
        series = [[0.0, 990.0, None], [1000.0, 10.0, None], [2000.0, None, 5.0],
                  [3000.0, None, 25.0], [4000.0, None, None]]
        self.assertEqual(safety_car_position(series, 500.0, 1000.0), (0.0, None, 0.0))
        self.assertEqual(
            safety_car_position(series, 2500.0, 1000.0), (None, 15.0, 0.0)
        )
        self.assertIsNone(safety_car_position(series, 4500.0, 1000.0))

    def test_position_interpolates_the_lateral(self):
        series = [[0.0, 100.0, None, 0.0], [1000.0, 200.0, None, -4.0]]
        ring, pit, lateral = safety_car_position(series, 250.0, 1000.0)
        self.assertAlmostEqual(ring, 125.0)
        self.assertIsNone(pit)
        self.assertAlmostEqual(lateral, -1.0)

    def test_status_follows_the_instant_of_the_change(self):
        feed = RaceControlFeed(
            {
                "race_control_timeline": [
                    {"time_ms": 5000, "status": "SC"},
                    {"time_ms": 9000, "status": "GREEN", "restart_lap": True},
                ]
            },
            {},
        )
        self.assertIsNone(feed.status_at(1, 4000))
        self.assertEqual(feed.status_at(1, 5000).status, "SC")
        self.assertTrue(feed.status_at(1, 9000).restart)


class SafetyCarPitSideTest(unittest.TestCase):
    """Entra e sai dos boxes pela faixa dos pilotos, sem salto lateral."""

    @staticmethod
    def _car(**overrides):
        values = dict(
            exit_ring_m=500.0,
            entry_ring_m=300.0,
            pit_length_m=100.0,
            pit_service_m=40.0,
            pit_speed_ms=20.0,
            pit_lateral_m=-4.0,
            pit_approach_m=200.0,
            pit_exit_merge_m=120.0,
            lateral_speed_ms=lambda speed: 3.0,
        )
        values.update(overrides)
        return SafetyCar(1000.0, lambda distance: 40.0, **values)

    def test_it_moves_to_the_pit_side_before_the_entry(self):
        safety_car = self._car()
        safety_car.deploy()
        safety_car.pit_distance_m = None
        safety_car.phase = LEADING
        safety_car.distance_m = 0.0
        safety_car.call_in()
        car = CarSpaceState("a", distance_m=-30.0)
        laterals = {}
        while safety_car.pit_distance_m is None:
            safety_car.advance([car], 0.1, 50000.0)
            laterals[safety_car.distance_m] = safety_car.lateral_m
        # Longe da entrada, no eixo; nos metros finais, colado no lado dos boxes.
        self.assertEqual(
            max(abs(v) for d, v in laterals.items() if d < 300.0 - 200.0), 0.0
        )
        self.assertAlmostEqual(safety_car.lateral_m, -4.0)
        # Rampa gradual: nenhum passo mais largo que a velocidade lateral.
        values = list(laterals.values())
        self.assertTrue(
            all(abs(b - a) <= 0.3 + 1e-9 for a, b in zip(values, values[1:]))
        )

    def test_it_leaves_the_pits_on_the_pit_side_then_returns_to_the_middle(self):
        safety_car = self._car()
        safety_car.deploy()
        car = CarSpaceState("a", distance_m=100.0)
        while safety_car.pit_distance_m is not None:
            safety_car.advance([car], 0.1, 50000.0)
        self.assertAlmostEqual(safety_car.lateral_m, -4.0, delta=0.3)
        start = safety_car.distance_m
        while safety_car.distance_m < start + 100.0:
            safety_car.advance([car], 0.1, 50000.0)
        self.assertAlmostEqual(safety_car.lateral_m, -4.0)
        while safety_car.distance_m < start + 250.0:
            safety_car.advance([car], 0.1, 50000.0)
        self.assertEqual(safety_car.lateral_m, 0.0)

    def test_without_lateral_speed_the_lane_changes_at_once(self):
        safety_car = self._car(lateral_speed_ms=None)
        safety_car.deploy()
        car = CarSpaceState("a", distance_m=100.0)
        while safety_car.pit_distance_m is not None:
            safety_car.advance([car], 0.1, 50000.0)
        start = safety_car.distance_m
        while safety_car.distance_m < start + 150.0:
            safety_car.advance([car], 0.1, 50000.0)
        self.assertEqual(safety_car.lateral_m, 0.0)


class SafetyCarRaceTest(unittest.TestCase):
    def test_race_deploys_the_car_and_restarts_after_it_returns(self):
        real = race_simulation_2d.step

        def forced(state, incidents, rng, params, lap):
            if lap == 1:
                cause = Incident(1, "contact", ("test",))
                return RaceControlState(status=SC, laps_remaining=2, cause=cause), []
            return real(state, incidents, rng, params, lap)

        with patch.object(race_simulation_2d, "step", forced):
            race = race_simulation_2d.simulate_2d_race(
                entrants(6),
                fixture_geometry(),
                total_laps=8,
                rng=SeededRandomSource(1),
                dt_s=0.2,
                mechanical_hazard_per_lap=0.0,
            )
        timeline = race["race_control_timeline"]
        deployed = next(item for item in timeline if item["status"] == SC)
        restart = next(item for item in timeline if item["restart_lap"])
        self.assertEqual(restart["status"], GREEN)
        on_track = [t for t, ring, *_ in race["safety_car_2d"] if ring is not None]
        self.assertGreaterEqual(on_track[0], deployed["time_ms"])
        self.assertLess(on_track[-1], restart["time_ms"])


if __name__ == "__main__":
    unittest.main()
