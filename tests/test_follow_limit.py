"""Carro emparelhado com sobreposicao nao pode parar em seco."""

import unittest

from f1_simulator.domain.track_space import CarSpaceState, _follow_limit_m


def _car(distance_m, speed_ms):
    return CarSpaceState(
        driver_id="c", distance_m=distance_m, lateral_m=0.0, speed_ms=speed_ms
    )


class FollowLimitTest(unittest.TestCase):
    def test_overlapping_side_by_side_car_keeps_moving(self):
        limit = _follow_limit_m(_car(100.0, 30.0), _car(100.2, 30.0), 0.2, 0.1)

        self.assertAlmostEqual(limit, 102.7)

    def test_behind_a_car_it_stops_at_the_bumper(self):
        limit = _follow_limit_m(_car(100.0, 30.0), _car(108.0, 30.0), 8.0, 0.1)

        self.assertAlmostEqual(limit, 103.0)


if __name__ == "__main__":
    unittest.main()
