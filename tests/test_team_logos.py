"""Titulos e filtro de logos de equipes, sem rede."""

from __future__ import annotations

import unittest

from frontend.arcade.team_logos import looks_like_logo, page_title


class TeamLogosTest(unittest.TestCase):
    def test_engine_suffix_and_aliases(self) -> None:
        self.assertEqual(page_title("Cooper-Climax"), "Cooper Car Company")
        self.assertEqual(page_title("Ferrari"), "Scuderia Ferrari")
        self.assertEqual(page_title("Minardi"), "Minardi")

    def test_car_photos_are_not_logos(self) -> None:
        self.assertTrue(looks_like_logo("Scuderia_Ferrari_HP_logo_24.svg"))
        self.assertFalse(looks_like_logo("Scarab_16.jpg"))


if __name__ == "__main__":
    unittest.main()
