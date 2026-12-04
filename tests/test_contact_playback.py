"""Contatos aparecem no registro no instante certo e nao deixam dano."""

import unittest

from frontend.arcade.race_control_feed import RaceControlFeed
from frontend.arcade.speed_breakdown import SpeedBreakdownReader


class ContactPlaybackTest(unittest.TestCase):
    def test_light_touch_is_hidden_and_impact_appears_at_its_timestamp(self):
        feed = RaceControlFeed({"contact_events_2d": [
            {"lap": 1, "time_ms": 500, "driver_ids": ["a", "b"], "kind": "touch"},
            {"lap": 1, "time_ms": 1000, "driver_ids": ["a", "b"], "kind": "impact"},
        ]}, {"a": "A", "b": "B"})
        self.assertEqual(feed.entries_through(0, 999), [])
        self.assertEqual([e.text for e in feed.entries_through(0, 1000)],
                         ["Contato: A x B"])

    def test_races_saved_with_damage_keep_their_label(self):
        feed = RaceControlFeed({"contact_events_2d": [
            {"lap": 1, "time_ms": 1000, "driver_ids": ["a", "b"], "kind": "damage"},
        ]}, {"a": "A", "b": "B"})
        self.assertEqual([e.text for e in feed.entries_through(0, 1000)],
                         ["Contato com dano: A x B"])

    def test_old_damage_fields_no_longer_slow_the_breakdown(self):
        # Corridas salvas antes da v3 do contato trazem ``damage_by_driver``;
        # a decomposicao o ignora e nao cria fatia de dano.
        race = {
            "speed_breakdown": {"cars": {"a": {"v_max_kmh": 360,
                "laps": {"1": {"speed_scale": 1.0, "delta_shares": {}}}}}},
            "contact_model": {"maximum_speed_loss": 0.15},
            "contact_events_2d": [{"time_ms": 1000, "damage_by_driver": {"a": 0.4}}],
        }
        after = SpeedBreakdownReader(race).at("a", distance_m=0, speed_kmh=360, lap=1, t_ms=1000)
        self.assertNotIn("damage", after.penalties)
        self.assertAlmostEqual(after.transient, 0)
        self.assertAlmostEqual(after.effective + after.corner + after.transient
                               + sum(after.penalties.values()), 1)


if __name__ == "__main__":
    unittest.main()
