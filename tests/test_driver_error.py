"""Erro de pilotagem: frequencia e efeito dos atributos e do slider."""

import unittest
from types import SimpleNamespace

from f1_simulator.domain.driver_error import DriverErrors


class _Always:
    def uniform01(self, label):
        return 0.0


class DriverErrorsTest(unittest.TestCase):
    def test_probability_follows_aggression_composure_and_risk(self):
        errors = DriverErrors({"calm": 1.2}, {"hot": 1.4})

        self.assertGreater(errors.probability("hot", 1.0), errors.probability("x", 1.0))
        self.assertLess(errors.probability("calm", 1.0), errors.probability("x", 1.0))
        self.assertEqual(errors.probability("x", 0.0), 0.0)
        self.assertGreater(errors.probability("x", 2.0), errors.probability("x", 1.0))

    def test_only_a_close_dispute_can_start_an_error(self):
        errors = DriverErrors()
        car = SimpleNamespace(driver_id="a", distance_m=1000.0, lateral_m=0.0)
        front = SimpleNamespace(driver_id="b", lateral_m=0.0)

        errors.consider(car, front, 30.0, _Always(), 1.0, 0.0)
        self.assertIsNone(errors.victim_of("a"))
        errors.consider(car, front, 5.0, _Always(), 1.0, 0.0)
        self.assertEqual(errors.victim_of("a"), "b")
        self.assertTrue(errors.expired("a", 10.0))


if __name__ == "__main__":
    unittest.main()
