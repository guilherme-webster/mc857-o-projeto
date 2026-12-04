"""Fatia 1 do playback incremental (Opcao A): a trajetoria comprimida pode ser
emitida em fatias por janela de tempo simulado enquanto a corrida e calculada.

A invariante central: concatenar os chunks emitidos por ``on_trajectory_chunk``,
na ordem, reproduz exatamente ``result["trajectories_2d"]``. E, sem o callback,
o resultado e identico ao de antes (nenhum efeito colateral). Os chunks sao o
mesmo contrato por-carro que o frontend ja consome, so que entregues cedo.
"""

from __future__ import annotations

import unittest

from f1_simulator.domain.race_simulation_2d import simulate_2d_race
from f1_simulator.domain.random_source import SeededRandomSource
from tests.geometry_support import attribute, fixture_geometry


def _entrants(n: int) -> list[dict]:
    return [
        {
            "driver_id": f"d{i}",
            "name": f"Driver {i}",
            "grid_position": i + 1,
            "attributes": attribute(f"d{i}"),
            "aggression": 1.0,
            "compound": "MEDIUM",
        }
        for i in range(n)
    ]


def _run(on_trajectory_chunk=None, window_s=30.0, seed=7, on_meta=None):
    return simulate_2d_race(
        _entrants(6),
        fixture_geometry(),
        total_laps=3,
        rng=SeededRandomSource(seed),
        dt_s=0.4,
        on_trajectory_chunk=on_trajectory_chunk,
        on_meta=on_meta,
        trajectory_chunk_window_s=window_s,
    )


def _is_metadata(key: str) -> bool:
    """Chave de metadado da tela ao vivo (``__pit_events__``, ``__race_control__``)."""

    return key.startswith("__") and key.endswith("__")


class TrajectoryChunkEquivalenceTest(unittest.TestCase):
    def test_concatenated_chunks_reproduce_full_trajectories(self):
        chunks: list[dict] = []
        result = _run(on_trajectory_chunk=chunks.append)

        full = result["trajectories_2d"]
        rebuilt: dict[str, list] = {did: [] for did in full}
        for chunk in chunks:
            for did, points in chunk.items():
                # Chaves ``__...__`` (``__pit_events__``, ``__race_control__``)
                # sao metadados da tela ao vivo, nao trajetoria: nao entram na
                # reconstrucao da serie por carro.
                if _is_metadata(did):
                    continue
                rebuilt[did].extend(points)

        self.assertEqual(rebuilt, full)

    def test_emits_more_than_one_chunk(self):
        # Uma corrida de varias voltas ultrapassa uma janela de 30s de tempo
        # simulado; se so houvesse um chunk, o streaming nao traria valor.
        chunks: list[dict] = []
        _run(on_trajectory_chunk=chunks.append)
        self.assertGreater(len(chunks), 1)

    def test_meta_emitted_once_before_chunks_and_matches_result(self):
        # ``on_meta`` traz os metadados da pista cedo (antes de qualquer chunk),
        # para a tela ao vivo desenhar a faixa 2D desde o primeiro chunk. O que
        # ele carrega deve bater com o ``track_space_2d`` do resultado final.
        metas: list[dict] = []
        chunk_after_meta: list[bool] = []

        def on_meta(meta):
            metas.append(meta)

        def on_chunk(_chunk):
            chunk_after_meta.append(bool(metas))

        result = _run(on_trajectory_chunk=on_chunk, on_meta=on_meta)

        self.assertEqual(len(metas), 1)
        self.assertEqual(metas[0]["track_space_2d"], result["track_space_2d"])
        self.assertEqual(metas[0]["total_laps"], result["total_laps"])
        # Todo chunk ocorreu depois do meta.
        self.assertTrue(chunk_after_meta and all(chunk_after_meta))

    def test_callback_does_not_change_result(self):
        without = _run(on_trajectory_chunk=None)
        with_cb = _run(on_trajectory_chunk=lambda _chunk: None)
        self.assertEqual(with_cb["trajectories_2d"], without["trajectories_2d"])
        self.assertEqual(with_cb["history"], without["history"])

    def test_window_size_does_not_change_final_series(self):
        # A granularidade das fatias e so de transporte: muda quantos chunks,
        # nao a serie reconstruida.
        coarse: list[dict] = []
        fine: list[dict] = []
        r_coarse = _run(on_trajectory_chunk=coarse.append, window_s=60.0)
        r_fine = _run(on_trajectory_chunk=fine.append, window_s=10.0)

        def _concat(chunks, keys):
            out = {did: [] for did in keys}
            for chunk in chunks:
                for did, points in chunk.items():
                    if _is_metadata(did):
                        continue
                    out[did].extend(points)
            return out

        self.assertEqual(r_coarse["trajectories_2d"], r_fine["trajectories_2d"])
        self.assertEqual(
            _concat(coarse, r_coarse["trajectories_2d"]),
            r_coarse["trajectories_2d"],
        )
        self.assertEqual(
            _concat(fine, r_fine["trajectories_2d"]),
            r_fine["trajectories_2d"],
        )
        self.assertGreater(len(fine), len(coarse))


if __name__ == "__main__":
    unittest.main()
