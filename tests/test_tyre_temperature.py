"""Janela de temperatura e aquecimento dos pneus no motor 2D (issue #120)."""

from __future__ import annotations

import unittest

from f1_simulator.domain.fuel import FuelPlan
from f1_simulator.domain.race_simulation_2d import simulate_2d_race
from f1_simulator.domain.random_source import SeededRandomSource
from f1_simulator.domain.strategy import PlannedStopStrategy
from f1_simulator.domain.track_condition import (
    ASSUMED_CIRCUIT_TEMPERATURES_C,
    LiveTrackCondition,
    TrackConditionParameters,
)
from f1_simulator.domain.tyre_temperature import (
    ASSUMED_TYRE_TEMPERATURE,
    TyreTemperatureParameters,
    hot_wear_factor,
    warmup_grip_factor,
    window_grip_factor,
)
from f1_simulator.domain.weather import RainLevel
from tests.fuel_support import fuel_parameters
from tests.model_support import parameters, track
from tests.test_pit_lane import pit_geometry


class WindowTest(unittest.TestCase):
    def test_medium_is_neutral_at_every_tabled_circuit_temperature(self):
        # A largada padrao (MEDIUM, pista seca) nao pode mudar com a tabela.
        for temp_c in ASSUMED_CIRCUIT_TEMPERATURES_C.values():
            self.assertEqual(window_grip_factor("MEDIUM", temp_c), 1.0)
            self.assertEqual(hot_wear_factor("MEDIUM", temp_c), 1.0)

    def test_soft_overheats_and_hard_is_cold(self):
        p = ASSUMED_TYRE_TEMPERATURE
        soft_low, soft_high = p.window("SOFT")
        hot = window_grip_factor("SOFT", soft_high + 5)
        self.assertAlmostEqual(hot, 1 - 5 * p.grip_loss_per_degree)
        self.assertGreater(hot_wear_factor("SOFT", soft_high + 5), 1.0)
        hard_low, _ = p.window("HARD")
        self.assertLess(window_grip_factor("HARD", hard_low - 3), 1.0)
        self.assertEqual(hot_wear_factor("HARD", hard_low - 3), 1.0)

    def test_losses_are_capped(self):
        p = ASSUMED_TYRE_TEMPERATURE
        self.assertEqual(window_grip_factor("SOFT", 200.0), 1 - p.max_grip_loss)
        self.assertEqual(hot_wear_factor("SOFT", 200.0), p.max_hot_wear_factor)

    def test_wet_tyres_have_no_window_here(self):
        for compound in ("INTERMEDIATE", "WET"):
            self.assertEqual(window_grip_factor(compound, 5.0), 1.0)
            self.assertEqual(hot_wear_factor(compound, 60.0), 1.0)


class WarmupTest(unittest.TestCase):
    def test_deficit_fades_with_distance(self):
        p = ASSUMED_TYRE_TEMPERATURE
        ref = p.warmup_reference_temp_c
        self.assertAlmostEqual(warmup_grip_factor(0.0, ref), 1 - p.warmup_grip_deficit)
        values = [warmup_grip_factor(d, ref) for d in (0, 500, 1500, 4000)]
        self.assertEqual(values, sorted(values))
        self.assertEqual(warmup_grip_factor(50_000.0, ref), 1.0)

    def test_cold_track_warms_up_worse(self):
        self.assertLess(warmup_grip_factor(300.0, 15.0), warmup_grip_factor(300.0, 35.0))
        self.assertEqual(warmup_grip_factor(300.0, 45.0), warmup_grip_factor(300.0, 35.0))

    def test_rejects_inconsistent_parameters(self):
        with self.assertRaises(ValueError):
            TyreTemperatureParameters(windows_c=(("SOFT", 40.0, 30.0),))
        with self.assertRaises(ValueError):
            TyreTemperatureParameters(warmup_distance_m=0.0)
        with self.assertRaises(ValueError):
            TyreTemperatureParameters(max_hot_wear_factor=0.9)


def _race(dry_temp_c, compound, tyre_temperature=ASSUMED_TYRE_TEMPERATURE):
    """Um carro, 4 voltas na pista de teste, uma parada para ``compound``."""

    geometry = pit_geometry()
    model = parameters()
    return simulate_2d_race(
        [
            {
                "driver_id": "a",
                "name": "A",
                "grid_position": 1,
                "start_fuel_kg": 5.0,
                "strategy": PlannedStopStrategy(1, (compound,)),
            }
        ],
        geometry,
        total_laps=4,
        rng=SeededRandomSource(1),
        compounds={c.name: c for c in model.compounds},
        track_params=track(),
        model_parameters=model,
        fuel=FuelPlan(
            fuel_parameters(), 30_000, geometry.lap_length_m / 1000, "track_geometry"
        ),
        live_track=LiveTrackCondition(
            [RainLevel.DRY] * 4,
            parameters=TrackConditionParameters(dry_track_temp_c=dry_temp_c),
        ),
        tyre_temperature=tyre_temperature,
        race_control=None,
    )


class EngineTest(unittest.TestCase):
    def test_start_on_medium_without_stop_effects_is_unchanged(self):
        # Ate a parada o carro anda de MEDIUM dentro da janela: nada muda.
        on = _race(35.0, "MEDIUM")
        off = _race(35.0, "MEDIUM", tyre_temperature=None)
        laps_on = on["speed_breakdown"]["cars"]["a"]["laps"]
        laps_off = off["speed_breakdown"]["cars"]["a"]["laps"]
        self.assertEqual(laps_on["1"]["tyre_temperature_lost_ms"], 0.0)
        self.assertEqual(laps_on["1"]["speed_scale"], laps_off["1"]["speed_scale"])

    def test_new_set_warms_up_and_hot_soft_costs_time_in_its_own_field(self):
        hot = _race(45.0, "SOFT")
        off = _race(45.0, "SOFT", tyre_temperature=None)
        laps = hot["speed_breakdown"]["cars"]["a"]["laps"]
        stop_lap = next(
            e["lap"] for e in hot["pit_stop_events"] if e["type"] == "service_completed"
        )
        before = [laps[str(lap)] for lap in range(1, stop_lap)]
        after = [laps[str(lap)] for lap in range(stop_lap + 1, 5)]
        self.assertTrue(all(row["tyre_temperature_lost_ms"] == 0.0 for row in before))
        self.assertTrue(all(row["tyre_temperature_lost_ms"] > 0.0 for row in after))
        for row in after:
            # SOFT 7 C acima da janela: custo em ms e em fracao de velocidade.
            self.assertGreater(row["tyre_temperature_ms"], 0.0)
            self.assertGreater(row["tyre_temperature_fraction"], 0.0)
        total = lambda race: race["classification"][0]["total_time_ms"]  # noqa: E731
        self.assertGreater(total(hot), total(off))
        model = hot["assumptions"][0]["tyre_temperature"]
        self.assertTrue(model["active"])
        self.assertEqual(model["parameter_version"], "assumed-tyre-temperature-v1")
        self.assertEqual(off["assumptions"][0]["tyre_temperature"], {"active": False})


if __name__ == "__main__":
    unittest.main()
