"""Unit tests for ui/settings_dlg.py."""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QHideEvent
from PySide6.QtWidgets import QApplication

from src import __version__
from src.config import AppConfig
from src.ui.settings_dlg import ColorButton, ModernColorPickerPopup, SettingsDialog, THEMES

_app = QApplication.instance() or QApplication(sys.argv)


class TestSettingsDialog(unittest.TestCase):
    """Test SettingsDialog initialization, form fields, theme presets, and callbacks."""

    def setUp(self) -> None:
        self.config = AppConfig(
            fritzbox_host="192.168.178.1",
            upnp_port=49000,
            refresh_interval_sec=2,
            opacity=80,
            compact_mode=False,
            graph_only_mode=False,
            bound_box_udn="uuid:test-box-1234",
            bound_box_name="Test FRITZ!Box",
        )
        # Prevent test instances from overwriting the real user config on disk
        self.config.save = MagicMock()  # type: ignore[method-assign]
        self.applied = False

    def _on_apply(self) -> None:
        self.applied = True

    def test_dialog_init_and_load(self) -> None:
        """Verify settings dialog loads initial values from AppConfig into widgets."""
        dlg = SettingsDialog(self.config, self._on_apply)
        try:
            self.assertEqual(dlg.txt_host.text(), "192.168.178.1")
            self.assertEqual(dlg.spin_port.value(), 49000)
            self.assertEqual(dlg.spin_refresh.value(), 2)
            self.assertEqual(dlg.slider_opacity.value(), 80)
            self.assertFalse(dlg.chk_compact.isChecked())
            self.assertFalse(dlg.chk_graph_only.isChecked())
            self.assertIn("Test FRITZ!Box", dlg.lbl_bound_box.text())
        finally:
            dlg.deleteLater()

    def test_apply_changes_updates_config_and_fires_callback(self) -> None:
        """Verify modifying form fields and applying updates AppConfig and calls on_apply."""
        dlg = SettingsDialog(self.config, self._on_apply)
        try:
            # Change form values
            dlg.txt_host.setText("192.168.1.254")
            dlg.spin_port.setValue(49001)
            dlg.spin_refresh.setValue(4)
            dlg.chk_show_tooltip.setChecked(False)
            dlg.slider_opacity.setValue(90)
            dlg.spin_history_sec.setValue(120)
            dlg.chk_compact.setChecked(True)
            dlg.chk_show_bits.setChecked(True)

            with patch("src.ui.settings_dlg.set_autostart") as mock_set_autostart:
                dlg._apply_changes()

            self.assertTrue(self.applied)
            self.assertEqual(self.config.fritzbox_host, "192.168.1.254")
            self.assertEqual(self.config.upnp_port, 49001)
            self.assertEqual(self.config.refresh_interval_sec, 4)
            self.assertFalse(self.config.show_connection_tooltip)
            self.assertEqual(self.config.opacity, 90)
            self.assertEqual(self.config.history_seconds, 120)
            self.assertTrue(self.config.compact_mode)
            self.assertTrue(self.config.show_as_bits)
        finally:
            dlg.deleteLater()

    def test_apply_theme_presets(self) -> None:
        """Verify selecting a theme preset applies all colors to the swatch buttons."""
        dlg = SettingsDialog(self.config, self._on_apply)
        try:
            theme_name = "Emerald Matrix (Giftgrün & Minze)"
            self.assertIn(theme_name, THEMES)
            preset = THEMES[theme_name]

            dlg.cmb_theme.setCurrentText(theme_name)
            dlg._apply_selected_theme()
            self.assertEqual(dlg.btn_col_down.hex_color, preset["down"])
            self.assertEqual(dlg.btn_col_up.hex_color, preset["up"])
            self.assertEqual(dlg.btn_col_bg.hex_color, preset["bg"])
            self.assertEqual(dlg.btn_col_border.hex_color, preset["border"])

            dlg._sync_theme_dropdown_from_buttons()
            self.assertEqual(dlg.cmb_theme.currentText(), theme_name)

            dlg.btn_col_down.hex_color = "#123456"
            dlg._sync_theme_dropdown_from_buttons()
            self.assertEqual(dlg.cmb_theme.currentText(), "Benutzerdefiniert")
        finally:
            dlg.deleteLater()

    def test_reset_single_tab(self) -> None:
        """Verify _reset_single_tab restores default values for specific tab index."""
        dlg = SettingsDialog(self.config, self._on_apply)
        try:
            self.assertEqual(dlg.tabs.tabText(0), "Allgemein")
            self.assertEqual(dlg.tabs.tabText(1), "FRITZ!Box")
            self.assertEqual(dlg.tabs.currentIndex(), 0)

            defaults = AppConfig()

            # Reset Tab 0 (Allgemein)
            dlg.spin_refresh.setValue(10)
            dlg.chk_show_tooltip.setChecked(False)
            dlg.slider_opacity.setValue(30)
            dlg._reset_single_tab(0)
            self.assertEqual(dlg.spin_refresh.value(), defaults.refresh_interval_sec)
            self.assertEqual(dlg.chk_show_tooltip.isChecked(), defaults.show_connection_tooltip)
            # Opacity lives on Tab 2 (Anzeige) and must not be altered by resetting Tab 0
            self.assertEqual(dlg.slider_opacity.value(), 30)

            # Reset Tab 1 (FRITZ!Box)
            dlg.txt_host.setText("custom-host.invalid")
            dlg.spin_port.setValue(1234)
            dlg.chk_local_fallback.setChecked(False)
            dlg._reset_single_tab(1)
            self.assertEqual(dlg.txt_host.text(), defaults.fritzbox_host)
            self.assertEqual(dlg.spin_port.value(), defaults.upnp_port)
            self.assertEqual(dlg.chk_local_fallback.isChecked(), defaults.enable_local_fallback)

            # Reset Tab 2 (Anzeige) restores opacity and history_seconds
            dlg.spin_history_sec.setValue(180)
            dlg._reset_single_tab(2)
            self.assertEqual(dlg.slider_opacity.value(), defaults.opacity)
            self.assertEqual(dlg.spin_history_sec.value(), defaults.history_seconds)
        finally:
            dlg.deleteLater()

    def test_about_tab_and_system_info(self) -> None:
        """Verify 'Über' tab displays version, author, and disables reset button."""
        dlg = SettingsDialog(self.config, self._on_apply, initial_tab=4)
        try:
            self.assertEqual(dlg.tabs.count(), 5)
            self.assertEqual(dlg.tabs.tabText(4), "Über")
            self.assertEqual(dlg.tabs.currentIndex(), 4)
            self.assertFalse(dlg.btn_reset.isEnabled())
            self.assertEqual(dlg.lbl_about_version.text(), f"v{__version__}")
            self.assertIn("WhiteSephi", dlg.lbl_about_author.text())

            # Verify unified Anzeige tab subpage switcher (Darstellung & Layout / Themes & Farben)
            dlg.tabs.setCurrentIndex(2)
            self.assertEqual(dlg.display_stack.currentIndex(), 0)
            dlg._set_display_subpage(1)
            self.assertEqual(dlg.display_stack.currentIndex(), 1)
            self.assertTrue(dlg.btn_sub_theme.isChecked())

            # Switching back to tab 0 re-enables the reset button
            dlg.tabs.setCurrentIndex(0)
            self.assertTrue(dlg.btn_reset.isEnabled())
        finally:
            dlg.deleteLater()

    def test_color_button_and_picker_popup(self) -> None:
        """Verify ColorButton updates swatch and opens ModernColorPickerPopup."""
        btn = ColorButton("#FF00AA")
        try:
            self.assertEqual(btn.hex_color, "#FF00AA")
            btn.hex_color = "#00FFCC"
            self.assertEqual(btn.hex_color, "#00FFCC")

            popup = ModernColorPickerPopup("#00FFCC", lambda col: None)
            try:
                self.assertEqual(popup.txt_hex.text(), "#00FFCC")
                popup._on_hex_text_changed("#123456")
                self.assertEqual(popup.txt_hex.text(), "#00FFCC")
            finally:
                popup.deleteLater()
        finally:
            btn.deleteLater()

    def test_dialog_stays_on_top_and_geometry_saved(self) -> None:
        """Verify SettingsDialog has WindowStaysOnTopHint and geometry is persisted."""
        dlg = SettingsDialog(self.config, self._on_apply)
        try:
            self.assertTrue(bool(dlg.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            dlg.move(250, 350)
            dlg.resize(700, 550)
            dlg._save_geometry_to_config()
            self.assertEqual(self.config.settings_pos_x, 250)
            self.assertEqual(self.config.settings_pos_y, 350)
            self.assertEqual(self.config.settings_width, 700)
            self.assertEqual(self.config.settings_height, 550)
        finally:
            dlg.deleteLater()

    def test_ui_scale_form_controls(self) -> None:
        """Verify modifying UI scale updates AppConfig upon apply in 5% steps."""
        dlg = SettingsDialog(self.config, self._on_apply)
        try:
            self.assertEqual(dlg.spin_ui_scale.value(), 100)
            self.assertEqual(dlg.slider_ui_scale.value(), 20)  # 20 * 5 = 100%

            dlg.spin_ui_scale.setValue(150)
            self.assertEqual(dlg.slider_ui_scale.value(), 30)  # 30 * 5 = 150%

            # Slider drag to 25 -> 125%
            dlg.slider_ui_scale.setValue(25)
            self.assertEqual(dlg.spin_ui_scale.value(), 125)

            dlg._apply_changes()
            self.assertEqual(self.config.ui_scale_percent, 125)
            self.assertAlmostEqual(self.config.ui_scale, 1.25)

            # Test reset single tab
            dlg._reset_single_tab(2)
            self.assertEqual(dlg.spin_ui_scale.value(), 100)
            self.assertEqual(dlg.slider_ui_scale.value(), 20)
        finally:
            dlg.deleteLater()

    def test_internet_health_settings_load_apply_and_reset(self) -> None:
        """Verify Network tab loads, toggles, applies, and resets internet health fields."""
        self.config.enable_internet_health = True
        self.config.health_ip_mode = "ipv4_only"
        self.config.health_probe_interval_sec = 45
        self.config.health_uncached_dns = False

        dlg = SettingsDialog(self.config, self._on_apply)
        try:
            self.assertTrue(dlg.chk_internet_health.isChecked())
            self.assertEqual(dlg.cmb_health_ip_mode.currentData(), "ipv4_only")
            self.assertEqual(dlg.spin_health_interval.value(), 45)
            self.assertFalse(dlg.chk_health_uncached_dns.isChecked())
            self.assertTrue(dlg.cmb_health_ip_mode.isEnabled())

            dlg.chk_internet_health.setChecked(False)
            self.assertFalse(dlg.cmb_health_ip_mode.isEnabled())
            self.assertFalse(dlg.spin_health_interval.isEnabled())
            self.assertFalse(dlg.chk_health_uncached_dns.isEnabled())

            dlg.chk_internet_health.setChecked(True)
            idx_ds = dlg.cmb_health_ip_mode.findData("dual_stack")
            dlg.cmb_health_ip_mode.setCurrentIndex(idx_ds)
            dlg.spin_health_interval.setValue(20)
            dlg.chk_health_uncached_dns.setChecked(True)
            dlg._apply_changes()

            self.assertTrue(self.config.enable_internet_health)
            self.assertEqual(self.config.health_ip_mode, "dual_stack")
            self.assertEqual(self.config.health_probe_interval_sec, 20)
            self.assertTrue(self.config.health_uncached_dns)

            dlg._reset_single_tab(3)
            defaults = AppConfig()
            self.assertEqual(dlg.chk_internet_health.isChecked(), defaults.enable_internet_health)
            self.assertEqual(dlg.cmb_health_ip_mode.currentData(), defaults.health_ip_mode)
            self.assertEqual(dlg.spin_health_interval.value(), defaults.health_probe_interval_sec)
            self.assertEqual(dlg.chk_health_uncached_dns.isChecked(), defaults.health_uncached_dns)
        finally:
            dlg.deleteLater()

    def test_app_dir_and_update_controls_present(self) -> None:
        """Verify General tab app-dir button and About tab update controls initialize cleanly."""
        dlg = SettingsDialog(self.config, self._on_apply)
        try:
            self.assertTrue(hasattr(dlg, "btn_open_app_dir"))
            self.assertTrue(hasattr(dlg, "btn_check_update"))
            self.assertTrue(hasattr(dlg, "btn_install_update"))
            self.assertTrue(hasattr(dlg, "lbl_update_status"))
            self.assertTrue(dlg.btn_check_update.isEnabled())
            self.assertFalse(dlg.btn_install_update.isVisible())
            self.assertFalse(dlg.lbl_update_status.isVisible())
        finally:
            dlg.deleteLater()

    def test_geometry_restore_negative_coords_hide_guard_and_wayland_skip(self) -> None:
        """Verify negative screen coords restore, post-close hideEvent is ignored, and Wayland preserves coords."""
        fake_screen = MagicMock()
        fake_screen.availableGeometry.return_value = QRect(-1920, 0, 1920, 1080)

        self.config.settings_pos_x = -800
        self.config.settings_pos_y = 120
        with patch.object(QApplication, "screens", return_value=[fake_screen]):
            dlg = SettingsDialog(self.config, self._on_apply)
        try:
            self.assertEqual(dlg.x(), -800)
            self.assertEqual(dlg.y(), 120)
            self.assertIsNotNone(dlg._pending_restore_pos)

            # Simulate close followed by hideEvent at (0, 0)
            dlg.move(250, 300)
            dlg.close()
            self.assertEqual(self.config.settings_pos_x, 250)
            self.assertEqual(self.config.settings_pos_y, 300)
            self.assertTrue(dlg._geometry_saved_on_close)

            dlg.move(0, 0)
            dlg.hideEvent(QHideEvent())
            self.assertEqual(self.config.settings_pos_x, 250)
            self.assertEqual(self.config.settings_pos_y, 300)

            # Native Wayland should not overwrite saved position with (0, 0)
            with patch.object(_app, "platformName", return_value="wayland"):
                dlg._save_geometry_to_config()
            self.assertEqual(self.config.settings_pos_x, 250)
            self.assertEqual(self.config.settings_pos_y, 300)
        finally:
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
