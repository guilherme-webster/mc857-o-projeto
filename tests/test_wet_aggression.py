"""Agressividade reduz a perda de ritmo so quando ha agua na pista."""

import unittest

from f1_simulator.domain.race_simulation_2d import wet_loss_ms


class WetAggressionTest(unittest.TestCase):
    def test_aggressive_driver_loses_less_in_the_wet(self):
        self.assertLess(wet_loss_ms(10000, 0.5, 1.5), 10000)
        self.assertGreater(wet_loss_ms(10000, 0.5, 0.6), 10000)
        self.assertEqual(wet_loss_ms(10000, 0.5, 1.0), 10000)

    def test_dry_track_and_gains_are_unchanged(self):
        self.assertEqual(wet_loss_ms(500, 0.0, 1.5), 500)
        self.assertEqual(wet_loss_ms(-500, 0.5, 1.5), -500)


if __name__ == "__main__":
    unittest.main()
