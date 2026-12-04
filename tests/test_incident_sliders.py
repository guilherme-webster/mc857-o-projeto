import unittest

from f1_simulator.application.run_grid_simulation import (
    CrashResponse,
    IncidentMultipliers,
    MechanicalResponse,
    RaceSetup,
    _setup_echo,
)
from f1_simulator.domain.race_control import (
    HEURISTIC_RACE_CONTROL,
    RED,
    Incident,
    RaceControlState,
    respond,
)
from frontend.arcade.configuration_state import (
    ConfigurationFormData,
    CrashResponseChances,
    IncidentChances,
    MechanicalResponseChances,
    PlannedRace,
    TournamentRules,
    WeatherSchedule,
)
from frontend.arcade.race_launcher import run_setup


class IncidentMultipliersTest(unittest.TestCase):
    def test_echo_only_when_changed(self) -> None:
        self.assertNotIn("incidents", _setup_echo(RaceSetup(total_laps=3)))
        setup = RaceSetup(total_laps=3, incidents=IncidentMultipliers(contact=5.0))
        self.assertEqual(
            _setup_echo(setup)["incidents"],
            {"contact": 5.0, "spin": 1.0, "mechanical": 1.0},
        )

    def test_out_of_range_is_rejected(self) -> None:
        for value in (-1.0, 11.0, float("nan"), True):
            with self.assertRaises(ValueError):
                IncidentMultipliers(spin=value)

    def test_launcher_sends_only_changed_chances(self) -> None:
        configuration = ConfigurationFormData(
            laps=3, weather_schedule=WeatherSchedule.dry(3)
        )
        planned = PlannedRace("circuit:1", "Pista", configuration)
        self.assertNotIn("incidents", run_setup(planned, TournamentRules()))
        planned = PlannedRace(
            "circuit:1",
            "Pista",
            configuration,
            incidents=IncidentChances(mechanical=0.0),
        )
        self.assertEqual(
            run_setup(planned, TournamentRules())["incidents"],
            {"contact": 1.0, "spin": 1.0, "mechanical": 0.0},
        )

    def test_moving_one_response_keeps_the_total_at_100(self) -> None:
        chances = CrashResponseChances()
        for key, value in (("red", 100), ("red", 40), ("sc", 55), ("yellow", 0)):
            chances = chances.with_value(key, value)
            self.assertEqual(getattr(chances, key), value)
            self.assertEqual(
                chances.red + chances.sc + chances.vsc + chances.yellow, 100
            )

    def test_response_becomes_race_control_probabilities(self) -> None:
        params = CrashResponse(40, 30, 0, 30).apply(HEURISTIC_RACE_CONTROL)
        self.assertEqual(params.crash_red_probability, 0.4)
        self.assertEqual(params.crash_sc_probability, 0.5)
        self.assertEqual(params.crash_vsc_probability, 0.0)
        self.assertEqual(
            CrashResponse(100, 0, 0, 0)
            .apply(HEURISTIC_RACE_CONTROL)
            .crash_red_probability,
            1.0,
        )
        with self.assertRaises(ValueError):
            CrashResponse(50, 30, 30, 0)

    def test_mechanical_response_can_always_raise_a_red_flag(self) -> None:
        params = MechanicalResponse(100, 0, 0, 0, 0).apply(HEURISTIC_RACE_CONTROL)
        for draw in (0.0, 0.5, 1.0):
            state, _ = respond(
                RaceControlState(),
                [Incident(2, "mechanical", ("a",))],
                _Fixed(draw),
                params,
                2,
            )
            self.assertEqual(state.status, RED)

    def test_mechanical_response_keeps_the_total_at_100(self) -> None:
        chances = MechanicalResponseChances().with_value("red", 100)
        self.assertEqual(chances.red, 100)
        chances = chances.with_value("red", 40)
        self.assertEqual(chances.none, 60)


class _Fixed:
    def __init__(self, value: float) -> None:
        self.value = value

    def uniform01(self, label: str) -> float:
        return self.value


if __name__ == "__main__":
    unittest.main()
