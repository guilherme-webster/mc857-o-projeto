"""Contratos dos atributos v4, presets ficticios e borda HTTP do grid."""

from __future__ import annotations

import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BACKEND = str(ROOT / "backend")
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from app.routers import catalog as catalog_router  # noqa: E402
from app.schemas.responses import (  # noqa: E402
    AttributeOverride,
    BuildGridRequest,
    EditGridAttributesRequest,
)
from app.services import catalog as catalog_service  # noqa: E402

from f1_simulator.adapters.driver_presets_json import (  # noqa: E402
    DriverPresetError,
    load_driver_presets,
)
from f1_simulator.application.build_grid import GridEntry  # noqa: E402
from f1_simulator.application.catalog import CatalogEntry  # noqa: E402
from f1_simulator.application.generate_attributes import (  # noqa: E402
    apply_overrides,
    apply_presets,
    generate_attributes,
)
from f1_simulator.domain.attribute_effects import attributes_assumption  # noqa: E402
from f1_simulator.domain.driver_attributes import (  # noqa: E402
    ASSUMED_ATTRIBUTE_RANGES,
    ATTRIBUTE_FIELDS,
    PARAMETER_VERSION,
    DriverAttributes,
)
from f1_simulator.domain.random_source import SeededRandomSource  # noqa: E402

PRESETS_PATH = ROOT / "configs" / "drivers" / "perfis-ficticios.json"
#: Sorteio da v4 para a semente 42. O ritmo coincide com o da v3 (mesma
#: faixa, mesmo fluxo e rotulo); os demais campos mudaram com as faixas unicas.
EXPECTED_SEED_42 = (
    ("driver:830", 0.07317790770241128, 0.9769360138292854, 1.4051519856022536, 0.9277996667422354),
    ("driver:839", -0.5928675853802419, 0.7184030037172999, 0.9111948342451288, 1.230365295743919),
)


def generated(driver_ids: list[str], seed: int = 42) -> tuple[DriverAttributes, ...]:
    """Use a mesma hierarquia de fluxos adotada pela composition root."""

    source = SeededRandomSource(seed).spawn("attributes")
    return generate_attributes(driver_ids, source)


class DriverAttributesV2Test(unittest.TestCase):
    def test_new_fields_are_positive_finite_and_reported(self) -> None:
        item = generated(["driver:830"])[0]

        self.assertGreater(item.aggression, 0)
        self.assertGreater(item.composure, 0)
        self.assertEqual(item.parameter_version, "assumed-driver-attributes-v4")
        self.assertEqual(PARAMETER_VERSION, "assumed-driver-attributes-v4")
        assumption = attributes_assumption(item)
        self.assertEqual(assumption["aggression"], item.aggression)
        self.assertEqual(assumption["composure"], item.composure)

        for field in ("aggression", "composure"):
            for invalid in (0, -1, float("nan"), float("inf"), True):
                with self.subTest(field=field, invalid=invalid):
                    with self.assertRaises(ValueError):
                        replace(item, **{field: invalid})

    def test_archetype_and_consistency_were_removed(self) -> None:
        item = generated(["driver:830"])[0]

        self.assertNotIn("consistency_factor", ATTRIBUTE_FIELDS)
        self.assertFalse(hasattr(item, "archetype"))
        self.assertFalse(hasattr(item, "consistency_factor"))
        assumption = attributes_assumption(item)
        self.assertNotIn("archetype", assumption)
        self.assertNotIn("consistency_factor", assumption)

    def test_single_ranges_are_the_union_of_the_former_archetypes(self) -> None:
        self.assertEqual(ASSUMED_ATTRIBUTE_RANGES.pace_offset_pct, (-0.60, 0.40))
        self.assertEqual(ASSUMED_ATTRIBUTE_RANGES.tyre_management_factor, (0.65, 1.45))
        self.assertEqual(ASSUMED_ATTRIBUTE_RANGES.aggression, (0.60, 1.50))
        self.assertEqual(ASSUMED_ATTRIBUTE_RANGES.composure, (0.85, 1.30))
        self.assertEqual(ASSUMED_ATTRIBUTE_RANGES.source_kind, "heuristic")
        self.assertEqual(ASSUMED_ATTRIBUTE_RANGES.parameter_version, PARAMETER_VERSION)

    def test_generation_stays_inside_the_ranges(self) -> None:
        ids = [f"driver:{n}" for n in range(1, 41)]
        for item in generate_attributes(ids, SeededRandomSource(81).spawn("attributes")):
            for field in ATTRIBUTE_FIELDS:
                with self.subTest(driver=item.driver_id, field=field):
                    low, high = getattr(ASSUMED_ATTRIBUTE_RANGES, field)
                    self.assertLessEqual(low, getattr(item, field))
                    self.assertLessEqual(getattr(item, field), high)

    def test_fields_keep_exact_values_for_the_same_seed(self) -> None:
        """Literais da geracao atual para a semente 42.

        Histórico: os literais foram capturados antes de aggression/composure,
        recapturados na v3 (issue #139, faixa de ritmo unica) e quando o
        arquetipo passou a ter fluxo proprio por piloto. Na v4 o arquetipo e a
        consistencia sairam e cada campo e sorteado na faixa unica, com o mesmo
        fluxo e rotulo de antes; por isso os valores mudaram de novo. Quem
        reproduzir uma montagem da semente 42 feita antes da v4 recebe valores
        diferentes; grids ja salvos nao mudam, pois os atributos ficam
        gravados no JSON do grid.
        """

        items = generated(["driver:830", "driver:839"], seed=42)
        observed = tuple(
            (
                item.driver_id,
                item.pace_offset_pct,
                item.tyre_management_factor,
                item.aggression,
                item.composure,
            )
            for item in items
        )
        self.assertEqual(observed, EXPECTED_SEED_42)


class DriverPresetAdapterTest(unittest.TestCase):
    def test_loads_named_2024_profiles_with_heuristic_metadata(self) -> None:
        presets = load_driver_presets(PRESETS_PATH)

        self.assertEqual(len(presets), 24)
        verstappen = presets["driver:830"]
        self.assertEqual(verstappen.driver_name, "Max Verstappen")
        self.assertEqual(verstappen.source_kind, "heuristic")
        self.assertEqual(verstappen.parameter_version, "fictional-driver-presets-v2")
        self.assertLess(verstappen.values["pace_offset_pct"], 0)
        self.assertGreater(verstappen.values["aggression"], 1.2)

    def test_rejects_unknown_fields_and_values_outside_the_ranges(self) -> None:
        payload = json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
        for mutation, message in (
            (lambda data: data.update({"extra": True}), "campos desconhecidos"),
            (
                lambda data: data["drivers"][0].update({"archetype": "balanced"}),
                "campos desconhecidos",
            ),
            (
                lambda data: data["drivers"][0]["attributes"].update(
                    {"aggression": 9.0}
                ),
                "fora da faixa",
            ),
        ):
            with self.subTest(message=message), TemporaryDirectory() as raw:
                changed = json.loads(json.dumps(payload))
                mutation(changed)
                path = Path(raw) / "presets.json"
                path.write_text(json.dumps(changed), encoding="utf-8")
                with self.assertRaisesRegex(DriverPresetError, message):
                    load_driver_presets(path)

    def test_error_for_missing_file_includes_the_path(self) -> None:
        missing = ROOT / "tmp" / "presets-inexistentes.json"
        with self.assertRaisesRegex(DriverPresetError, "presets-inexistentes.json"):
            load_driver_presets(missing)


class ApplyDriverPresetsTest(unittest.TestCase):
    def test_preset_fixes_its_values_and_keeps_the_generated_rest(self) -> None:
        presets = load_driver_presets(PRESETS_PATH)
        before = generated(["driver:830", "driver:999"])
        after = apply_presets(before, presets)

        self.assertEqual(after, apply_presets(before, presets))
        self.assertEqual(after[1], before[1])
        item = after[0]
        self.assertEqual(item.pace_offset_pct, -0.58)
        self.assertEqual(item.aggression, 1.48)
        self.assertEqual(item.sources["aggression"], "preset")
        # Campo que o preset omite: valor e origem sorteados, intactos.
        self.assertEqual(item.tyre_management_factor, before[0].tyre_management_factor)
        self.assertEqual(item.sources["tyre_management_factor"], "generated")

    def test_manual_override_has_precedence_over_preset_and_generated(self) -> None:
        presets = load_driver_presets(PRESETS_PATH)
        source = SeededRandomSource(42).spawn("attributes")
        with_presets = apply_presets(
            generate_attributes(["driver:830"], source), presets
        )
        edited = apply_overrides(
            with_presets,
            {"driver:830": {"aggression": 1.01, "composure": 1.11}},
        )[0]

        self.assertEqual(edited.aggression, 1.01)
        self.assertEqual(edited.composure, 1.11)
        self.assertEqual(edited.sources["aggression"], "manual")
        self.assertEqual(edited.sources["composure"], "manual")
        self.assertEqual(edited.sources["pace_offset_pct"], "preset")
        self.assertEqual(edited.sources["tyre_management_factor"], "generated")


class CatalogPresetIntegrationTest(unittest.TestCase):
    def test_build_grid_service_applies_existing_preset_file(self) -> None:
        pool = (
            CatalogEntry(
                driver_id="driver:830",
                driver_name="Max Verstappen",
                driver_code="VER",
                team_id="team:9",
                team_name="Red Bull",
            ),
        )
        with (
            patch.object(catalog_service, "DRIVER_PRESETS_JSON", PRESETS_PATH),
            patch.object(catalog_service, "list_entries", return_value=pool),
            patch.object(catalog_service, "_write_current_grid") as write,
        ):
            pairs, attributes, seed = catalog_service.build_grid(
                1,
                mode="manual",
                manual_pair_ids=["driver:830@team:9"],
                seed=42,
            )

        self.assertEqual(seed, 42)
        self.assertEqual(pairs[0].driver_id, "driver:830")
        self.assertEqual(attributes["driver:830"].aggression, 1.48)
        self.assertEqual(attributes["driver:830"].sources["aggression"], "preset")
        write.assert_called_once()

    def test_post_grid_route_exposes_new_fields_and_preset_origin(self) -> None:
        entry = GridEntry("driver:830", "Max Verstappen", "team:9", "Red Bull")
        source = SeededRandomSource(42).spawn("attributes")
        item = apply_presets(
            generate_attributes(["driver:830"], source),
            load_driver_presets(PRESETS_PATH),
        )[0]
        with patch.object(
            catalog_router.catalog,
            "build_grid",
            return_value=((entry,), {entry.driver_id: item}, 42),
        ):
            response = catalog_router.build_grid(
                BuildGridRequest(
                    size=1,
                    mode="manual",
                    pair_ids=["driver:830@team:9"],
                    seed=42,
                )
            )

        payload = response.grid[0].attributes
        self.assertEqual(payload.aggression, 1.48)
        self.assertEqual(payload.composure, 0.9)
        self.assertEqual(payload.sources["aggression"], "preset")

    def test_patch_grid_route_accepts_new_fields_and_marks_manual_origin(self) -> None:
        entry = GridEntry("driver:830", "Max Verstappen", "team:9", "Red Bull")
        original = generated(["driver:830"])[0]
        edited = apply_overrides(
            [original], {"driver:830": {"aggression": 1.33, "composure": 1.07}}
        )[0]
        request = EditGridAttributesRequest(
            overrides=[
                AttributeOverride(
                    driver_id="driver:830", aggression=1.33, composure=1.07
                )
            ]
        )
        with patch.object(
            catalog_router.catalog,
            "edit_current_grid",
            return_value=((entry,), {entry.driver_id: edited}, 42),
        ):
            response = catalog_router.edit_grid_attributes(request)

        payload = response.grid[0].attributes
        self.assertEqual(payload.aggression, 1.33)
        self.assertEqual(payload.composure, 1.07)
        self.assertEqual(payload.sources["aggression"], "manual")
        self.assertEqual(payload.sources["composure"], "manual")

    def test_grid_json_round_trip_preserves_new_fields_and_sources(self) -> None:
        entry = GridEntry("driver:830", "Max Verstappen", "team:9", "Red Bull")
        source = SeededRandomSource(42).spawn("attributes")
        item = apply_presets(
            generate_attributes(["driver:830"], source),
            load_driver_presets(PRESETS_PATH),
        )[0]

        state = catalog_service._serialize_grid((entry,), {entry.driver_id: item}, 42)
        pairs, restored, seed = catalog_service._deserialize_grid(state)

        self.assertEqual(pairs, (entry,))
        self.assertEqual(restored[entry.driver_id], item)
        self.assertEqual(seed, 42)

    def test_grid_saved_before_v4_still_loads_without_removed_fields(self) -> None:
        entry = GridEntry("driver:830", "Max Verstappen", "team:9", "Red Bull")
        item = generated(["driver:830"])[0]
        state = catalog_service._serialize_grid((entry,), {entry.driver_id: item}, 42)
        legacy = state["grid"][0]["attributes"]
        legacy["archetype"] = "aggressive"
        legacy["consistency_factor"] = 1.3
        legacy["sources"]["consistency_factor"] = "generated"

        _, restored, _ = catalog_service._deserialize_grid(state)

        self.assertEqual(restored[entry.driver_id], item)
        self.assertNotIn("consistency_factor", restored[entry.driver_id].sources)


if __name__ == "__main__":
    unittest.main()
