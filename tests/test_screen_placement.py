"""Unit tests for multi-monitor screen memory and off-screen recovery."""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtWidgets import QApplication

from src.api.net_health import set_shutting_down
from src.config import AppConfig
from src.ui.screen_placement import (
    get_screen_id,
    is_rect_meaningfully_visible,
    resolve_widget_placement,
)
from src.ui.widget import TrafficBox

_app = QApplication.instance() or QApplication(sys.argv)


class _FakeScreen:
    """Lightweight mock QScreen for deterministic multi-monitor placement tests."""

    def __init__(
        self,
        *,
        name: str,
        avail: QRect,
        manufacturer: str = "",
        model: str = "",
        serial: str = "",
    ) -> None:
        self._name = name
        self._avail = avail
        self._manufacturer = manufacturer
        self._model = model
        self._serial = serial

    def name(self) -> str:
        return self._name

    def manufacturer(self) -> str:
        return self._manufacturer

    def model(self) -> str:
        return self._model

    def serialNumber(self) -> str:  # noqa: N802 - Qt API naming
        return self._serial

    def availableGeometry(self) -> QRect:  # noqa: N802 - Qt API naming
        return self._avail


class TestScreenPlacement(unittest.TestCase):
    """Test monitor identity, visibility checks, fallback, and recovery."""

    def test_screen_id_prefers_hardware_metadata_with_name_fallback(self) -> None:
        s_hw = _FakeScreen(
            name="DP-1",
            avail=QRect(0, 0, 2560, 1440),
            manufacturer="ACME",
            model="Display-2",
            serial="SN002",
        )
        s_name = _FakeScreen(name="HDMI-1", avail=QRect(0, 0, 1920, 1080))
        self.assertEqual(get_screen_id(s_hw), "ACME|Display-2|SN002")  # type: ignore[arg-type]
        self.assertEqual(get_screen_id(s_name), "HDMI-1")  # type: ignore[arg-type]

    def test_negative_coordinates_on_left_monitor_are_visible(self) -> None:
        primary = _FakeScreen(name="DP-1", avail=QRect(0, 0, 2560, 1440))
        left = _FakeScreen(name="DP-2", avail=QRect(-1920, 0, 1920, 1080))
        rect = QRect(QPoint(-500, 120), QSize(460, 300))
        self.assertTrue(is_rect_meaningfully_visible(rect, [primary, left]))  # type: ignore[arg-type]

    def test_barely_touching_offscreen_rect_is_rejected(self) -> None:
        primary = _FakeScreen(name="DP-1", avail=QRect(0, 0, 3840, 2160))
        # Completely below bottom edge (y=2160)
        self.assertFalse(
            is_rect_meaningfully_visible(QRect(QPoint(2373, 2160), QSize(605, 720)), [primary])  # type: ignore[arg-type]
        )
        # Only 1px overlap at bottom edge (y=2159)
        self.assertFalse(
            is_rect_meaningfully_visible(QRect(QPoint(2373, 2159), QSize(605, 720)), [primary])  # type: ignore[arg-type]
        )

    def test_preferred_screen_missing_uses_fallback_flag_without_losing_preference(self) -> None:
        primary = _FakeScreen(
            name="DP-1",
            avail=QRect(0, 0, 2560, 1440),
            manufacturer="ACME",
            model="Main",
            serial="SN001",
        )
        pos, is_fallback = resolve_widget_placement(
            [primary],  # type: ignore[list-item]
            primary,  # type: ignore[arg-type]
            QSize(460, 300),
            pos_x=2700,
            pos_y=150,
            preferred_screen="ACME|Display-2|SN002",
            screen_offset_x=140,
            screen_offset_y=150,
        )
        self.assertTrue(is_fallback)
        self.assertIsNotNone(pos)
        assert pos is not None
        self.assertTrue(is_rect_meaningfully_visible(QRect(pos, QSize(460, 300)), [primary]))  # type: ignore[arg-type]

    def test_preferred_screen_returns_restores_relative_offset_even_after_layout_shift(self) -> None:
        primary = _FakeScreen(
            name="DP-1",
            avail=QRect(0, 0, 2560, 1440),
            manufacturer="ACME",
            model="Main",
            serial="SN001",
        )
        secondary_shifted = _FakeScreen(
            name="DP-2",
            avail=QRect(-1920, 0, 1920, 1080),
            manufacturer="ACME",
            model="Display-2",
            serial="SN002",
        )
        pos, is_fallback = resolve_widget_placement(
            [primary, secondary_shifted],  # type: ignore[list-item]
            primary,  # type: ignore[arg-type]
            QSize(460, 300),
            pos_x=2700,
            pos_y=150,
            preferred_screen="ACME|Display-2|SN002",
            screen_offset_x=140,
            screen_offset_y=150,
        )
        self.assertFalse(is_fallback)
        self.assertEqual(pos, QPoint(-1780, 150))

    def test_widget_fallback_does_not_overwrite_saved_position_on_stop(self) -> None:
        cfg = AppConfig(
            pos_x=2700,
            pos_y=150,
            preferred_screen="ACME|Missing-Display|SN999",
            screen_offset_x=140,
            screen_offset_y=150,
        )
        cfg.save = lambda *args, **kwargs: None  # type: ignore[method-assign]
        widget = TrafficBox(cfg)
        try:
            self.assertTrue(widget._on_fallback_screen)
            widget._stop_background_tasks(save_state=True)
            self.assertEqual(cfg.pos_x, 2700)
            self.assertEqual(cfg.pos_y, 150)
            self.assertEqual(cfg.preferred_screen, "ACME|Missing-Display|SN999")
            self.assertEqual(cfg.screen_offset_x, 140)
            self.assertEqual(cfg.screen_offset_y, 150)
        finally:
            set_shutting_down(False)
            widget.deleteLater()

    def test_reset_position_moves_to_primary_and_clears_fallback(self) -> None:
        cfg = AppConfig(
            pos_x=2700,
            pos_y=150,
            preferred_screen="ACME|Missing-Display|SN999",
            screen_offset_x=140,
            screen_offset_y=150,
        )
        cfg.save = lambda *args, **kwargs: None  # type: ignore[method-assign]
        widget = TrafficBox(cfg)
        try:
            self.assertTrue(widget._on_fallback_screen)
            with patch.object(widget, "show"):
                widget._reset_position()
            self.assertFalse(widget._on_fallback_screen)
            self.assertEqual(cfg.pos_x, widget.pos().x())
            self.assertEqual(cfg.pos_y, widget.pos().y())
            self.assertNotEqual(cfg.preferred_screen, "ACME|Missing-Display|SN999")
        finally:
            widget._stop_background_tasks(save_state=False)
            set_shutting_down(False)
            widget.deleteLater()


if __name__ == "__main__":
    unittest.main()
