"""Toda pista com largura cadastrada tem o arquivo da bandeira no repositorio."""

import unittest

from f1_simulator.domain.track_widths import _WIDTHS_M
from frontend.arcade.country_flags import CIRCUIT_COUNTRIES, flag_for


class CountryFlagsTest(unittest.TestCase):
    def test_every_known_circuit_has_a_flag_file(self):
        self.assertLessEqual(set(_WIDTHS_M), set(CIRCUIT_COUNTRIES))
        for circuit_id in CIRCUIT_COUNTRIES:
            path, width = flag_for(circuit_id, 20)
            self.assertTrue(path.is_file())
            self.assertGreater(width, 20)

    def test_unknown_circuit_has_no_flag(self):
        self.assertIsNone(flag_for("circuit:0", 20))


if __name__ == "__main__":
    unittest.main()
