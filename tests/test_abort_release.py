"""Abortar a simulacao nao pode iniciar outra pelo release do mesmo clique."""

import unittest
from unittest.mock import MagicMock

from frontend.arcade.parameters_view import ParametersView


class AbortReleaseTest(unittest.TestCase):
    def test_release_from_the_aborted_screen_is_discarded(self):
        view = ParametersView.__new__(ParametersView)
        view._logical_pointer = MagicMock(side_effect=AssertionError("clique tratado"))
        view.ignore_pending_release()

        view.on_mouse_release(0, 0, 1, 0)

        self.assertFalse(view._ignore_release)


if __name__ == "__main__":
    unittest.main()
