"""Bandeira vermelha: fila nos boxes, troca livre, volta de SC e relargada."""

import unittest
from unittest.mock import patch

from f1_simulator.domain import race_simulation_2d
from f1_simulator.domain.pit_lane import build_pit_lane
from f1_simulator.domain.race_control import RED, Incident, RaceControlState
from f1_simulator.domain.random_source import SeededRandomSource
from f1_simulator.domain.red_flag import ASSUMED_RED_FLAG, RedFlagProcedure
from f1_simulator.domain.speed_dynamics import CarPhysics
from f1_simulator.domain.track_space import (
    CarSpaceState,
    build_track_space,
    integrate_field,
)
from frontend.arcade.race_control_feed import RaceControlFeed
from tests.model_support import parameters, track
from tests.race_invariants import entrants, fuel_plan, real_geometry

LAPS = 12


class RedFlagRaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        calls = []

        def red_once(state, incidents, rng, params, lap):
            if calls:
                return state, ()
            calls.append(lap)
            cause = Incident(lap, "mechanical", ("test",))
            return RaceControlState(status=RED, laps_remaining=1, cause=cause), ()

        model = parameters()
        geometry = real_geometry()
        with patch.object(race_simulation_2d, "respond", red_once):
            cls.race = race_simulation_2d.simulate_2d_race(
                entrants(8),
                geometry,
                total_laps=LAPS,
                rng=SeededRandomSource(3),
                compounds={c.name: c for c in model.compounds},
                track_params=track(),
                model_parameters=model,
                fuel=fuel_plan(geometry),
                mechanical_hazard_per_lap=0.05,
            )
        cls.times = {}
        for item in cls.race["race_control_events"]:
            cls.times.setdefault(item["type"], item["time_ms"])

    def _order_at(self, t_ms):
        distances = {}
        for did, series in self.race["trajectories_2d"].items():
            past = [point for point in series if point[0] <= t_ms]
            if past and series[-1][0] > t_ms:
                distances[did] = past[-1]
        return distances

    def test_sequence_stops_in_pits_and_restarts_from_the_grid(self):
        stopped = self.times["red_flag_stopped"]
        formation = self.times["red_flag_formation"]
        green = self.times["red_flag_green"]
        self.assertAlmostEqual(
            (formation - stopped) / 1000, ASSUMED_RED_FLAG.suspension_s, delta=1.0
        )
        # Todos parados no pit lane durante a suspensao.
        parked = self._order_at(formation - 1000)
        self.assertGreater(len(parked), 1)
        for point in parked.values():
            self.assertIsNotNone(point[4])
            self.assertEqual(point[3], 0.0)
        # No instante do verde estao na pista, parados.
        for point in self._order_at(green - 400).values():
            self.assertIsNone(point[4])
            self.assertLess(point[3], 5.0)

    def test_order_is_kept_through_the_stoppage(self):
        orders = []
        for t_ms in (self.times["red_flag_stopped"], self.times["red_flag_green"] - 400):
            field = self._order_at(t_ms)
            orders.append(sorted(field, key=lambda did: -field[did][1]))
        self.assertEqual(orders[0], [d for d in orders[0] if d in orders[1]])
        self.assertEqual(orders[0], orders[1])

    def test_safety_car_waits_for_the_leader(self):
        formation = self.times["red_flag_formation"]
        lap = self.race["track_space_2d"]["lap_length_m"]
        gaps = []
        for t_ms, ring, *_ in self.race["safety_car_2d"]:
            if ring is None or not formation < t_ms < self.times["red_flag_green"]:
                continue
            leader = max(point[1] for point in self._order_at(t_ms).values())
            gap = (ring - leader) % lap
            if gap < lap / 2:
                gaps.append(gap)
        self.assertTrue(gaps)
        self.assertLess(max(gaps), 100.0)

    def test_race_finishes_and_feed_describes_the_stoppage(self):
        running = [
            c for c in self.race["classification"] if c["status"] != "RETIRED"
        ]
        self.assertTrue(running)
        texts = [e.text for e in RaceControlFeed(self.race, {})._entries]
        self.assertIn("Relargada do grid", texts)


class RedFlagUnlappingTest(unittest.TestCase):
    def test_lapped_car_recovers_one_lap_and_stays_behind(self):
        geometry = real_geometry()
        space = build_track_space(geometry)
        path = build_pit_lane(
            geometry, lateral_offset_m=space.width_m / 2 + 3.0, lateral_side=1
        )
        lap = path.lap_length_m
        cars = [
            CarSpaceState("a", distance_m=lap + 100.0),
            CarSpaceState("b", distance_m=lap + 60.0),
            CarSpaceState("c", distance_m=20.0),
        ]
        events = []
        procedure = RedFlagProcedure(
            path,
            80.0 / 3.6,
            [(0.0, -2.0), (8.0, 2.0), (16.0, -2.0)],
            12 * lap,
            events.append,
        )
        self.assertTrue(procedure.start(cars))
        physics = {car.driver_id: CarPhysics() for car in cars}
        at_green = {}

        def watch(sample):
            if events and events[-1] == "green" and not at_green:
                at_green.update({c.driver_id: c.distance_m for c in sample.cars})

        integrate_field(
            cars,
            space,
            physics,
            total_laps=12,
            dt_s=0.2,
            pit_lane=path,
            red_flag=procedure,
            on_sample=watch,
        )
        self.assertEqual(
            events, ["stopped", "unlapping", "formation", "grid", "green"]
        )
        # Mesma ordem, agora com menos de uma volta entre lider e ultimo.
        self.assertGreater(at_green["a"], at_green["b"])
        self.assertGreater(at_green["b"], at_green["c"])
        self.assertLess(at_green["a"] - at_green["c"], 50.0)


if __name__ == "__main__":
    unittest.main()
