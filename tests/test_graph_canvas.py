"""Offscreen rendering regression tests for SplitTrafficGraphWidget (ui/graph_canvas.py)."""

from __future__ import annotations

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from src.config import AppConfig
from src.ui.graph_canvas import SplitTrafficGraphWidget

_app = QApplication.instance() or QApplication(sys.argv)


class TestPingJitterGraphBrush(unittest.TestCase):
    """Ensure single-sample ping dots do not leak an opaque brush into subsequent line paths."""

    def test_single_ping_dot_followed_by_segment_does_not_fill_triangle(self) -> None:
        cfg = AppConfig(
            enable_ping_graph=True,
            history_seconds=20,
            ping_color="#00E5FF",
            jitter_color="#FFAB00",
        )
        widget = SplitTrafficGraphWidget(cfg)
        widget.resize(300, 200)

        # Feed sequence:
        # - losses -> single valid ping (triggers len(pts)==1 dot brush) -> loss -> rising/falling segment
        pings: list[tuple[float | None, bool, float]] = [
            (None, True, 0.0),
            (30.0, False, 0.0),
            (None, True, 0.0),
            (None, True, 0.0),
            (20.0, False, 5.0),
            (200.0, False, 90.0),
            (400.0, False, 100.0),
            (50.0, False, 175.0),
            (20.0, False, 15.0),
        ]
        for p_ms, lost, jit in pings:
            widget.push_sample(
                down_bps=1_000_000.0,
                up_bps=250_000.0,
                guest_down_bps=0.0,
                guest_up_bps=0.0,
                link_max_down_bps=10_000_000.0,
                link_max_up_bps=2_000_000.0,
                ping_ms=p_ms,
                jitter_ms=jit,
                ping_lost=lost,
            )

        img = QImage(300, 200, QImage.Format.Format_ARGB32)
        img.fill(QColor(0, 0, 0, 255))
        widget.render(img)

        # Ping sub-graph occupies the bottom ~24% (y roughly 152..199).
        # With the old brush leak, the rising/falling segment filled a solid opaque #00E5FF (0, 229, 255)
        # triangle between the curve and the chord. With the fix, gradient alpha <= 90 keeps blue/green
        # well below full opaque cyan except on the thin 1.5px stroke itself.
        opaque_cyan_pixels = 0
        for y in range(155, 198):
            for x in range(150, 295):
                col = img.pixelColor(x, y)
                if col.red() < 20 and col.green() > 210 and col.blue() > 235:
                    opaque_cyan_pixels += 1

        # A thin 1.5px anti-aliased line across ~145px has far fewer pure opaque cyan pixels
        # than a filled triangle (which had > 400+ solid cyan pixels).
        self.assertLess(
            opaque_cyan_pixels,
            180,
            f"Unexpected solid cyan fill detected in ping graph ({opaque_cyan_pixels} pixels)",
        )


if __name__ == "__main__":
    unittest.main()
