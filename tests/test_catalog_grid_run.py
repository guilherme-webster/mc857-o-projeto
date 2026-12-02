"""Contrato HTTP/composition root da execucao do grid."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
BACKEND = str(ROOT / "backend")
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.routers import catalog as catalog_router
from app.schemas.responses import RunGridRequest
from app.services import catalog as catalog_service

from f1_simulator.application.build_grid import GridEntry
from f1_simulator.domain.driver_attributes import (
    ATTRIBUTE_FIELDS,
    DriverAttributes,
)
from tests.model_support import parameters


def current_grid() -> tuple:
    entry = GridEntry("driver:1", "Piloto", "team:1", "Equipe")
    attributes = DriverAttributes(
        driver_id=entry.driver_id,
        archetype="balanced",
        pace_offset_pct=0.0,
        consistency_factor=1.0,
        tyre_management_factor=1.0,
        aggression=1.0,
        composure=1.0,
        sources={name: "generated" for name in ATTRIBUTE_FIELDS},
    )
    return (entry,), {entry.driver_id: attributes}, 42


class CatalogGridRunRouteTest(unittest.TestCase):
    def test_route_forwards_setup_to_service(self) -> None:
        request = RunGridRequest(setup={"total_laps": 5, "track_id": "circuit:1"})
        with patch.object(
            catalog_router.catalog, "run_grid", return_value={"ok": True}
        ) as run:
            result = catalog_router.run_grid(request)

        self.assertEqual(result, {"ok": True})
        run.assert_called_once_with(
            total_laps=5,
            track_id="circuit:1",
            weather=[],
        )


class CatalogGridRunServiceTest(unittest.TestCase):
    def test_loads_model_track_length_and_keeps_seed(self) -> None:
        model = parameters()
        race_result = {"total_laps": 5, "history": [], "classification": []}
        with tempfile.TemporaryDirectory() as directory:
            output_dir = Path(directory)
            with (
                patch.object(
                    catalog_service, "read_current_grid", return_value=current_grid()
                ),
                patch.object(catalog_service, "_model_parameters", return_value=model),
                patch.object(
                    catalog_service,
                    "_track_reference",
                    return_value=("circuit:1", 4_000.0),
                ),
                patch.object(
                    catalog_service, "CURRENT_RACE_JSON", output_dir / "current-race.json"
                ),
                patch.object(
                    catalog_service, "SAVED_RACES_DIR", output_dir / "saved-races"
                ),
                patch(
                    "f1_simulator.application.run_grid_simulation.run_grid_simulation",
                    return_value=race_result,
                ) as run,
            ):
                result = catalog_service.run_grid(
                    total_laps=5,
                    track_id="circuit:1",
                    weather=[],
                )

            self.assertTrue((output_dir / "current-race.json").is_file())
            # A simulacao nao grava corrida salva: so o usuario salva, na tela.
            self.assertEqual(tuple((output_dir / "saved-races").glob("*.json")), ())

        self.assertEqual(result["seed"], 42)
        self.assertIs(run.call_args.kwargs["parameters"], model)
        self.assertEqual(run.call_args.kwargs["lap_length_m"], 4_000.0)
        self.assertEqual(run.call_args.args[2].track_id, "circuit:1")

    def test_missing_model_parameters_returns_503(self) -> None:
        missing = ROOT / "tmp" / "model-parameters-inexistentes.json"
        with (
            patch.object(catalog_service, "MODEL_PARAMETERS", missing),
            patch.object(
                catalog_service, "read_current_grid", return_value=current_grid()
            ),
            patch.object(
                catalog_service, "_track_reference", return_value=(None, None)
            ),
            self.assertRaises(HTTPException) as raised,
        ):
            catalog_service.run_grid(
                total_laps=5,
                track_id=None,
                weather=[],
            )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("parametros do modelo indisponiveis", raised.exception.detail)
        self.assertIn(missing.name, raised.exception.detail)

    def test_unknown_track_returns_422(self) -> None:
        with (
            patch.object(
                catalog_service, "read_current_grid", return_value=current_grid()
            ),
            patch(
                "app.services.track_geometry.list_available_tracks",
                return_value={
                    "count": 1,
                    "tracks": [
                        {
                            "circuit_id": "circuit:1",
                            "name": "Teste",
                            "lap_length_m": 4_000.0,
                        }
                    ],
                },
            ),
            self.assertRaises(HTTPException) as raised,
        ):
            catalog_service.run_grid(
                total_laps=5,
                track_id="circuit:999",
                weather=None,
            )

        self.assertEqual(raised.exception.status_code, 422)
        self.assertIn("track_id desconhecido", raised.exception.detail)

    def test_stream_emits_trajectory_events_before_done(self) -> None:
        # O endpoint SSE deve repassar as fatias de trajetoria como eventos
        # ``trajectory``, para o playback incremental tocar antes do ``done``.
        chunk = {"driver:1": [[0.0, 0.0, 0.0, 200.0, None]]}
        final = {"total_laps": 5, "history": [], "trajectories_2d": {}}

        meta = {"track_space_2d": {"width_m": 12.0}, "total_laps": 5}

        def fake_run_grid(
            *, on_progress, on_trajectory_chunk, on_meta, cancellation, **kwargs
        ):
            on_meta(meta)
            on_progress(1, 5)
            on_trajectory_chunk(chunk)
            return final

        request = RunGridRequest(setup={"total_laps": 5, "track_id": "circuit:1"})
        with patch.object(catalog_router.catalog, "run_grid", side_effect=fake_run_grid):
            response = catalog_router.run_grid_stream(request, x_run_id=None)
            # ``StreamingResponse`` expoe ``body_iterator`` como iterador
            # assincrono (o gerador sincrono e envolto em threadpool). Drena-o
            # por asyncio e junta os pedacos num corpo SSE unico.
            async def _collect() -> str:
                parts = []
                async for piece in response.body_iterator:
                    parts.append(
                        piece.decode() if isinstance(piece, bytes) else str(piece)
                    )
                return "".join(parts)

            body = asyncio.run(_collect())

        events = [
            line[len("event:"):].strip()
            for line in body.splitlines()
            if line.startswith("event:")
        ]
        self.assertIn("meta", events)
        self.assertIn("trajectory", events)
        self.assertEqual(events[-1], "done")
        # Ordem: meta antes de trajectory, trajectory antes de done.
        self.assertLess(events.index("meta"), events.index("trajectory"))
        self.assertLess(events.index("trajectory"), events.index("done"))
        self.assertIn('"series"', body)
        self.assertIn('"track_space_2d"', body)

    def test_v1_saved_grid_returns_409_with_rebuild_instruction(self) -> None:
        old_state = {
            "seed": 42,
            "grid": [
                {
                    "driver_id": "driver:1",
                    "driver_name": "Piloto",
                    "team_id": "team:1",
                    "team_name": "Equipe",
                    "attributes": {
                        "archetype": "balanced",
                        "pace_offset_pct": 0.0,
                        "consistency_factor": 1.0,
                        "tyre_management_factor": 1.0,
                        "sources": {
                            "pace_offset_pct": "generated",
                            "consistency_factor": "generated",
                            "tyre_management_factor": "generated",
                        },
                    },
                }
            ],
        }

        with self.assertRaises(HTTPException) as raised:
            catalog_service._deserialize_grid(old_state)

        self.assertEqual(raised.exception.status_code, 409)
        self.assertIn("POST /catalog/grid", raised.exception.detail)


if __name__ == "__main__":
    unittest.main()
