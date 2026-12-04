"""Na tela, carro parado no box sai da faixa de passagem."""

import unittest

from frontend.arcade.track_view import _pit_bay_weight


class PitBayTest(unittest.TestCase):
    def test_only_a_slow_car_at_the_service_point_moves_into_the_bay(self):
        self.assertEqual(_pit_bay_weight(200.0, 200.0, 0.0), 1.0)
        self.assertEqual(_pit_bay_weight(200.0, 200.0, 70.0), 0.0)
        self.assertEqual(_pit_bay_weight(300.0, 200.0, 0.0), 0.0)


if __name__ == "__main__":
    unittest.main()
