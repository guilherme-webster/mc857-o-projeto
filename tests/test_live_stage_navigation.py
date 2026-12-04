"""Navegacao entre etapas durante a corrida, sem janela.

As views do Arcade pedem uma janela ativa. Aqui ``arcade.get_window`` e trocado
por um objeto falso so enquanto a tela de carregamento e criada; ``TrackView`` e
``TournamentSession`` sao trocados por falsos nos testes. O desenho das setas e
o comportamento na tela ficam para a verificacao manual com janela.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from frontend.arcade.configuration_state import (
    ConfigurationFormData,
    PlannedRace,
    SimulationPlan,
    TournamentRules,
    WeatherSchedule,
)
from frontend.arcade.race_launcher import LaunchedRace, LaunchOutcome
from frontend.arcade.simulation_loading_view import SimulationLoadingView, stage_state
from frontend.arcade.track_view import stage_arrows

TRACK_18 = ("track", ("circuit:18", True, {"circuit_id": "circuit:18"}))
TRACK_13 = ("track", ("circuit:13", True, {"circuit_id": "circuit:13"}))


def planned(name: str, circuit: str) -> PlannedRace:
    return PlannedRace(
        circuit_id=circuit,
        name=name,
        configuration=ConfigurationFormData(
            laps=3, weather_schedule=WeatherSchedule.dry(3)
        ),
    )


def meta(stage: int) -> tuple[str, dict]:
    return ("meta", {"__stage__": stage, "total_laps": 3, "track_space_2d": {}})


def chunk(stage: int, tick: int) -> tuple[str, dict]:
    return ("trajectory", {"__stage__": stage, "driver:1": [(tick, 0.0, 0.0)]})


def series(tick: int) -> dict:
    """Fatia como a tela a guarda: sem a chave ``__stage__``."""

    return {"driver:1": [(tick, 0.0, 0.0)]}


class FakeNavigator:
    """Navegador de mentira, so com os estados das etapas."""

    def __init__(self, total: int, statuses: dict[int, str]) -> None:
        self._total = total
        self._statuses = statuses

    @property
    def total_stages(self) -> int:
        return self._total

    def stage_status(self, number: int) -> str:
        return self._statuses.get(number, "missing")


class StageStateTest(unittest.TestCase):
    def test_finished_stage_is_done_whatever_the_buffer_holds(self) -> None:
        self.assertEqual(stage_state(True, None), "done")

    def test_stage_without_any_data_is_missing(self) -> None:
        self.assertEqual(stage_state(False, None), "missing")
        self.assertEqual(stage_state(False, {"meta": None, "chunks": []}), "missing")

    def test_meta_or_a_chunk_means_running(self) -> None:
        self.assertEqual(
            stage_state(False, {"meta": {"total_laps": 3}, "chunks": []}), "running"
        )
        self.assertEqual(stage_state(False, {"meta": None, "chunks": [{}]}), "running")


class StageArrowsTest(unittest.TestCase):
    def test_no_arrow_while_the_first_stage_runs(self) -> None:
        navigator = FakeNavigator(3, {1: "running"})
        self.assertEqual(stage_arrows(navigator, 1), (False, False))

    def test_next_arrow_appears_as_soon_as_the_next_stage_starts(self) -> None:
        navigator = FakeNavigator(3, {1: "done", 2: "running"})
        self.assertEqual(stage_arrows(navigator, 1), (False, True))

    def test_next_arrow_hidden_before_the_next_stage_starts(self) -> None:
        navigator = FakeNavigator(3, {1: "done"})
        self.assertEqual(stage_arrows(navigator, 1), (False, False))

    def test_previous_arrow_waits_for_the_previous_stage_to_finish(self) -> None:
        navigator = FakeNavigator(3, {1: "running", 2: "running"})
        self.assertEqual(stage_arrows(navigator, 2), (False, False))
        navigator = FakeNavigator(3, {1: "done", 2: "running"})
        self.assertEqual(stage_arrows(navigator, 2), (True, False))

    def test_middle_stage_shows_both_arrows(self) -> None:
        navigator = FakeNavigator(3, {1: "done", 2: "done", 3: "running"})
        self.assertEqual(stage_arrows(navigator, 2), (True, True))

    def test_last_stage_has_no_next_arrow(self) -> None:
        navigator = FakeNavigator(3, {1: "done", 2: "done", 3: "done"})
        self.assertEqual(stage_arrows(navigator, 3), (True, False))


class FakeWindow:
    def __init__(self) -> None:
        self.shown: list[object] = []

    def show_view(self, view: object) -> None:
        self.shown.append(view)

    def get_size(self) -> tuple[int, int]:
        return (1280, 720)


class FakeLiveView:
    """View ao vivo de mentira: registra o que recebe."""

    def __init__(self) -> None:
        self.applied: list[dict] = []
        self.stages_finished: list[dict] = []
        self.runs: list[tuple] = []

    def apply_live_chunk(self, series: dict) -> None:
        self.applied.append(series)

    def finish_stage(self, race: dict) -> None:
        self.stages_finished.append(race)

    def finish_run(self, outcome: LaunchOutcome, tournament: object) -> None:
        self.runs.append((outcome, tournament))

    def set_live_progress(self, lap: int, total: int) -> None:
        return None


class LiveFactory:
    """Substitui ``on_live_start``: guarda cada chamada e a view criada."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.views: list[FakeLiveView] = []

    def __call__(
        self,
        meta_payload: dict,
        first: dict,
        track_payload: dict,
        live_poll: object,
        on_abort_live: object,
        navigator: object = None,
        stage_index: int = 1,
    ) -> FakeLiveView:
        self.calls.append(
            {"first": first, "navigator": navigator, "stage_index": stage_index}
        )
        view = FakeLiveView()
        self.views.append(view)
        return view


class FakeReplayView:
    """Substitui ``TrackView`` nas reproducoes de etapa concluida."""

    def __init__(self, track: dict, race: dict, **kwargs: object) -> None:
        self.track = track
        self.race = race
        self.kwargs = kwargs
        self.runs: list[tuple] = []

    def finish_run(self, outcome: LaunchOutcome, tournament: object) -> None:
        self.runs.append((outcome, tournament))


class LoadingViewNavigationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = SimulationPlan(
            (planned("Interlagos", "circuit:18"), planned("Spa", "circuit:13")),
            TournamentRules(),
        )
        self.on_done_calls: list[LaunchOutcome] = []
        self.live = LiveFactory()
        self.window = FakeWindow()
        with patch("arcade.get_window", return_value=self.window):
            self.view = SimulationLoadingView(
                self.plan,
                runner=lambda *args: None,
                return_view=None,
                on_done=self.on_done_calls.append,
                grid_loader=lambda: None,
                track_loader=lambda circuit: {},
                on_live_start=self.live,
            )
        self.session_cls = MagicMock(name="TournamentSession")
        for target, replacement in (
            ("frontend.arcade.simulation_loading_view.TournamentSession", self.session_cls),
            ("frontend.arcade.track_view.TrackView", FakeReplayView),
        ):
            patcher = patch(target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def feed(self, *events: tuple) -> None:
        for event in events:
            self.view._results.put(event)
        self.view._pump()

    def stage_done(self, number: int) -> tuple:
        race = {"stage": number}
        launched = LaunchedRace(self.plan.races[number - 1], race, {})
        return ("stage_done", (number, launched))

    def outcome(self) -> LaunchOutcome:
        races = tuple(
            LaunchedRace(self.plan.races[index], {"stage": index + 1}, {})
            for index in range(2)
        )
        return LaunchOutcome(
            races=races,
            grid_note="grid atual",
            warnings=(),
            rules=TournamentRules(),
            tournament_seed=9,
        )

    def test_events_fill_each_stage_and_drive_the_status(self) -> None:
        self.feed(TRACK_18, meta(1), chunk(1, 0))
        self.assertEqual(self.view.stage_status(1), "running")
        self.assertEqual(self.view.stage_status(2), "missing")
        self.assertEqual(stage_arrows(self.view, 1), (False, False))

        self.feed(self.stage_done(1), meta(2))
        self.assertEqual(self.view.stage_status(1), "done")
        self.assertEqual(self.view.stage_status(2), "running")
        self.assertEqual(stage_arrows(self.view, 1), (False, True))

    def test_watch_button_passes_the_navigator_and_stage_to_the_live_view(self) -> None:
        self.feed(TRACK_18, meta(1), chunk(1, 0), chunk(1, 1))
        self.view._open_live_view()

        self.assertEqual(len(self.live.calls), 1)
        self.assertIs(self.live.calls[0]["navigator"], self.view)
        self.assertEqual(self.live.calls[0]["stage_index"], 1)
        live = self.live.views[0]
        self.assertEqual(live.applied, [{"driver:1": [(1, 0.0, 0.0)]}])

        self.feed(chunk(1, 2))
        self.assertEqual(len(live.applied), 2)

    def test_chunks_of_other_stages_do_not_reach_the_watched_live_view(self) -> None:
        self.feed(TRACK_18, meta(1), chunk(1, 0))
        self.view._open_live_view()
        live = self.live.views[0]

        self.feed(chunk(2, 0))

        self.assertEqual(live.applied, [])
        self.assertEqual(len(self.view._live_stages[2]["chunks"]), 1)

    def test_stage_end_turns_the_watched_view_into_a_replay(self) -> None:
        self.feed(TRACK_18, meta(1), chunk(1, 0))
        self.view._open_live_view()
        live = self.live.views[0]

        self.feed(self.stage_done(1))

        self.assertEqual(live.stages_finished, [{"stage": 1}])
        self.assertIsNone(self.view._live_view)

    def test_arrow_to_a_running_stage_rebuilds_the_live_view_from_all_chunks(self) -> None:
        self.feed(TRACK_18, meta(1), chunk(1, 0), self.stage_done(1))
        self.feed(TRACK_13, meta(2), chunk(2, 0), chunk(2, 1))

        self.view.go_to(2)
        self.assertEqual(self.live.calls[0]["stage_index"], 2)
        self.assertEqual(self.live.calls[0]["first"], series(0))
        self.assertEqual(self.live.views[0].applied, [series(1)])

        self.view.go_to(1)
        replay = self.window.shown[-1]
        self.assertIsInstance(replay, FakeReplayView)
        self.assertIs(replay.kwargs["navigator"], self.view)
        self.assertIs(replay.kwargs["live"], False)
        self.assertEqual(replay.kwargs["stage_index"], 1)
        self.assertIsNone(self.view._live_view)

        self.view.go_to(2)
        self.assertEqual(len(self.live.calls), 2)
        self.assertEqual(self.live.calls[1]["first"], series(0))
        self.assertEqual(self.live.views[1].applied, [series(1)])

    def test_arrow_to_a_stage_without_data_does_nothing(self) -> None:
        self.feed(TRACK_18, meta(1), chunk(1, 0))
        self.view.go_to(2)
        self.assertEqual(self.window.shown, [])
        self.assertEqual(self.live.calls, [])

        self.feed(meta(2))  # so metadados: a etapa ainda nao tem fatia para abrir
        self.view.go_to(2)
        self.assertEqual(self.live.calls, [])

    def test_done_with_the_live_view_on_screen_hands_over_the_whole_outcome(self) -> None:
        self.feed(TRACK_18, meta(1), chunk(1, 0))
        self.view._open_live_view()
        live = self.live.views[0]
        outcome = self.outcome()

        self.feed(self.stage_done(1), self.stage_done(2), ("done", outcome))

        self.assertEqual(live.stages_finished, [{"stage": 1}])
        self.assertEqual(len(live.runs), 1)
        self.assertIs(live.runs[0][0], outcome)
        self.assertEqual(self.session_cls.call_count, 1)
        races, rules, notices, seed = self.session_cls.call_args.args
        self.assertEqual(races, outcome.races)
        self.assertEqual(notices, ("grid atual",))
        self.assertEqual(seed, 9)
        self.assertEqual(self.on_done_calls, [])

    def test_replay_opened_after_the_run_finished_gets_the_same_tournament(self) -> None:
        self.feed(TRACK_18, meta(1), chunk(1, 0), self.stage_done(1))
        self.feed(TRACK_13, meta(2), chunk(2, 0), self.stage_done(2))
        self.view.go_to(1)
        first_replay = self.window.shown[-1]
        outcome = self.outcome()

        self.feed(("done", outcome))
        self.view.go_to(2)
        second_replay = self.window.shown[-1]

        self.assertEqual(len(first_replay.runs), 1)
        self.assertEqual(len(second_replay.runs), 1)
        self.assertIs(second_replay.runs[0][0], outcome)
        self.assertIs(first_replay.runs[0][1], second_replay.runs[0][1])
        self.assertEqual(self.session_cls.call_count, 1)

    def test_done_without_a_stage_view_opens_the_results_as_before(self) -> None:
        outcome = self.outcome()
        self.feed(("done", outcome))
        self.assertEqual(self.on_done_calls, [outcome])
        self.assertEqual(self.session_cls.call_count, 0)

    def test_outcome_that_cannot_form_a_tournament_leaves_results_unavailable(self) -> None:
        self.session_cls.side_effect = ValueError("sem classificacao")
        self.feed(TRACK_18, meta(1), chunk(1, 0), self.stage_done(1))
        self.view.go_to(1)
        replay = self.window.shown[-1]

        self.feed(("done", self.outcome()))

        self.assertEqual(replay.runs, [])


if __name__ == "__main__":
    unittest.main()
