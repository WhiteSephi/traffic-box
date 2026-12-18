"""Unit tests for single-shot deadline poll scheduling in TrafficBox."""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.api.net_health import set_shutting_down
from src.config import AppConfig
from src.ui.widget import TrafficBox

_app = QApplication.instance() or QApplication(sys.argv)


class TestPollScheduling(unittest.TestCase):
    """Verify single-shot deadline scheduling avoids 2-second timer aliasing."""

    def setUp(self) -> None:
        self.config = AppConfig(refresh_interval_sec=1)
        self.config.save = lambda *args, **kwargs: None  # type: ignore[method-assign]
        self.widget = TrafficBox(self.config)

    def tearDown(self) -> None:
        self.widget._stop_background_tasks(save_state=False)
        set_shutting_down(False)
        self.widget.deleteLater()

    def test_single_shot_timer_configured(self) -> None:
        """_poll_timer must be single-shot so ticks cannot queue behind slow polls."""
        self.assertTrue(self.widget._poll_timer.isSingleShot())

    def test_schedule_next_poll_subtracts_elapsed_time(self) -> None:
        """A 300ms poll schedules the next tick ~700ms later for a 1s interval."""
        self.widget._polling_started = True
        self.widget._poll_in_flight = False
        self.widget._poll_started_mono = 100.0

        with (
            patch("src.ui.widget.time.monotonic", return_value=100.3),
            patch.object(self.widget._poll_timer, "start") as mock_start,
        ):
            self.widget._schedule_next_poll()

        mock_start.assert_called_once_with(700)

    def test_schedule_next_poll_clamps_to_min_gap_when_over_budget(self) -> None:
        """A 1.05s poll schedules the next tick after MIN_POLL_GAP_SEC (250ms), not 2s."""
        self.widget._polling_started = True
        self.widget._poll_in_flight = False
        self.widget._poll_started_mono = 100.0

        with (
            patch("src.ui.widget.time.monotonic", return_value=101.05),
            patch.object(self.widget._poll_timer, "start") as mock_start,
        ):
            self.widget._schedule_next_poll()

        mock_start.assert_called_once_with(250)

    def test_on_poll_finished_does_not_restart_timer_when_quitting(self) -> None:
        """Stopping the widget prevents _on_poll_finished from restarting _poll_timer."""
        self.widget._polling_started = True
        self.widget._poll_in_flight = True
        self.widget._is_quitting = True

        with patch.object(self.widget._poll_timer, "start") as mock_start:
            self.widget._on_poll_finished()

        self.assertFalse(self.widget._poll_in_flight)
        mock_start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
