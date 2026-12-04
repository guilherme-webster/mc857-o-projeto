"""Modo ao vivo do RacePlayback (Opcao A): construir sem history, estender com
fatias de trajetoria e preencher com o resultado completo no lugar.

As invariantes: (1) da para construir so com trajetoria parcial e total_laps,
sem levantar erro; (2) ``extend_live`` anexa pontos e ``live_edge_ms`` acompanha
a menor borda; (3) ``build_full_cars`` + ``apply_full_cars`` encerram o modo ao
vivo e habilitam a classificacao, no mesmo objeto.
"""

from __future__ import annotations

import unittest

from frontend.arcade.race_playback import RacePlayback


def _point(t_ms, dist, lat=0.0, speed=200.0):
    return [t_ms, dist, lat, speed, None]


class LivePlaybackTest(unittest.TestCase):
    def test_builds_live_without_history(self):
        race = {
            "total_laps": 3,
            "track_space_2d": {"lap_length_m": 1000.0},
            "trajectories_2d": {
                "a": [_point(0, 0), _point(1000, 200)],
                "b": [_point(0, 0), _point(1000, 150)],
            },
        }
        playback = RacePlayback(race, live=True)
        self.assertTrue(playback.is_live)
        self.assertEqual({c.driver_id for c in playback.cars}, {"a", "b"})
        # Posicao vem da trajetoria; progresso, da distancia/lap_length.
        self.assertAlmostEqual(playback.car("a").spatial_at(1000).distance_m, 200.0)

    def test_requires_history_when_not_live(self):
        race = {"total_laps": 3, "trajectories_2d": {"a": [_point(0, 0)]}}
        with self.assertRaises(ValueError):
            RacePlayback(race, live=False)

    def test_extend_live_appends_and_tracks_edge(self):
        race = {
            "total_laps": 3,
            "track_space_2d": {"lap_length_m": 1000.0},
            "trajectories_2d": {
                "a": [_point(0, 0), _point(1000, 200)],
                "b": [_point(0, 0), _point(1000, 150)],
            },
        }
        playback = RacePlayback(race, live=True)
        # Borda = MAIOR ultimo instante entre os carros: e ate onde o calculo
        # chegou. Um carro que terminou/abandonou cedo (ultimo-t menor) nao deve
        # travar a borda; o relogio acompanha o pelotao mais avancado.
        self.assertEqual(playback.live_edge_ms, 1000)
        playback.extend_live({"a": [_point(2000, 400)]})
        # 'a' avancou ate 2000; a borda segue o mais avancado, nao o atrasado.
        self.assertEqual(playback.live_edge_ms, 2000)
        playback.extend_live({"b": [_point(2000, 300)]})
        self.assertEqual(playback.live_edge_ms, 2000)
        self.assertAlmostEqual(playback.car("a").spatial_at(2000).distance_m, 400.0)

    def test_full_cars_end_live_and_enable_standings(self):
        race_live = {
            "total_laps": 1,
            "track_space_2d": {"lap_length_m": 1000.0},
            "trajectories_2d": {
                "a": [_point(0, 0), _point(1000, 1000)],
                "b": [_point(0, 0), _point(1000, 900)],
            },
        }
        playback = RacePlayback(race_live, live=True)
        self.assertTrue(playback.is_live)

        full = {
            "total_laps": 1,
            "track_space_2d": {"lap_length_m": 1000.0},
            "trajectories_2d": race_live["trajectories_2d"],
            "history": [
                {
                    "lap": 1,
                    "cars": [
                        {
                            "driver_id": "a",
                            "name": "A",
                            "laps_completed": 1,
                            "total_time_ms": 60000.0,
                            "status": "RUNNING",
                            "compound": "MEDIUM",
                            "tyre_age_laps": 1,
                            "tyre_wear_laps": 0.0,
                            "stops_made": 0,
                        },
                        {
                            "driver_id": "b",
                            "name": "B",
                            "laps_completed": 1,
                            "total_time_ms": 61000.0,
                            "status": "RUNNING",
                            "compound": "MEDIUM",
                            "tyre_age_laps": 1,
                            "tyre_wear_laps": 0.0,
                            "stops_made": 0,
                        },
                    ],
                }
            ],
        }
        # Mesmo caminho da tela ao vivo (``TrackView``): montar e depois trocar.
        playback.apply_full_cars(playback.build_full_cars(full), full)
        self.assertFalse(playback.is_live)
        standings = playback.standings(60000.0)
        self.assertEqual([row.driver_id for row in standings][:2], ["a", "b"])


if __name__ == "__main__":
    unittest.main()
